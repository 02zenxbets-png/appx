import hmac
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import threading
from urllib.parse import quote, urlsplit

from flask import Blueprint, Response, request, stream_with_context


logger = logging.getLogger(__name__)
youtube_api = Blueprint("youtube_api", __name__, url_prefix="/api/youtube")

VIDEO_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{11}$")
ALLOWED_HOSTS = {
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "music.youtube.com",
    "youtu.be",
    "youtube-nocookie.com",
    "www.youtube-nocookie.com",
}
INFO_TIMEOUT_SECONDS = 30
DOWNLOAD_TIMEOUT_SECONDS = 300
DOWNLOAD_CHUNK_SIZE = 64 * 1024


class ApiError(Exception):
    def __init__(self, message, status_code):
        super().__init__(message)
        self.status_code = status_code


def _configured_video_ids():
    return {
        video_id.strip()
        for video_id in os.environ.get("YOUTUBE_ALLOWED_VIDEO_IDS", "").split(",")
        if VIDEO_ID_PATTERN.fullmatch(video_id.strip())
    }


def _validate_video_url(raw_url):
    if not isinstance(raw_url, str) or not raw_url.strip():
        raise ApiError("Missing required query parameter: url", 400)

    try:
        parsed = urlsplit(raw_url.strip())
        port = parsed.port
    except ValueError as exc:
        raise ApiError("Invalid URL format", 400) from exc

    if parsed.scheme not in ("http", "https") or parsed.hostname is None:
        raise ApiError("URL must use http or https", 400)
    if parsed.username or parsed.password or port not in (None, 80, 443):
        raise ApiError("Invalid YouTube URL", 400)

    hostname = parsed.hostname.lower()
    if hostname not in ALLOWED_HOSTS and not hostname.endswith(".youtube.com"):
        raise ApiError("URL must be a YouTube video URL", 400)

    video_id = None
    if hostname == "youtu.be":
        video_id = parsed.path.strip("/").split("/", 1)[0]
    elif parsed.path == "/watch":
        from urllib.parse import parse_qs

        video_id = parse_qs(parsed.query).get("v", [None])[0]
    else:
        path_parts = parsed.path.strip("/").split("/")
        if len(path_parts) == 2 and path_parts[0] in {"embed", "shorts", "live", "v"}:
            video_id = path_parts[1]

    if not video_id or not VIDEO_ID_PATTERN.fullmatch(video_id):
        raise ApiError("URL must identify one YouTube video (playlists are not supported)", 400)

    allowed_ids = _configured_video_ids()
    if not allowed_ids:
        raise ApiError("The API has no authorized video IDs configured", 503)
    if video_id not in allowed_ids:
        raise ApiError("This video ID is not allowlisted by the API owner", 403)

    return raw_url.strip(), video_id


def _check_api_key():
    configured_key = os.environ.get("YOUTUBE_API_KEY", "")
    if not configured_key:
        raise ApiError("The API key is not configured on this server", 503)

    supplied_key = request.headers.get("X-API-Key", "")
    if not hmac.compare_digest(supplied_key.encode("utf-8"), configured_key.encode("utf-8")):
        raise ApiError("Invalid or missing API key", 401)


def _run_ytdlp(args, timeout):
    try:
        return subprocess.run(
            [sys.executable, "-m", "yt_dlp", *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise ApiError("Timed out while fetching video information", 504) from exc
    except OSError as exc:
        logger.exception("Could not start yt-dlp")
        raise ApiError("The downloader is unavailable on this server", 503) from exc


def _get_info(url):
    result = _run_ytdlp(
        ["--dump-single-json", "--no-playlist", "--no-warnings", "--skip-download", url],
        INFO_TIMEOUT_SECONDS,
    )
    if result.returncode:
        logger.warning("yt-dlp metadata lookup failed: %s", result.stderr[-1000:].strip())
        raise ApiError("Could not fetch video information", 502)
    try:
        data = json.loads(result.stdout)
    except (TypeError, json.JSONDecodeError) as exc:
        logger.error("yt-dlp returned invalid metadata")
        raise ApiError("The downloader returned invalid video information", 502) from exc
    if not isinstance(data, dict):
        logger.error("yt-dlp returned metadata with an unexpected shape")
        raise ApiError("The downloader returned invalid video information", 502)

    formats = data.get("formats")
    if not isinstance(formats, list):
        formats = []
    heights = sorted({
        int(item["height"])
        for item in formats
        if isinstance(item, dict) and isinstance(item.get("height"), (int, float))
        and 0 < item["height"] <= 4320
    }, reverse=True)
    qualities = ["best"] + [f"{height}p" for height in heights]

    return {
        "id": data.get("id"),
        "title": data.get("title") if isinstance(data.get("title"), str) and data["title"] else "Unknown title",
        "duration": data.get("duration") if isinstance(data.get("duration"), (int, float)) else None,
        "thumbnail": data.get("thumbnail"),
        "uploader": data.get("uploader") or data.get("channel"),
        "qualities": qualities,
        "_heights": heights,
    }


def _selector(quality):
    if quality == "best":
        return "bv*+ba/b"
    if not re.fullmatch(r"[1-9]\d{1,3}p", quality):
        raise ApiError("quality must be best or a supported resolution", 400)
    cap = int(quality[:-1])
    if cap > 4320:
        raise ApiError("quality must be best or a supported resolution", 400)
    return f"bv*[height<={cap}]+ba/b[height<={cap}]/b"


@youtube_api.before_request
def require_api_key():
    try:
        _check_api_key()
    except ApiError as exc:
        return {"error": str(exc)}, exc.status_code
    return None


@youtube_api.errorhandler(ApiError)
def handle_api_error(error):
    return {"error": str(error)}, error.status_code


@youtube_api.get("/info")
def video_info():
    url, _ = _validate_video_url(request.args.get("url"))
    info = _get_info(url)
    info.pop("_heights", None)
    return info


@youtube_api.get("/download")
def download_video():
    url, _ = _validate_video_url(request.args.get("url"))
    quality = request.args.get("quality", "best").lower()
    selector = _selector(quality)

    info = _get_info(url)
    if quality not in info["qualities"]:
        raise ApiError(f"Quality '{quality}' is not available for this video", 400)

    try:
        child = subprocess.Popen(
            [
                sys.executable, "-m", "yt_dlp",
                "--no-playlist", "--no-warnings",
                "-f", selector,
                "--merge-output-format", "mp4",
                "-o", "-", url,
            ],
            stdout=subprocess.PIPE,
            stderr=tempfile.TemporaryFile(),
        )
    except OSError as exc:
        logger.exception("Could not start video download")
        raise ApiError("The downloader is unavailable on this server", 503) from exc

    filename = re.sub(r"[^\w .()\-]", "_", info["title"], flags=re.UNICODE).strip()
    filename = (filename or "video")[:120] + ".mp4"

    @stream_with_context
    def stream():
        timeout = threading.Timer(DOWNLOAD_TIMEOUT_SECONDS, child.kill)
        timeout.daemon = True
        timeout.start()
        try:
            while True:
                chunk = child.stdout.read(DOWNLOAD_CHUNK_SIZE)
                if not chunk:
                    break
                yield chunk

            return_code = child.wait(timeout=DOWNLOAD_TIMEOUT_SECONDS)
            if return_code:
                child.stderr.seek(0, os.SEEK_END)
                stderr_size = child.stderr.tell()
                child.stderr.seek(max(0, stderr_size - 1000))
                logger.error(
                    "yt-dlp download failed with exit code %s: %s",
                    return_code,
                    child.stderr.read().decode("utf-8", errors="replace").strip(),
                )
        except GeneratorExit:
            raise
        except Exception:
            logger.exception("Streaming the YouTube download failed")
            raise
        finally:
            timeout.cancel()
            if child.poll() is None:
                child.kill()
                child.wait()
            child.stdout.close()
            child.stderr.close()

    response = Response(stream(), mimetype="video/mp4", direct_passthrough=True)
    response.headers["Content-Disposition"] = (
        f"attachment; filename=\"{filename}\"; "
        f"filename*=UTF-8''{quote(filename)}"
    )
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response
