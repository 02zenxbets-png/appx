import io
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import app
import youtube_api


VIDEO_URL = "https://www.youtube.com/watch?v=xgBFlnE2zI4"
VIDEO_ID = "xgBFlnE2zI4"


def _configure_api(monkeypatch):
    monkeypatch.setenv("YOUTUBE_API_KEY", "test-api-key")
    monkeypatch.setenv("YOUTUBE_ALLOWED_VIDEO_IDS", VIDEO_ID)


def _metadata_result():
    return subprocess.CompletedProcess(
        args=[],
        returncode=0,
        stdout=json.dumps({
            "id": VIDEO_ID,
            "title": "Authorized test video",
            "duration": 120,
            "thumbnail": "https://i.ytimg.com/vi/xgBFlnE2zI4/hqdefault.jpg",
            "uploader": "Example channel",
            "formats": [{"height": 360}, {"height": 720}, {"height": 1080}],
        }),
        stderr="",
    )


def test_health_endpoint_stays_public():
    response = app.app.test_client().get("/health")

    assert response.status_code == 200


def test_info_returns_metadata_and_only_supported_quality_options(monkeypatch):
    _configure_api(monkeypatch)
    monkeypatch.setattr(youtube_api, "_run_ytdlp", lambda args, timeout: _metadata_result())

    response = app.app.test_client().get(
        "/api/youtube/info",
        query_string={"url": VIDEO_URL},
        headers={"X-API-Key": "test-api-key"},
    )

    assert response.status_code == 200
    assert response.json == {
        "id": VIDEO_ID,
        "title": "Authorized test video",
        "duration": 120,
        "thumbnail": "https://i.ytimg.com/vi/xgBFlnE2zI4/hqdefault.jpg",
        "uploader": "Example channel",
        "qualities": ["best", "1080p", "720p", "360p"],
    }


def test_info_requires_key_and_allowlisted_video(monkeypatch):
    _configure_api(monkeypatch)
    client = app.app.test_client()

    missing_key = client.get("/api/youtube/info", query_string={"url": VIDEO_URL})
    other_video = client.get(
        "/api/youtube/info",
        query_string={"url": "https://youtu.be/abcdefghijk"},
        headers={"X-API-Key": "test-api-key"},
    )

    assert missing_key.status_code == 401
    assert other_video.status_code == 403


def test_info_requires_allowlist_configuration(monkeypatch):
    monkeypatch.setenv("YOUTUBE_API_KEY", "test-api-key")
    monkeypatch.delenv("YOUTUBE_ALLOWED_VIDEO_IDS", raising=False)

    response = app.app.test_client().get(
        "/api/youtube/info",
        query_string={"url": VIDEO_URL},
        headers={"X-API-Key": "test-api-key"},
    )

    assert response.status_code == 503


def test_info_rejects_non_youtube_and_malformed_urls(monkeypatch):
    _configure_api(monkeypatch)
    client = app.app.test_client()
    headers = {"X-API-Key": "test-api-key"}

    external = client.get(
        "/api/youtube/info",
        query_string={"url": "https://youtube.com.evil.example/watch?v=xgBFlnE2zI4"},
        headers=headers,
    )
    malformed_port = client.get(
        "/api/youtube/info",
        query_string={"url": "https://youtube.com:bad/watch?v=xgBFlnE2zI4"},
        headers=headers,
    )

    assert external.status_code == 400
    assert malformed_port.status_code == 400


def test_download_streams_mp4_and_stops_child(monkeypatch):
    _configure_api(monkeypatch)
    monkeypatch.setattr(youtube_api, "_run_ytdlp", lambda args, timeout: _metadata_result())

    class FakeProcess:
        def __init__(self, *args, **kwargs):
            self.stdout = io.BytesIO(b"fake-mp4-content")
            self.stderr = kwargs["stderr"]
            self.returncode = 0
            self.killed = False

        def wait(self, timeout=None):
            return self.returncode

        def poll(self):
            return self.returncode

        def kill(self):
            self.killed = True
            self.returncode = -9

    processes = []

    def fake_popen(*args, **kwargs):
        process = FakeProcess(*args, **kwargs)
        processes.append(process)
        return process

    monkeypatch.setattr(youtube_api.subprocess, "Popen", fake_popen)

    response = app.app.test_client().get(
        "/api/youtube/download",
        query_string={"url": VIDEO_URL, "quality": "720p"},
        headers={"X-API-Key": "test-api-key"},
    )

    assert response.status_code == 200
    assert response.mimetype == "video/mp4"
    assert response.data == b"fake-mp4-content"
    assert "Authorized test video.mp4" in response.headers["Content-Disposition"]
    assert processes[0].stdout.closed


def test_download_rejects_unavailable_quality(monkeypatch):
    _configure_api(monkeypatch)
    monkeypatch.setattr(youtube_api, "_run_ytdlp", lambda args, timeout: _metadata_result())

    response = app.app.test_client().get(
        "/api/youtube/download",
        query_string={"url": VIDEO_URL, "quality": "1440p"},
        headers={"X-API-Key": "test-api-key"},
    )

    assert response.status_code == 400
