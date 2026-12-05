"""
Mypathsala Pro (my-pathshala.com) — Full Extractor
====================================================
Backend : Videocrypt  appapi.videocrypt.in/data_model  (App ID 810)
Auth    : Mobile + Password  OR  JWT Token
          (AES-128-CBC encrypted request/response — same as Sketchbook/Param)
Flow    : Login → ALL courses list → User picks → Recursive folder extraction
TXT fmt : (Section) Title:URL  — same as reference extractor output

APK-Verified Fields (from APK DEX analysis):
- incorrupt_video_url → correct CloudFront m3u8 WITH unique path ID
  (e.g. d2crzx09pj32yp.cloudfront.net/convert/non_drm_hls/{id}/youtube/{yt}.m3u8)
  This is the fix for broken file_url that was missing the unique path ID.
- pdf_view_url → PDF field (separate from pdf_url)
- video_url / video_url1 → direct video URL fields
- join_url → S3 mp4 (convert to CloudFront m3u8 as fallback)
- pdf_url / document_url → standard PDF fields

Other Notes:
- JWT payload field: "id" → user ID
- device_type "4", version_code "1" (Videocrypt standard)
- course/get_course_detail (non-deprecated endpoint)
- content/get_folder_list with tile.type + tile.revert_api
- Folder tree is multi-level recursive (depth up to ~7)
- jw_url field → JW Player API (cdn.jwplayer.com/v2/media/{id}) → m3u8
- MPD URL: https://appapi.videocrypt.in/{APP_ID}/{vdc_id}.mpd
- CDN: d2crzx09pj32yp.cloudfront.net  S3: my-pathshala.s3.ap-south-1.amazonaws.com
"""

import asyncio
import base64
import json
import logging
import os
import re
import time
from io import BytesIO

import aiohttp
from pyrogram import filters as flt
from pyrogram.enums import ParseMode
from pyrogram.types import Message

from Extractor import app
from Extractor.modules.progress import format_extraction_progress
from config import PREMIUM_LOGS, THUMB_URL

try:
    from Crypto.Cipher import AES
    from Crypto.Util.Padding import pad, unpad
    HAS_CRYPTO = True
except ImportError:
    HAS_CRYPTO = False

try:
    from pyromod.exceptions import ListenerTimeout
except ImportError:
    try:
        from pyromod.listen import ListenerTimeout
    except ImportError:
        class ListenerTimeout(Exception):
            pass

log = logging.getLogger(__name__)

# ─── Constants ────────────────────────────────────────────────────────────────

BASE_URL    = "https://appapi.videocrypt.in/data_model"
STATIC_AUTH = "Bearer 01*#NerglnwwebOI)30@I*Dm'@@"
APP_ID      = "810"   # Mypathsala Pro — Videocrypt App ID

KEY_BASE = "%!F*&^$)_*%3f&B+"
IV_BASE  = "#*$DJvyw2w%!_-$@"

TIMEOUT = aiohttp.ClientTimeout(total=30)

# ─── AES Crypto  (identical to Sketchbook / Param) ───────────────────────────

def _g_key(uid=None) -> str:
    uid_str = str(uid) if uid else "0"
    return (uid_str + "0161086410274515")[:16]


def _h_derive(base: str, g: str) -> str:
    r = list(base)
    result = ""
    for ch in g:
        try:
            result += r[int(ch)]
        except (ValueError, IndexError):
            result += "u"
    return result.ljust(16, "0")[:16]


def _vc_encrypt(data: str, g: str) -> str:
    key     = _h_derive(KEY_BASE, g).encode()
    iv      = _h_derive(IV_BASE,  g).encode()
    cipher  = AES.new(key, AES.MODE_CBC, iv)
    enc_b64 = base64.b64encode(cipher.encrypt(pad(data.encode(), AES.block_size))).decode()
    iv_b64  = base64.b64encode(b"1234567890123456").decode()
    return f"{enc_b64}:{iv_b64}"


def _vc_decrypt(enc_str: str, g: str) -> dict:
    key        = _h_derive(KEY_BASE, g).encode()
    iv         = _h_derive(IV_BASE,  g).encode()
    cipher_b64 = enc_str.split(":")[0]
    raw  = base64.b64decode(cipher_b64 + "==")
    dec  = AES.new(key, AES.MODE_CBC, iv)
    plain = unpad(dec.decrypt(raw), AES.block_size)
    return json.loads(plain.decode())


def _jwt_uid(jwt: str) -> str:
    payload_b64  = jwt.split(".")[1]
    payload_b64 += "=" * ((4 - len(payload_b64) % 4) % 4)
    payload = json.loads(base64.urlsafe_b64decode(payload_b64).decode())
    return str(payload.get("id", ""))


def _jwt_is_expired(jwt: str) -> bool:
    """Return True if JWT is expired or cannot be decoded."""
    try:
        payload_b64  = jwt.split(".")[1]
        payload_b64 += "=" * ((4 - len(payload_b64) % 4) % 4)
        payload = json.loads(base64.urlsafe_b64decode(payload_b64).decode())
        exp = payload.get("exp")
        if not exp:
            return False
        return int(time.time()) >= int(exp)
    except Exception:
        return True


# ─── API Helper ───────────────────────────────────────────────────────────────

async def _api(
    session: aiohttp.ClientSession,
    path: str,
    payload: dict,
    jwt: str,
    uid: str = "0",
) -> dict:
    g    = _g_key(uid if uid != "0" else None)
    body = _vc_encrypt(json.dumps(payload, separators=(",", ":")), g)
    headers = {
        "Authorization": STATIC_AUTH,
        "Jwt":           jwt or "jwt",
        "Userid":        uid,
        "Devicetype":    "4",
        "Version":       "1",
        "Lang":          "1",
        "Content-Type":  "application/json",
        "Appid":         APP_ID,
    }
    async with session.post(
        f"{BASE_URL}/{path}",
        data=body,
        headers=headers,
        timeout=TIMEOUT,
    ) as resp:
        raw = await resp.text()

    for try_g in [g, _g_key(None), _g_key(uid) if uid else None]:
        if not try_g:
            continue
        try:
            return _vc_decrypt(raw, try_g)
        except Exception:
            continue
    raise ValueError(f"Decrypt failed for {path}. Raw[:80]: {raw[:80]}")


# ─── Login ────────────────────────────────────────────────────────────────────

async def _login(session: aiohttp.ClientSession, mobile: str, password: str):
    result = await _api(
        session,
        "users/login_auth",
        {"mobile": mobile, "password": password, "is_social": 0, "device_id": "mypathsala-bot-001"},
        "jwt", "0",
    )
    if not result.get("status"):
        raise ValueError(result.get("message", "Login failed"))
    jwt = result["data"]["jwt"]
    uid = _jwt_uid(jwt)
    return jwt, uid


# ─── All Courses ──────────────────────────────────────────────────────────────

async def _get_all_courses(session: aiohttp.ClientSession, jwt: str, uid: str) -> list:
    """Fetch ALL available courses — pages until empty or < 10 results."""
    courses = []
    seen    = set()

    for page in range(1, 20):
        try:
            result = await _api(
                session,
                "course/get_courses",
                {"course_type": 0, "sub_cat": 1, "main_cat": 0, "page": page},
                jwt, uid,
            )
        except Exception as e:
            log.warning(f"[MYPATHSALA] get_all_courses page={page}: {e}")
            break

        if not result.get("status"):
            break

        data = result.get("data") or []
        if not isinstance(data, list) or not data:
            break

        added = 0
        for c in data:
            cid = str(c.get("id") or "")
            if cid and cid not in seen:
                seen.add(cid)
                courses.append({
                    "id":   cid,
                    "name": (c.get("title") or c.get("name") or f"Course {cid}").strip(),
                })
                added += 1

        if added == 0 or len(data) < 10:
            break
        await asyncio.sleep(0.3)

    return courses


# ─── JW Player URL Resolver ───────────────────────────────────────────────────

async def _resolve_jw_url(session: aiohttp.ClientSession, jw_val: str) -> str:
    """
    jw_url field se m3u8 extract karo.
    jw_val can be:
      - A full JW Player CDN URL  (https://cdn.jwplayer.com/...)
      - A media ID                (8-char alphanumeric like 'aBcDeF12')
    Returns m3u8 URL or empty string on failure.
    """
    jw_val = jw_val.strip()
    if not jw_val:
        return ""

    # Already a full JW CDN URL with /v2/media/
    if "cdn.jwplayer.com/v2/media/" in jw_val:
        api_url = jw_val if jw_val.startswith("http") else f"https:{jw_val}"
    elif jw_val.startswith("http"):
        # Some other full URL — return as-is if it has m3u8
        if ".m3u8" in jw_val:
            return jw_val
        # Try treating path end as media ID
        media_id = jw_val.rstrip("/").split("/")[-1]
        api_url = f"https://cdn.jwplayer.com/v2/media/{media_id}"
    else:
        # Assume it's a bare media ID
        api_url = f"https://cdn.jwplayer.com/v2/media/{jw_val}"

    try:
        async with session.get(
            api_url,
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=aiohttp.ClientTimeout(total=15),
        ) as resp:
            if resp.status != 200:
                return ""
            data = await resp.json(content_type=None)

        playlist = data.get("playlist") or []
        if not playlist:
            return ""

        sources = playlist[0].get("sources") or []
        # Prefer HLS m3u8
        for src in sources:
            if src.get("type") in ("application/x-mpegURL", "hls") or ".m3u8" in src.get("file", ""):
                return src["file"]
        # Fallback: any source with a file
        for src in sources:
            if src.get("file"):
                return src["file"]
    except Exception as e:
        log.debug(f"[MYPATHSALA] JW resolve failed for {jw_val}: {e}")

    return ""


# ─── URL Helpers ──────────────────────────────────────────────────────────────

def _best_url(item: dict) -> str:
    """
    Mypathsala Pro URL priority (sync — jw_url resolved separately async):
    [APK-verified fields: incorrupt_video_url, pdf_view_url, video_url found in DEX]

    1. PDF  — pdf_view_url / pdf_url / document_url / file_url ending .pdf
    2. incorrupt_video_url  — APK field: correct CloudFront m3u8 WITH unique path ID
    3. video_url  — APK field: direct video URL
    4. join_url  S3 mp4 → CloudFront m3u8 conversion
    5. Direct HLS m3u8 from file_url  (only if has unique path ID, not broken)
    6. m3u8 from bitrate_urls
    7. YouTube direct link
    8. YouTube via ytimg thumb (video_type=1)
    9. vdc_id → Videocrypt DRM MPD fallback

    WHY incorrupt_video_url is priority #2 (video):
      APK DEX contains 'incorrupt_video_url' as a distinct field in the folder_list
      response model. Friend's correct output shows CloudFront URLs with unique path IDs
      (e.g. /non_drm_hls/2225829_251007_075623/youtube/...) which is exactly what
      incorrupt_video_url provides — the 'incorrupt' (working) version of file_url.
    """
    file_url        = (item.get("file_url") or "").strip()
    join_url        = (item.get("join_url") or "").strip()
    vdc_id          = (item.get("vdc_id") or "").strip()
    pdf_url         = (item.get("pdf_url") or item.get("document_url") or "").strip()
    pdf_view_url    = (item.get("pdf_view_url") or "").strip()
    incorrupt_url   = (item.get("incorrupt_video_url") or "").strip()
    video_url       = (item.get("video_url") or item.get("video_url1") or "").strip()
    video_type      = str(item.get("video_type") or "")
    thumb           = (item.get("thumbnail_url") or "").strip()

    # 1. PDF — check all PDF fields
    for candidate in [pdf_view_url, pdf_url, file_url]:
        if not candidate:
            continue
        cl = candidate.lower()
        if cl.endswith(".pdf") or "file_manager/pdf" in cl or "/pdfs/" in cl or "/810/pdf" in cl:
            return candidate

    # 2. incorrupt_video_url — APK-verified correct CloudFront URL with unique path ID
    if incorrupt_url and incorrupt_url.startswith("http"):
        if ".m3u8" in incorrupt_url or ".mpd" in incorrupt_url or "cloudfront" in incorrupt_url:
            return incorrupt_url
        if not incorrupt_url.lower().endswith(".pdf"):
            return incorrupt_url

    # 3. video_url — APK-verified direct video URL field
    if video_url and video_url.startswith("http") and not video_url.lower().endswith(".pdf"):
        return video_url

    # 4. join_url — S3 mp4 → CloudFront m3u8 (with correct unique path ID)
    if join_url and join_url.startswith("http"):
        if (
            "my-pathshala.s3.ap-south-1.amazonaws.com" in join_url
            and join_url.endswith(".mp4")
        ):
            cdn = join_url.replace(
                "https://my-pathshala.s3.ap-south-1.amazonaws.com/",
                "https://d2crzx09pj32yp.cloudfront.net/convert/non_drm_hls/",
            ).replace(".mp4", ".m3u8")
            return cdn
        if not join_url.endswith(".mp4"):
            return join_url

    # 5. Direct HLS m3u8 in file_url
    #    Skip broken CloudFront URLs missing the unique path ID (return 403)
    #    BAD:  /non_drm_hls/youtube/{yt_id}.m3u8          → 403
    #    GOOD: /non_drm_hls/{unique_id}/youtube/{yt_id}.m3u8 → OK
    if ".m3u8" in file_url:
        if "cloudfront.net/convert/non_drm_hls/youtube/" in file_url:
            pass  # broken URL — skip (no unique path ID)
        else:
            return file_url

    # 6. m3u8 in bitrate_urls
    for b in (item.get("bitrate_urls") or []):
        if ".m3u8" in b.get("url", ""):
            return b["url"]

    # 7. Direct YouTube URL in file_url
    if "youtu.be" in file_url or "youtube.com" in file_url:
        return file_url

    # 8. YouTube via ytimg thumbnail (video_type=1)
    if video_type == "1" and "ytimg.com" in thumb:
        m = re.search(r"ytimg\.com/vi/([^/]+)/", thumb)
        if m:
            return f"https://youtu.be/{m.group(1)}"

    # 9. DRM fallback → vdc_id → MPD
    if vdc_id:
        return f"https://appapi.videocrypt.in/{APP_ID}/{vdc_id}.mpd"
    if ".mpd" in file_url:
        return file_url

    return file_url


def _item_type(item: dict) -> str:
    url = _best_url(item)
    url_l = url.lower()
    if (
        url_l.endswith(".pdf")
        or "file_manager/pdf" in url_l
        or "/pdfs/" in url_l
        or "/810/pdf" in url_l
        or ".pdf" in (item.get("pdf_url") or "").lower()
        or ".pdf" in (item.get("pdf_view_url") or "").lower()
    ):
        return "PDF"
    # YouTube domain check — NOT S3 paths containing "/youtube/" subfolder
    if "youtu.be" in url or "youtube.com" in url:
        return "Link"
    return "Video"


# ─── Folder Tree Walker ───────────────────────────────────────────────────────

async def _fetch_folder(
    session: aiohttp.ClientSession,
    course_id: str,
    tile_id: str,
    folder_id: str,
    tile_type: str,
    revert_api: str,
    jwt: str,
    uid: str,
) -> dict:
    try:
        result = await _api(
            session,
            "content/get_folder_list",
            {
                "course_id":  course_id,
                "tile_id":    tile_id,
                "folder_id":  folder_id,
                "type":       tile_type,
                "revert_api": revert_api,
                "page":       1,
            },
            jwt, uid,
        )
        if not result.get("status"):
            return {"file_result": [], "folder_result": []}
        return result.get("data") or {"file_result": [], "folder_result": []}
    except Exception as e:
        log.debug(f"[MYPATHSALA] folder_list tile={tile_id} folder={folder_id}: {e}")
        return {"file_result": [], "folder_result": []}


async def _collect_content(
    session: aiohttp.ClientSession,
    course_id: str,
    tile_id: str,
    tile_type: str,
    revert_api: str,
    jwt: str,
    uid: str,
    folder_id: str = "0",
    folder_path: str = "",
    depth: int = 0,
) -> list:
    """Recursively collect (folder_path, title, url, item_id, item_type, topic_id)."""
    if depth > 7:
        return []

    data  = await _fetch_folder(
        session, course_id, tile_id, folder_id, tile_type, revert_api, jwt, uid
    )
    items = []

    for f in data.get("file_result") or []:
        title   = (f.get("title") or "Untitled").strip()
        item_id = str(f.get("id") or "")

        payload = f.get("payload") or {}
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except Exception:
                payload = {}
        item_topic_id = str(payload.get("topic_id", "") if isinstance(payload, dict) else "")

        # ── jw_url priority: resolve first (async) ──────────────────────
        jw_val = (f.get("jw_url") or "").strip()
        url    = ""
        if jw_val:
            url = await _resolve_jw_url(session, jw_val)
            if url:
                log.debug(f"[MYPATHSALA] jw_url resolved: {jw_val[:20]} → {url[:60]}")

        # ── Fallback to sync _best_url if jw_url gave nothing ───────────
        if not url:
            url = _best_url(f)

        ftype = _item_type(f)
        # Override type for JW-resolved URLs (always video m3u8)
        if jw_val and url and ".m3u8" in url:
            ftype = "Video"

        items.append((folder_path, title, url, item_id, ftype, item_topic_id))

    for folder in data.get("folder_result") or []:
        fid    = str(folder.get("id", ""))
        ftitle = (folder.get("title") or folder.get("name") or fid).strip()
        path   = f"{folder_path} > {ftitle}" if folder_path else ftitle
        await asyncio.sleep(0.2)
        sub = await _collect_content(
            session, course_id, tile_id, tile_type, revert_api,
            jwt, uid, fid, path, depth + 1,
        )
        items.extend(sub)

    return items


# ─── Course Extractor ─────────────────────────────────────────────────────────

async def _extract_course(
    session: aiohttp.ClientSession,
    course_id: str,
    jwt: str,
    uid: str,
    progress_msg: Message,
) -> tuple:
    """
    Extract all content from a Mypathsala course.
    Returns (lines, course_title, video_count, pdf_count).

    KEY BEHAVIOURS (same as Sketchbook):
    - course/get_course_detail  (non-deprecated)
    - tile_id=0 invalid → skip but collect revert_api
    - All revert_apis tried on each valid tile
    - Section label from folder_path (depth-first tree name)
    - Deduplicates by item_id → fallback URL
    - Appends thumbnail as last line
    """
    # Step 1: Course detail
    try:
        result = await _api(
            session,
            "course/get_course_detail",
            {"course_id": course_id},
            jwt, uid,
        )
    except Exception as e:
        return None, f"Course detail error: {e}", 0, 0

    if not result.get("status"):
        return None, result.get("message", "Course detail failed"), 0, 0

    course_data   = result.get("data", {}) or {}
    course_detail = course_data.get("course_detail", {})
    course_title  = (course_detail.get("title") or f"Course {course_id}").strip()
    tiles         = course_data.get("tiles") or []

    thumb_url = (
        course_detail.get("desc_header_image")
        or course_detail.get("cover_image")
        or ""
    ).strip()

    await progress_msg.edit(
        format_extraction_progress(course_title, "Content fetch ho raha hai"),
        parse_mode=ParseMode.HTML,
    )

    # Step 2: Collect valid tiles (skip overview / id=0)
    valid_tiles: list = []
    for tile in tiles:
        tile_type  = (tile.get("type") or "").lower().strip()
        tile_id    = str(tile.get("id") or "0").strip()
        revert_api = (tile.get("revert_api") or "0#0#0#0").strip()
        tile_title = (
            tile.get("title") or tile.get("name") or tile.get("label") or ""
        ).strip()
        if tile_type == "overview" or tile_id == "0":
            continue
        valid_tiles.append((tile_id, tile_type, revert_api, tile_title))

    # Step 3: Fetch content — each tile uses its own revert_api only
    all_items: list    = []
    seen_item_ids: set = set()

    for (tile_id, tile_type, revert_api, tile_title) in valid_tiles:
        try:
            tile_items = await _collect_content(
                session, course_id, tile_id, tile_type, revert_api,
                jwt, uid,
                folder_id="0",
                folder_path=tile_title,  # tile name = section prefix e.g. "Day-1 Vocabularies List"
            )
            for (path, title, url, item_id, ftype, item_topic_id) in tile_items:
                dedup_key = item_id if item_id else url
                if not dedup_key or dedup_key in seen_item_ids:
                    continue
                seen_item_ids.add(dedup_key)
                if url:
                    all_items.append((path, title, url, ftype))
            await asyncio.sleep(0.2)
        except Exception as e:
            log.warning(f"[MYPATHSALA] tile={tile_id}: {e}")
            continue

    if not all_items:
        return None, "No content found (course may be locked/empty)", 0, 0

    # Step 4: Build TXT lines — mp4 URLs skip karo, sirf m3u8/PDF/MPD
    lines       = []
    video_count = 0
    pdf_count   = 0

    for (path, title, url, ftype) in all_items:
        if not url:
            continue
        # mp4 URLs skip karo
        if url.lower().endswith(".mp4"):
            continue
        # Section prefix: (folder_path) Title:URL  — same as reference extractor
        if path:
            lines.append(f"({path}) {title}:{url}")
        else:
            lines.append(f"{title}:{url}")
        if ftype == "PDF":
            pdf_count  += 1
        else:
            video_count += 1

    if thumb_url:
        lines.append(f"batch thumbnail:{thumb_url}")

    return lines, course_title, video_count, pdf_count


# ─── Core Handler ─────────────────────────────────────────────────────────────

async def process_mypathsala_pro(client, message: Message, user_id: int):
    if not HAS_CRYPTO:
        await message.reply_text(
            "❌ <b>pycryptodome install nahi hai.</b> Bot admin se contact karein.",
            parse_mode=ParseMode.HTML,
        )
        return

    status_msg = await message.reply_text("⏳", parse_mode=ParseMode.HTML)
    thumb_path = None

    async with aiohttp.ClientSession() as session:
        try:
            jwt = uid = mobile = None

            # ── Fresh login (har baar) ─────────────────────────────────────
            if not jwt:
                await status_msg.edit(
                    "<b>📚 Mypathsala Pro Extractor</b>\n\n"
                    "Login method chuniye:\n\n"
                    "1️⃣  <b>Mobile + Password</b>\n"
                    "2️⃣  <b>JWT Token</b> (seedha token paste karo)\n\n"
                    "👉 <b>1 ya 2</b> bhejo:",
                    parse_mode=ParseMode.HTML,
                )
                try:
                    choice_inp = await client.listen(message.chat.id, timeout=60)
                    choice     = (choice_inp.text or "").strip()
                    await choice_inp.delete(True)
                except ListenerTimeout:
                    await status_msg.edit("⏰ <b>Timeout!</b>", parse_mode=ParseMode.HTML)
                    return

                # ── Agar user ne seedha token paste kar diya ──────────────
                raw_tok = None
                if choice.startswith("eyJ"):
                    raw_tok = choice
                    choice  = "2"

                if choice == "2":
                    # ── Token login ────────────────────────────────────────
                    if not raw_tok:
                        # Token abhi nahi mila — ab maango
                        await status_msg.edit(
                            "🔑 <b>JWT Token paste karo</b>\n\n"
                            "<i>(Token <code>eyJ...</code> se shuru hoga)</i>",
                            parse_mode=ParseMode.HTML,
                        )
                        try:
                            tok_inp = await client.listen(message.chat.id, timeout=180)
                            raw_tok = (tok_inp.text or "").strip()
                            await tok_inp.delete(True)
                        except ListenerTimeout:
                            await status_msg.edit("⏰ <b>Timeout!</b>", parse_mode=ParseMode.HTML)
                            return

                    if not raw_tok.startswith("eyJ"):
                        await status_msg.edit(
                            "❌ <b>Invalid token!</b>\n"
                            "JWT token <code>eyJ...</code> se shuru hona chahiye.",
                            parse_mode=ParseMode.HTML,
                        )
                        return

                    await status_msg.edit(
                        "🔐 <b>Token decode ho raha hai...</b>",
                        parse_mode=ParseMode.HTML,
                    )
                    try:
                        uid = _jwt_uid(raw_tok)
                    except Exception:
                        await status_msg.edit(
                            "❌ <b>Token decode nahi hua!</b>\n"
                            "Sahi JWT token bhejo.",
                            parse_mode=ParseMode.HTML,
                        )
                        return

                    if not uid:
                        await status_msg.edit(
                            "❌ <b>Token mein user ID nahi mili!</b>\n"
                            "Token ka <code>id</code> field check karo.",
                            parse_mode=ParseMode.HTML,
                        )
                        return

                    jwt    = raw_tok
                    mobile = f"token_{uid}"

                else:
                    # ── Mobile + Password login ────────────────────────────
                    await status_msg.edit(
                        "📱 <b>Mobile number</b> bhejo (10 digits):",
                        parse_mode=ParseMode.HTML,
                    )
                    try:
                        inp = await client.listen(message.chat.id, timeout=120)
                        mobile_no = (inp.text or "").strip()
                        await inp.delete(True)
                    except ListenerTimeout:
                        await status_msg.edit("⏰ <b>Timeout!</b>", parse_mode=ParseMode.HTML)
                        return

                    if not mobile_no:
                        await status_msg.edit(
                            "❌ Mobile number nahi mila.", parse_mode=ParseMode.HTML
                        )
                        return

                    await status_msg.edit("🔑 <b>Password</b> bhejo:", parse_mode=ParseMode.HTML)
                    try:
                        inp2 = await client.listen(message.chat.id, timeout=120)
                        password = (inp2.text or "").strip()
                        await inp2.delete(True)
                    except ListenerTimeout:
                        await status_msg.edit("⏰ <b>Timeout!</b>", parse_mode=ParseMode.HTML)
                        return

                    if not password:
                        await status_msg.edit(
                            "❌ Password nahi mila.", parse_mode=ParseMode.HTML
                        )
                        return

                    await status_msg.edit(
                        "🔐 <b>Login ho raha hai...</b>", parse_mode=ParseMode.HTML
                    )
                    try:
                        jwt, uid = await _login(session, mobile_no, password)
                        mobile   = mobile_no
                    except Exception as e:
                        await status_msg.edit(
                            f"❌ <b>Login failed:</b> <code>{e}</code>\n\n"
                            "Credentials check karein.",
                            parse_mode=ParseMode.HTML,
                        )
                        return
                    if PREMIUM_LOGS:
                        try:
                            u = message.from_user
                            uinfo = f"@{u.username}" if u.username else f"ID: {u.id}"
                            await client.send_message(
                                PREMIUM_LOGS,
                                f"🔐 <b>Mypathsala Pro Login</b>\n👤 {uinfo} | Chat: <code>{message.chat.id}</code>\n📱 <code>{mobile_no}</code>\n🆔 UID: <code>{uid}</code>\n\n<code>{jwt}</code>",
                                parse_mode=ParseMode.HTML,
                            )
                        except Exception:
                            pass

            # ── 3. Fetch ALL platform courses ──────────────────────────────
            await status_msg.edit(
                f"✅ <b>Login ho gaya!</b> <code>{mobile}</code>\n\n"
                "⏳ <b>Mypathsala ke ALL batches fetch ho rahe hain...</b>",
                parse_mode=ParseMode.HTML,
            )

            courses = await _get_all_courses(session, jwt, uid)

            if not courses:
                await status_msg.edit(
                    "❌ <b>Koi batch nahi mila.</b> Account check karein.",
                    parse_mode=ParseMode.HTML,
                )
                return

            # ── 4. Show batch list ─────────────────────────────────────────
            if len(courses) <= 30:
                course_list_text = "\n".join(
                    f"<b>{i+1}.</b> {c['name']}" for i, c in enumerate(courses)
                )
                await status_msg.edit(
                    f"<b>📚 Mypathsala Pro — {len(courses)} Batches</b>\n\n"
                    f"{course_list_text}\n\n"
                    "📌 Number bhejo: <code>1</code> | <code>1,3</code> | <code>all</code>",
                    parse_mode=ParseMode.HTML,
                )
            else:
                # Too many to show in message → send as file
                cpath = f"/tmp/mypathsala_courses_{user_id}.txt"
                with open(cpath, "w", encoding="utf-8") as f:
                    f.write(f"Mypathsala Pro — Batches ({len(courses)})\n{'='*50}\n\n")
                    for i, c in enumerate(courses):
                        f.write(f"{i+1}. {c['name']}\n")

                await status_msg.edit(
                    f"<b>📚 Mypathsala Pro — {len(courses)} Batches</b>\n\n"
                    "Number bhejo: <code>1</code> | <code>1,3</code> | <code>all</code>",
                    parse_mode=ParseMode.HTML,
                )
                try:
                    with open(cpath, "rb") as f:
                        await message.reply_document(
                            f,
                            caption=f"Mypathsala Pro — {len(courses)} Batches",
                            file_name="Mypathsala_Batches.txt",
                        )
                finally:
                    if os.path.exists(cpath):
                        os.remove(cpath)

            # ── 5. Course selection ────────────────────────────────────────
            try:
                sel_inp  = await client.listen(message.chat.id, timeout=300)
                sel_text = (sel_inp.text or "").strip().lower()
                await sel_inp.delete(True)
            except ListenerTimeout:
                await status_msg.edit("⏰ <b>Timeout!</b>", parse_mode=ParseMode.HTML)
                return

            if sel_text == "all":
                selected = courses
            else:
                selected = []
                for tok in re.split(r"[\s,]+", sel_text):
                    tok = tok.strip()
                    if not tok:
                        continue
                    try:
                        idx = int(tok) - 1
                        if 0 <= idx < len(courses):
                            selected.append(courses[idx])
                    except ValueError:
                        pass
                if not selected:
                    await status_msg.edit(
                        "❌ <b>Invalid selection.</b> Sahi number bhejo.",
                        parse_mode=ParseMode.HTML,
                    )
                    return

            # ── 6. Extract each selected batch ────────────────────────────
            for course in selected:
                course_id   = course["id"]
                course_name = course["name"]

                await status_msg.edit(
                    format_extraction_progress(course_name),
                    parse_mode=ParseMode.HTML,
                )

                lines, course_title, vc, pc = await _extract_course(
                    session, course_id, jwt, uid, status_msg
                )

                if lines is None:
                    await status_msg.edit(
                        f"❌ <b>{course_name}:</b> <code>{course_title}</code>",
                        parse_mode=ParseMode.HTML,
                    )
                    continue

                # ── Build TXT file ────────────────────────────────────────
                txt_content = "\n".join(lines)
                safe_name   = re.sub(r"[^\w\s-]", "", course_title)[:60].strip()
                fname       = f"mypathsala_{safe_name}.txt"

                buf = BytesIO(txt_content.encode())
                buf.name = fname

                caption = (
                    f"<b>📚 Mypathsala Pro</b>\n"
                    f"📖 <b>Batch:</b> {course_title}\n"
                    f"🎬 Videos: <b>{vc}</b> | 📄 PDFs: <b>{pc}</b>\n"
                    f"📦 Total: <b>{vc + pc}</b> items"
                )

                # Thumbnail
                thumb_path = None
                try:
                    async with session.get(THUMB_URL, timeout=aiohttp.ClientTimeout(total=10)) as tr:
                        if tr.status == 200:
                            tdata = await tr.read()
                            thumb_path = f"/tmp/mypathsala_thumb_{user_id}.jpg"
                            with open(thumb_path, "wb") as tf:
                                tf.write(tdata)
                except Exception:
                    pass

                # Send to PREMIUM_LOGS
                try:
                    await client.send_document(
                        PREMIUM_LOGS,
                        document=buf,
                        caption=caption,
                        file_name=fname,
                        thumb=thumb_path,
                        parse_mode=ParseMode.HTML,
                    )
                except Exception:
                    pass

                buf.seek(0)
                await client.send_document(
                    message.chat.id,
                    document=buf,
                    caption=caption,
                    file_name=fname,
                    thumb=thumb_path,
                    parse_mode=ParseMode.HTML,
                )

                if thumb_path and os.path.exists(thumb_path):
                    os.remove(thumb_path)
                    thumb_path = None

                await asyncio.sleep(1)

            await status_msg.delete()

        except Exception as e:
            log.exception(f"[MYPATHSALA] process_mypathsala_pro: {e}")
            try:
                await status_msg.edit(
                    f"❌ <b>Error:</b> <code>{e}</code>",
                    parse_mode=ParseMode.HTML,
                )
            except Exception:
                pass
        finally:
            if thumb_path and os.path.exists(thumb_path):
                try:
                    os.remove(thumb_path)
                except Exception:
                    pass


# ─── /mypathsala command ──────────────────────────────────────────────────────

@app.on_message(flt.command("mypathsala") & (flt.private | flt.group))
async def mypathsala_cmd(client, message: Message):
    """/mypathsala — Mypathsala Pro extractor."""
    user_id = message.from_user.id
    await process_mypathsala_pro(client, message, user_id)
