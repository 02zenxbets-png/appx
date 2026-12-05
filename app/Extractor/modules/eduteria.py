import asyncio
import json
import base64
import os
import re
import aiohttp

from pyrogram import Client, filters
from pyrogram.types import (
    Message, InlineKeyboardMarkup, InlineKeyboardButton, CallbackQuery
)

try:
    from Crypto.Cipher import AES
    from Crypto.Util.Padding import pad, unpad
    CRYPTO_AVAILABLE = True
except ImportError:
    CRYPTO_AVAILABLE = False

from Extractor import app
from Extractor.core.func import *
from config import CHANNEL_ID, THUMB_URL

# ─────────────────────────────────────────────────────────────────────────────
# CONSTANTS
# ─────────────────────────────────────────────────────────────────────────────

API_BASE        = "https://appapi.videocrypt.in/data_model"
API_AUTH        = "Bearer 01*#NerglnwwebOI)30@I*Dm'@@"
EDUTERIA_APPID  = "166"          # hardcoded for eduteria.live

_L_KEY  = "%!F*&^$)_*%3f&B+"
_Y_KEY  = "#*$DJvyw2w%!_-$@"

# ─────────────────────────────────────────────────────────────────────────────
# ENCRYPTION HELPERS  (mirrors Videocrypt JS encrypt module)
# ─────────────────────────────────────────────────────────────────────────────

def _shuffle(base_str: str, positions_str: str) -> str:
    """JS: h(e,t) — pick chars from base_str at indices from positions_str"""
    r = list(base_str)
    result = ""
    for c in positions_str:
        if c.isdigit():
            idx = int(c)
            result += r[idx] if 0 <= idx < len(r) else "undefined"
        else:
            result += "undefined"
    return result


def _fit16(s: str) -> str:
    if len(s) < 16:
        return s.ljust(16, "0")
    return s[:16]


def _get_kv(t):
    """Return (key_bytes, iv_bytes) for AES-128-CBC"""
    if t:
        k = _fit16(_shuffle(_L_KEY, str(t)))
        v = _fit16(_shuffle(_Y_KEY, str(t)))
    else:
        k = _fit16(_L_KEY)
        v = _fit16(_Y_KEY)
    return k.encode(), v.encode()


def vc_encrypt(data: dict, t=None) -> str:
    if not CRYPTO_AVAILABLE:
        raise RuntimeError("pycryptodome not installed")
    raw = json.dumps(data, separators=(",", ":"))
    key, iv = _get_kv(t)
    cipher = AES.new(key, AES.MODE_CBC, iv)
    ct = base64.b64encode(cipher.encrypt(pad(raw.encode(), 16))).decode()
    suffix = base64.b64encode(b"1234567890123456").decode()
    return f"{ct}:{suffix}"


def vc_decrypt(enc_str: str, t=None) -> dict:
    if not CRYPTO_AVAILABLE:
        raise RuntimeError("pycryptodome not installed")
    key, iv = _get_kv(t)
    data_b64 = enc_str.split(":")[0]
    cipher = AES.new(key, AES.MODE_CBC, iv)
    return json.loads(unpad(cipher.decrypt(base64.b64decode(data_b64)), 16).decode())


def _p3_key(user_id) -> str:
    """p3() — AES key derived from user_id (for authenticated API calls)"""
    uid = str(user_id) if user_id else "0"
    return (uid + "0161086410274515")[:16]

# ─────────────────────────────────────────────────────────────────────────────
# HTTP POST
# Server returns PLAIN ENCRYPTED TEXT (not JSON wrapper)
# ─────────────────────────────────────────────────────────────────────────────

def _headers(jwt: str, user_id, app_id: str = EDUTERIA_APPID) -> dict:
    return {
        "Jwt":           jwt,
        "Userid":        str(user_id),
        "Devicetype":    "4",
        "Version":       "1",
        "Lang":          "1",
        "Content-Type":  "application/json",
        "Authorization": API_AUTH,
        "Appid":         str(app_id),
    }


async def _post(endpoint: str, payload_enc: str, headers: dict) -> str:
    """POST encrypted payload → return raw encrypted response text"""
    url = f"{API_BASE}/{endpoint}"
    async with aiohttp.ClientSession() as s:
        async with s.post(url, data=payload_enc, headers=headers) as r:
            return await r.text()

# ─────────────────────────────────────────────────────────────────────────────
# URL HELPERS
# ─────────────────────────────────────────────────────────────────────────────

def _hls_from_bitrate(bitrate_urls: list) -> str:
    """
    Construct channel_vod_non_drm_hls HLS URL from bitrate_urls download URL.

    Download URL pattern:
      https://d1i3vm6evcjhiu.cloudfront.net/file_library/videos/download/{vid_id}/{ts_key}/{ts_hash}_{quality}
    HLS URL constructed:
      https://d25bmsb5akhb4m.cloudfront.net/file_library/videos/channel_vod_non_drm_hls/{vid_id}/{ts_hash}/{ts_hash}_{last7}.m3u8

    Example:
      download/4570854/KEY/175985366537749129085_720p
      → channel_vod_non_drm_hls/4570854/175985366537749129085/175985366537749129085_9129085.m3u8
    """
    if not bitrate_urls:
        return ""
    try:
        entry = bitrate_urls[0]
        url = entry.get("url", "") if isinstance(entry, dict) else str(entry)
        if not url:
            return ""
        # If already an m3u8, return directly
        if url.endswith(".m3u8"):
            return url
        if "/download/" not in url:
            return ""
        after = url.split("/download/")[1]   # {vid_id}/{ts_key}/{ts_hash}_{quality}
        parts = after.split("/")
        if len(parts) < 3:
            return ""
        vid_id    = parts[0]
        filename  = parts[2]                  # {ts_hash}_{quality}
        hash_part = filename.rsplit("_", 1)[0]
        last7     = hash_part[-7:]
        return (
            f"https://d25bmsb5akhb4m.cloudfront.net/file_library/videos"
            f"/channel_vod_non_drm_hls/{vid_id}/{hash_part}/{hash_part}_{last7}.m3u8"
        )
    except Exception:
        return ""


def _video_url(v: dict) -> str:
    """
    Get best URL for a video item.
    Priority:
      1. incorrupt_video_url → direct HLS m3u8 (Android app primary field)
      2. video_url1          → alternate HLS m3u8 field
      3. file_url            → direct HLS/video link (if starts with http)
      4. bitrate_urls        → construct HLS m3u8 from download URL
      5. vdc_id              → appapi.videocrypt.in MPD (DRM fallback only)
      6. Short file_url      → YouTube
    """
    # 1. incorrupt_video_url — Android app primary HLS field
    incorrupt = (v.get("incorrupt_video_url") or "").strip()
    if incorrupt and incorrupt.startswith("http"):
        return incorrupt

    # 2. video_url1 — alternate HLS field
    vid_url1 = (v.get("video_url1") or "").strip()
    if vid_url1 and vid_url1.startswith("http"):
        return vid_url1

    # 3. file_url = direct HLS / video link
    file_url = (v.get("file_url") or "").strip()
    if file_url and file_url.startswith("http"):
        return file_url

    # 4. bitrate_urls → construct HLS m3u8
    bitrate = v.get("bitrate_urls", [])
    if bitrate:
        hls = _hls_from_bitrate(bitrate)
        if hls:
            return hls

    # 5. vdc_id → MPD (last resort, DRM content)
    vdc = (v.get("vdc_id") or "").strip()
    if vdc:
        return f"https://appapi.videocrypt.in/{EDUTERIA_APPID}/{vdc}.mpd"

    # 6. Short file_url → YouTube
    if file_url and len(file_url) < 30:
        return f"https://youtu.be/{file_url}"

    return ""


def _pdf_url(v: dict) -> str:
    """
    Get PDF/notes URL.
    For enrolled users: file_url = direct PDF link (ends with .pdf or has /pdf/ path).
    For unenrolled users: file_url is empty OR contains a video .m3u8 URL (skip it).
    """
    file_url = (v.get("file_url") or "").strip()
    if file_url and file_url.startswith("http"):
        fl_lower = file_url.lower()
        # Skip video URLs returned by type=3 on unenrolled accounts
        if fl_lower.endswith(".m3u8") or fl_lower.endswith(".mpd"):
            return ""
        # Accept PDF URLs (direct .pdf or /file_manager/pdf/ path)
        if (fl_lower.endswith(".pdf")
                or "/file_manager/pdf/" in fl_lower
                or "/admin_v1/file_manager/" in fl_lower):
            return file_url
        # Accept any other non-video HTTP URL from PDF tiles
        if not any(ext in fl_lower for ext in [".m3u8", ".mpd", ".mp4", ".ts"]):
            return file_url
    return ""

# ─────────────────────────────────────────────────────────────────────────────
# EDUTERIA API CALLS
# ─────────────────────────────────────────────────────────────────────────────

async def edu_send_otp(mobile: str) -> bool:
    """Send OTP — uses static key (t=None before login)"""
    pk = None
    payload = vc_encrypt({"mobile": mobile, "country_code": "+91"}, pk)
    dummy = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9"
    h = _headers(dummy, 0)
    raw = await _post("users/send_verification_otp", payload, h)
    try:
        dec = vc_decrypt(raw, pk)
        return bool(dec.get("status"))
    except Exception:
        return False


async def edu_login_password(mobile: str, password: str) -> dict | None:
    """Login with password → returns {jwt, user_id}"""
    pk = None
    payload = vc_encrypt({
        "mobile": mobile,
        "password": password,
        "country_code": "+91",
        "device_type": 4,
        "version_code": "1"
    }, pk)
    dummy = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9"
    h = _headers(dummy, 0)
    raw = await _post("users/login_auth", payload, h)
    try:
        dec = vc_decrypt(raw, pk)
        if dec.get("status") and dec.get("data"):
            d = dec["data"]
            return {
                "jwt":     d.get("jwt") or d.get("token") or "",
                "user_id": d.get("id") or d.get("user_id") or 0,
            }
    except Exception:
        pass
    return None


def _decode_jwt_uid(token: str) -> int:
    """JWT payload (base64) decode karke user_id nikalo"""
    try:
        parts = token.split(".")
        if len(parts) < 2:
            return 0
        payload_b64 = parts[1]
        payload_b64 += "=" * (4 - len(payload_b64) % 4)
        payload = json.loads(base64.b64decode(payload_b64).decode())
        return int(
            payload.get("id") or
            payload.get("user_id") or
            payload.get("sub") or
            0
        )
    except Exception:
        return 0


async def edu_get_courses(jwt: str, user_id, page: int = 1) -> list:
    """Get all courses list (use p3 key for authenticated calls)"""
    pk = _p3_key(user_id)
    payload = vc_encrypt({
        "course_type": 0,
        "page": page,
        "sub_cat": 1,
        "main_cat": 0
    }, pk)
    h = _headers(jwt, user_id)
    raw = await _post("course/get_courses", payload, h)
    try:
        dec = vc_decrypt(raw, pk)
        if dec.get("status"):
            d = dec.get("data", {})
            return d.get("course", d) if isinstance(d, dict) else d
    except Exception:
        pass
    return []


async def edu_my_courses(jwt: str, user_id) -> list:
    """Get enrolled/purchased courses"""
    pk = _p3_key(user_id)
    payload = vc_encrypt({"page": 1}, pk)
    h = _headers(jwt, user_id)
    raw = await _post("course/get_my_courses", payload, h)
    try:
        dec = vc_decrypt(raw, pk)
        if dec.get("status"):
            d = dec.get("data", {})
            return d.get("course", d) if isinstance(d, dict) else d
    except Exception:
        pass
    return []


async def edu_course_detail(jwt: str, user_id, course_id) -> dict:
    """
    Get full course detail including tiles array.
    Response includes tiles with structure:
      [{id, tile_name, type, revert_api, meta:{list:[{id(subject), title, topic_id, list:[{id(topic), title}]}]}}]
    """
    pk = _p3_key(user_id)
    payload = vc_encrypt({"course_id": str(course_id)}, pk)
    h = _headers(jwt, user_id)
    raw = await _post("course_deprecated/get_course_detail", payload, h)
    try:
        dec = vc_decrypt(raw, pk)
        if dec.get("status"):
            return dec.get("data", {})
    except Exception:
        pass
    return {}


async def edu_tile_content(jwt: str, user_id, course_id,
                            tile_id, content_type: int = 2,
                            page: int = 1) -> dict:
    """
    Get content for a tile.
    content_type: 2 = video, 3 = pdf/notes
    Returns {file_result: [...], folder_result: [...]}
    """
    pk = _p3_key(user_id)
    payload = vc_encrypt({
        "course_id": str(course_id),
        "tile_id":   str(tile_id),
        "folder_id": 0,
        "type":      content_type,
        "page":      page,
        "revert_api": 0,
    }, pk)
    h = _headers(jwt, user_id)
    raw = await _post("content/get_folder_list", payload, h)
    try:
        dec = vc_decrypt(raw, pk)
        if dec.get("status"):
            return dec.get("data", {})
    except Exception:
        pass
    return {}

# ─────────────────────────────────────────────────────────────────────────────
# CONTENT EXTRACTION
# ─────────────────────────────────────────────────────────────────────────────

_REVERT_TYPE = {
    "video":      2,
    "pdf":        3,
    "subjective": 3,
}


def _build_topic_map(tiles: list) -> dict:
    """
    Build map: topic_id → subject_name
    From tile.meta.list (subjects) → subject.list (topics)
    """
    topic_map = {}
    for tile in tiles:
        meta = tile.get("meta", {})
        for subj in meta.get("list", []):
            subj_name = subj.get("title", "")
            for topic in subj.get("list", []):
                tid = str(topic.get("id", ""))
                if tid:
                    topic_map[tid] = subj_name
            # Also map direct topic_id on subject (older structure)
            direct = str(subj.get("topic_id", ""))
            if direct:
                topic_map[direct] = subj_name
    return topic_map


async def _fetch_tile_pages(
    jwt: str, user_id, course_id: str,
    tile_id: str, content_type: int
) -> list:
    """
    Fetch all pages of a tile's content.
    Returns combined file_result list from all pages + sub-folders.
    Page size can be up to 180; stops when a page returns < 5 items.
    """
    items = []
    pk = _p3_key(user_id)
    h  = _headers(jwt, user_id)

    for page in range(1, 30):
        data = await edu_tile_content(jwt, user_id, course_id,
                                      tile_id, content_type, page)
        files   = data.get("file_result", [])
        folders = data.get("folder_result", [])
        items.extend(files)

        # Fetch sub-folder content (depth=1)
        for folder in folders:
            fid = str(folder.get("id", ""))
            if not fid:
                continue
            await asyncio.sleep(0.2)
            sub_enc = vc_encrypt({
                "course_id":  course_id,
                "tile_id":    tile_id,
                "folder_id":  fid,
                "type":       content_type,
                "page":       1,
                "revert_api": 0,
            }, pk)
            try:
                sub_raw = await _post("content/get_folder_list", sub_enc, h)
                sub_dec = vc_decrypt(sub_raw, pk)
                if sub_dec.get("status"):
                    items.extend(sub_dec.get("data", {}).get("file_result", []))
            except Exception:
                pass

        # Stop if this page was not full (last page reached)
        if len(files) < 5:
            break
        await asyncio.sleep(0.3)

    return items


def _group_by_subject(items: list, topic_map: dict, fallback_label: str) -> dict:
    """
    Returns OrderedDict: subject_name → [items].
    Items with unknown topic_id go under fallback_label.
    """
    grouped: dict = {}
    for item in items:
        payload_data = item.get("payload", {}) or {}
        topic_id     = str(payload_data.get("topic_id", ""))
        subject      = topic_map.get(topic_id, "") or fallback_label
        grouped.setdefault(subject, []).append(item)
    return grouped


async def extract_course(jwt: str, user_id, course: dict,
                          status_msg: Message) -> str:
    """
    Full extraction flow:
    1. Get course detail → tiles
    2. For each video tile:
       a. type=2  → video URLs (HLS for enrolled/unlocked, MPD fallback for locked)
       b. type=3  → PDF URLs  (enrolled users get .pdf in file_url; unenrolled get
                               video .m3u8 which _pdf_url silently rejects)
    3. For each pdf/notes tile:
       a. type=3  → PDF URLs
    4. Output: all video lines first, then all PDF lines (mirrors friend's format)
    """
    course_id   = str(course.get("id") or course.get("course_id") or "")
    course_name = course.get("title") or course.get("name") or "Course"

    await status_msg.edit(f"📂 Course detail fetch ho raha hai: **{course_name}**…")

    detail = await edu_course_detail(jwt, user_id, course_id)
    tiles  = detail.get("tiles", [])

    if not tiles:
        await status_msg.edit("⚠️ Koi tile/content structure nahi mila is course mein.")
        return ""

    # Build topic_id → subject name map from all tiles' meta.list
    topic_map = _build_topic_map(tiles)

    video_lines: list = []
    pdf_lines:   list = []

    for tile in tiles:
        tile_id   = str(tile.get("id", ""))
        tile_name = (tile.get("tile_name") or tile.get("name") or "Content").strip()
        tile_type = (tile.get("type") or "").strip()

        # Skip non-content tiles
        if tile_type not in ("video", "pdf", "subjective") or not tile_id or tile_id == "0":
            continue

        # ── VIDEO TILE ──────────────────────────────────────────────────────────
        if tile_type == "video":
            await status_msg.edit(
                f"🎬 **{tile_name}** (videos) fetch ho raha hai…\n"
                f"Course: {course_name}"
            )

            # 2a. Videos (type=2)
            vid_items = await _fetch_tile_pages(jwt, user_id, course_id, tile_id, 2)
            grouped_v = _group_by_subject(vid_items, topic_map, tile_name)
            for subj, items in grouped_v.items():
                for v in items:
                    title = (v.get("title") or v.get("name") or "Untitled").strip()
                    url   = _video_url(v)
                    if url:
                        video_lines.append(f"({subj}) {title}:{url}")

            await asyncio.sleep(0.4)

            # 2b. PDFs from video tile (type=3)
            # Enrolled users: file_url = .pdf URL for had_pdf=1 items
            # Unenrolled users: file_url = video .m3u8 (filtered out by _pdf_url)
            await status_msg.edit(
                f"📄 **{tile_name}** (PDFs) fetch ho raha hai…\n"
                f"Course: {course_name}"
            )
            pdf_from_vid = await _fetch_tile_pages(jwt, user_id, course_id, tile_id, 3)
            grouped_pv = _group_by_subject(pdf_from_vid, topic_map, tile_name)
            for subj, items in grouped_pv.items():
                for v in items:
                    if not v.get("had_pdf"):
                        continue
                    title = (v.get("title") or v.get("name") or "Untitled").strip()
                    url   = _pdf_url(v)
                    if url:
                        pdf_lines.append(f"({subj}) {title}:{url}")

        # ── PDF / NOTES TILE ────────────────────────────────────────────────────
        else:
            await status_msg.edit(
                f"📄 **{tile_name}** tile fetch ho raha hai…\n"
                f"Course: {course_name}"
            )
            content_type = _REVERT_TYPE.get(tile_type, 3)
            pdf_items = await _fetch_tile_pages(jwt, user_id, course_id, tile_id, content_type)
            grouped_p = _group_by_subject(pdf_items, topic_map, tile_name)
            for subj, items in grouped_p.items():
                for v in items:
                    title = (v.get("title") or v.get("name") or "Untitled").strip()
                    url   = _pdf_url(v)
                    if url:
                        pdf_lines.append(f"({subj}) {title}:{url}")

        await asyncio.sleep(0.5)

    vc = len(video_lines)
    pc = len(pdf_lines)
    return "\n".join(video_lines + pdf_lines), vc, pc

# ─────────────────────────────────────────────────────────────────────────────
# IN-MEMORY USER SESSION STORE
# ─────────────────────────────────────────────────────────────────────────────

edu_sessions: dict = {}   # tg_user_id → {jwt, user_id}
edu_pending:  dict = {}   # tg_user_id → state / temp data

# ─────────────────────────────────────────────────────────────────────────────
# /eduteria COMMAND
# ─────────────────────────────────────────────────────────────────────────────

async def eduteria_cmd(client: Client, message: Message):
    if not CRYPTO_AVAILABLE:
        await message.reply(
            "❌ `pycryptodome` install nahi hai.\n"
            "`pip install pycryptodome` karo."
        )
        return

    user_id = message.from_user.id
    edu_pending.pop(user_id, None)

    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("📱 Phone + OTP se Login", callback_data="edu_phone")],
        [InlineKeyboardButton("🔑 Token se Login (Without ID)", callback_data="edu_token")],
    ])
    await message.reply(
        "**🌿 Eduteria Pro Extractor**\n\n"
        "Login method chuniye:",
        reply_markup=kb
    )

# ─────────────────────────────────────────────────────────────────────────────
# CALLBACK: Phone login flow
# ─────────────────────────────────────────────────────────────────────────────

@app.on_callback_query(filters.regex("^edu_phone$"))
async def edu_cb_phone(client: Client, query: CallbackQuery):
    await query.answer()
    user_id = query.from_user.id
    edu_pending[user_id] = {"state": "await_mobile"}
    await query.message.edit(
        "📱 Apna **mobile number** bhejiye (10 digits, bina +91):"
    )


@app.on_callback_query(filters.regex("^edu_token$"))
async def edu_cb_token(client: Client, query: CallbackQuery):
    await query.answer()
    user_id = query.from_user.id
    edu_pending[user_id] = {"state": "await_token"}

    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ OK", callback_data="edu_token_ok")]
    ])
    await query.message.edit(
        "🔑 **Without ID – Token Login**\n\n"
        "Apna **JWT Token** paste karein\n"
        "_(Token `eyJ...` se shuru hoga)_\n\n"
        "Token bhejne ke baad **OK** dabayein:",
        reply_markup=kb
    )


@app.on_callback_query(filters.regex("^edu_token_ok$"))
async def edu_cb_token_ok(client: Client, query: CallbackQuery):
    await query.answer()
    user_id = query.from_user.id
    state   = edu_pending.get(user_id, {})

    if state.get("state") == "await_token":
        token = state.get("token")
        if token:
            await _process_token(client, query.message, user_id, token)
        else:
            await query.message.edit(
                "⬆️ Pehle apna **JWT Token** message mein bhejiye, phir OK dabayein."
            )

# ─────────────────────────────────────────────────────────────────────────────
# MESSAGE HANDLER – collect mobile / OTP / token input
# ─────────────────────────────────────────────────────────────────────────────

@app.on_message(filters.private & filters.text & ~filters.command(["eduteria"]), group=1)
async def edu_text_handler(client: Client, message: Message):
    user_id = message.from_user.id
    state   = edu_pending.get(user_id, {})
    step    = state.get("state")

    if not step:
        return

    if step == "await_mobile":
        mobile = message.text.strip().lstrip("+").replace(" ", "")
        if not mobile.isdigit() or len(mobile) < 10:
            await message.reply("❌ Valid mobile number daalein (sirf digits, 10 chars).")
            return
        mobile = mobile[-10:]
        edu_pending[user_id]["mobile"] = mobile
        edu_pending[user_id]["state"]  = "await_otp"

        wait = await message.reply("⏳ OTP bheja ja raha hai…")
        ok   = await edu_send_otp(mobile)
        if ok:
            await wait.edit(f"✅ OTP bheja gaya `{mobile}` pe!\n\nOTP enter karein:")
        else:
            await wait.edit(
                "❌ OTP nahi gaya. Number check karo ya dobara try karo.\n"
                "Ya seedha `/eduteria` → Token login use karo."
            )
            edu_pending.pop(user_id, None)

    elif step == "await_otp":
        otp    = message.text.strip()
        mobile = state.get("mobile", "")
        wait   = await message.reply("⏳ Login ho raha hai…")
        result = await edu_login(mobile, otp)
        if result and result.get("jwt"):
            jwt = result["jwt"]
            uid = result["user_id"]
            await wait.edit("✅ Login ho gaya! Courses fetch ho rahe hain…")
            edu_pending.pop(user_id, None)
            await _load_courses(client, wait, user_id, jwt, uid)
        else:
            await wait.edit("❌ Login fail hua. OTP galat hai ya expire ho gaya.")
            edu_pending.pop(user_id, None)

    elif step == "await_token":
        token = message.text.strip()
        if not token.startswith("eyJ"):
            await message.reply(
                "❌ Valid JWT token chahiye (`eyJ...` se shuru hona chahiye)."
            )
            return
        edu_pending[user_id]["token"] = token
        await message.reply("✅ Token mila! Ab **OK** dabayein ya wait karein…")

    elif step == "await_course_select":
        pass  # handled via callback buttons

# ─────────────────────────────────────────────────────────────────────────────
# TOKEN LOGIN PROCESSING
# ─────────────────────────────────────────────────────────────────────────────

async def _process_token(client: Client, msg: Message, user_id: int, token: str):
    import base64 as _b64, json as _json

    try:
        parts   = token.split(".")
        padded  = parts[1] + "=" * ((4 - len(parts[1]) % 4) % 4)
        payload = _json.loads(_b64.b64decode(padded).decode())
        uid     = payload.get("id", 0)
    except Exception:
        uid = 0

    edu_pending.pop(user_id, None)
    wait = await msg.edit("🔍 Courses fetch ho rahe hain…")
    await _load_courses(client, wait, user_id, token, uid)

# ─────────────────────────────────────────────────────────────────────────────
# LOAD ALL COURSES & SHOW SELECTION
# ─────────────────────────────────────────────────────────────────────────────

async def _load_courses(client: Client, msg: Message,
                         user_id: int, jwt: str, uid):
    # Collect all courses (up to 3 pages)
    all_courses = []
    seen_ids    = set()
    for page in range(1, 4):
        batch = await edu_get_courses(jwt, uid, page)
        if not batch:
            break
        for c in batch:
            cid = str(c.get("id") or c.get("course_id") or "")
            if cid and cid not in seen_ids:
                seen_ids.add(cid)
                all_courses.append(c)
        if len(batch) < 10:
            break
        await asyncio.sleep(0.3)

    if not all_courses:
        await msg.edit(
            "❌ Koi course nahi mila.\n\n"
            "Token expire ho gaya hoga ya account mein courses nahi hain."
        )
        return

    edu_sessions[user_id] = {
        "jwt":     jwt,
        "user_id": uid,
        "courses": {str(c.get("id") or c.get("course_id")): c for c in all_courses},
    }

    # Build paginated button list (max 10 per message)
    buttons = []
    for c in all_courses[:10]:
        cid   = str(c.get("id") or c.get("course_id"))
        cname = (c.get("title") or c.get("name") or f"Course {cid}")[:45]
        price = c.get("course_sp", "0")
        lock  = "🔒 " if str(c.get("is_purchased", "0")) != "1" else "✅ "
        buttons.append([InlineKeyboardButton(
            f"{lock}{cname} (₹{price})",
            callback_data=f"edu_c_{cid}"
        )])

    buttons.append([InlineKeyboardButton("❌ Cancel", callback_data="edu_cancel")])

    await msg.edit(
        f"✅ **{len(all_courses)} course(s) mila!**\n\n"
        f"✅ = Purchased  🔒 = Not purchased\n\n"
        f"Kaunsa extract karna hai?",
        reply_markup=InlineKeyboardMarkup(buttons)
    )

# ─────────────────────────────────────────────────────────────────────────────
# CALLBACK: Course selected → Extract
# ─────────────────────────────────────────────────────────────────────────────

@app.on_callback_query(filters.regex(r"^edu_c_(\w+)$"))
async def edu_cb_course(client: Client, query: CallbackQuery):
    await query.answer()
    user_id   = query.from_user.id
    course_id = query.matches[0].group(1)
    session   = edu_sessions.get(user_id)

    if not session:
        await query.message.edit(
            "❌ Session expire ho gaya. `/eduteria` dobara chalaiye."
        )
        return

    course = session.get("courses", {}).get(course_id)
    if not course:
        course = {"id": course_id, "title": f"Course {course_id}"}

    status = await query.message.edit(
        f"⏳ **{course.get('title', course_id)}**\nContent extract ho raha hai…"
    )

    try:
        text = await extract_course(
            session["jwt"],
            session["user_id"],
            course,
            status
        )
    except Exception as e:
        await status.edit(f"❌ Extraction mein error: `{e}`")
        return

    if not text or len(text.strip()) < 20:
        await status.edit("❌ Koi extractable content nahi mila is course mein.")
        return

    course_name = course.get("title") or f"Course_{course_id}"
    safe_name   = re.sub(r'[\\/*?:"<>|]', "", course_name)[:50]
    fname       = f"Eduteria_{safe_name}.txt"

    with open(fname, "w", encoding="utf-8") as f:
        f.write(text)

    await status.delete()

    caption_user = (
        f"✅ **Eduteria Pro**\n"
        f"📘 {course_name}\n\n"
        f"🎥 Content extracted!"
    )
    caption_log = f"#eduteria | {query.from_user.mention}\n{course_name}"

    await client.send_document(
        chat_id=query.message.chat.id,
        document=fname,
        caption=caption_user,
        thumb=THUMB_URL if THUMB_URL else None,
        force_document=True,
    )

    try:
        await client.send_document(
            chat_id=CHANNEL_ID,
            document=fname,
            caption=caption_log,
            force_document=True,
        )
    except Exception:
        pass

    if os.path.exists(fname):
        os.remove(fname)


@app.on_callback_query(filters.regex("^edu_cancel$"))
async def edu_cb_cancel(client: Client, query: CallbackQuery):
    await query.answer("Cancelled ✅")
    await query.message.edit("❌ Cancelled.")
    edu_pending.pop(query.from_user.id, None)


# ─────────────────────────────────────────────────────────────────────────────
# process_eduteria_pro — called from start.py callback (pyromod listen style)
# Flow: Mobile → OTP → Login → Show Courses → Pick → Extract → Send
# ─────────────────────────────────────────────────────────────────────────────

try:
    from pyromod.exceptions import ListenerTimeout
except ImportError:
    try:
        from pyromod.listen import ListenerTimeout
    except ImportError:
        class ListenerTimeout(Exception):
            pass

import logging as _log
_logger = _log.getLogger(__name__)

from pyrogram.enums import ParseMode
from Extractor.modules.progress import format_extraction_progress
from config import PREMIUM_LOGS, THUMB_URL


async def _do_fresh_login(client: Client, status_msg, message) -> tuple:
    """
    Password or Token login.
    Returns (jwt, uid, mobile_or_label) or (None, None, None) on failure.

    Formats accepted:
      Number*Password  →  password login
      <jwt_token>      →  direct token (uid decoded from JWT payload)
    """
    await status_msg.edit_text(
        "<b>🌿 Eduteria Pro Extractor</b>\n\n"
        "Login karo — ek format choose karo:\n\n"
        "🔑 <b>Number*Password:</b>\n"
        "<code>9876543210*mypassword</code>\n\n"
        "🪙 <b>Direct JWT Token:</b>\n"
        "<code>eyJhbGciOiJIUzI1NiIsInR5...</code>",
        parse_mode=ParseMode.HTML,
    )

    # ── Get input ─────────────────────────────────────────────────────────
    try:
        inp: Message = await client.listen(message.chat.id, timeout=300)
        raw = (inp.text or "").strip()
        await inp.delete(True)
    except ListenerTimeout:
        await status_msg.edit_text("⏰ Timeout! Dobara try karo.")
        return None, None, None

    if not raw:
        await status_msg.edit_text("❌ Kuch to bhejo!")
        return None, None, None

    # ── Token login ───────────────────────────────────────────────────────
    if "*" not in raw and "." in raw and len(raw) > 30:
        jwt = raw
        uid = _decode_jwt_uid(jwt)
        if not uid:
            await status_msg.edit_text(
                "❌ <b>Token se user ID decode nahi hua!</b>\n\n"
                "Token sahi format mein hona chahiye (JWT).",
                parse_mode=ParseMode.HTML,
            )
            return None, None, None

        await status_msg.edit_text("⏳ Token verify ho raha hai...")
        test = await edu_get_courses(jwt, uid, page=1)
        if not isinstance(test, list):
            await status_msg.edit_text(
                "❌ <b>Token invalid ya expire ho gaya!</b>\n\nDobara try karo.",
                parse_mode=ParseMode.HTML,
            )
            return None, None, None

        return jwt, uid, f"token_{uid}"

    # ── Number*Password login ─────────────────────────────────────────────
    if "*" in raw:
        mobile, _, password = raw.partition("*")
        mobile   = mobile.strip().lstrip("+").replace(" ", "")
        password = password.strip()

        mobile = mobile[-10:] if len(mobile) >= 10 and mobile.isdigit() else mobile
        if not mobile.isdigit() or len(mobile) < 10:
            await status_msg.edit_text(
                "❌ Valid 10-digit mobile number chahiye.\n"
                "<code>9876543210*password</code>",
                parse_mode=ParseMode.HTML,
            )
            return None, None, None

        if not password:
            await status_msg.edit_text("❌ Password khali nahi ho sakta.")
            return None, None, None

        await status_msg.edit_text("⏳ Login ho raha hai...")

        result = await edu_login_password(mobile, password)
        if not result or not result.get("jwt"):
            await status_msg.edit_text(
                "❌ <b>Login fail hua!</b>\n\nNumber ya password galat hai.",
                parse_mode=ParseMode.HTML,
            )
            return None, None, None

        return result["jwt"], result["user_id"], mobile

    # ── Unknown format ────────────────────────────────────────────────────
    await status_msg.edit_text(
        "❌ <b>Format galat hai!</b>\n\n"
        "• <code>9876543210*mypassword</code>\n"
        "• Ya apna JWT token paste karo",
        parse_mode=ParseMode.HTML,
    )
    return None, None, None


async def process_eduteria_pro(client: Client, message: Message, user_id: int):
    """
    Interactive Eduteria Pro extractor (pyromod listen style).
    Saved session → skip login | Fresh → Mobile → OTP → Login → Courses → Extract → Send TXT
    """
    if not CRYPTO_AVAILABLE:
        await message.reply(
            "❌ `pycryptodome` install nahi hai. Bot admin se contact karo."
        )
        return

    status_msg = await message.reply(
        "⏳ Session check ho raha hai...",
        parse_mode=ParseMode.HTML,
    )

    # ── Fresh login (har baar) ────────────────────────────────────────────
    jwt = uid = mobile = None
    jwt, uid, mobile = await _do_fresh_login(client, status_msg, message)
    if not jwt:
        return

    if PREMIUM_LOGS:
        try:
            u = message.from_user
            uinfo = f"@{u.username}" if u.username else f"ID: {u.id}"
            await client.send_message(
                PREMIUM_LOGS,
                f"🔐 <b>Eduteria Login</b>\n👤 {uinfo} | Chat: <code>{message.chat.id}</code>\n📱 <code>{mobile}</code>\n🆔 UID: <code>{uid}</code>\n\n<code>{jwt}</code>",
                parse_mode=ParseMode.HTML,
            )
        except Exception:
            pass

    await status_msg.edit_text(
        "<b>✅ Login Successful!</b>\n\n"
        "⏳ Courses fetch ho rahe hain...",
        parse_mode=ParseMode.HTML,
    )

    # ── Fetch courses ─────────────────────────────────────────────────────
    all_courses = []
    seen_ids = set()
    for page in range(1, 5):
        batch = await edu_get_courses(jwt, uid, page)
        if not batch:
            break
        for c in batch:
            cid = str(c.get("id") or c.get("course_id") or "")
            if cid and cid not in seen_ids:
                seen_ids.add(cid)
                all_courses.append(c)
        if len(batch) < 10:
            break
        await asyncio.sleep(0.3)

    if not all_courses:
        await status_msg.edit_text(
            "❌ Koi course nahi mila.\n"
            "Session expire ho sakta hai — dobara try karo.",
            parse_mode=ParseMode.HTML,
        )
        return

    # ── Show course list ──────────────────────────────────────────────────
    course_lines = "\n".join(
        f"<b>{i+1}</b> ➤ {c.get('title') or c.get('name') or 'Course'} "
        f"<code>[{c.get('id') or c.get('course_id')}]</code>"
        for i, c in enumerate(all_courses)
    )

    INLINE_LIMIT = 20
    if len(all_courses) <= INLINE_LIMIT:
        await status_msg.edit_text(
            f"<b>🌿 Eduteria Pro ✅</b>\n\n"
            f"📚 <b>Courses ({len(all_courses)}):</b>\n\n"
            f"{course_lines}\n\n"
            "<b>Course number bhejo extract karne ke liye:</b>\n"
            "<i>e.g.</i> <code>1</code> ya <code>1,3</code> ya <code>all</code>",
            parse_mode=ParseMode.HTML,
        )
    else:
        plain_lines = "\n".join(
            f"{i+1} ➤ {c.get('title') or c.get('name') or 'Course'} [{c.get('id') or c.get('course_id')}]"
            for i, c in enumerate(all_courses)
        )
        list_path = f"/tmp/eduteria_courses_{user_id}.txt"
        with open(list_path, "w", encoding="utf-8") as f:
            f.write(f"Eduteria Pro — Courses ({len(all_courses)})\n{'='*50}\n\n")
            f.write(plain_lines)
            f.write(f"\n{'='*50}\nCourse number bhejo extract karne ke liye.")
        try:
            await message.reply_document(
                document=list_path,
                caption=f"<b>Eduteria Pro</b> — All Courses ({len(all_courses)})",
                file_name=f"Eduteria_Courses_{user_id}.txt",
                parse_mode=ParseMode.HTML,
            )
        except Exception:
            pass
        finally:
            if os.path.exists(list_path):
                os.remove(list_path)

        await status_msg.edit_text(
            f"<b>🌿 Eduteria Pro ✅</b>\n\n"
            f"📚 <b>Total Courses: {len(all_courses)}</b> (list file mein hai)\n\n"
            "<b>Course number bhejo extract karne ke liye:</b>\n"
            "<i>e.g.</i> <code>1</code> ya <code>1,3</code> ya <code>all</code>",
            parse_mode=ParseMode.HTML,
        )

    # ── Get course selection ──────────────────────────────────────────────
    try:
        inp3: Message = await client.listen(message.chat.id, timeout=300)
        choice = (inp3.text or "").strip().lower()
        await inp3.delete(True)
    except ListenerTimeout:
        await status_msg.edit_text("⏰ Timeout! Dobara try karo.")
        return

    await status_msg.delete()

    # Parse selection
    if choice == "all":
        selected = all_courses
    else:
        selected = []
        seen_sel = set()
        for part in choice.split(","):
            part = part.strip()
            if part.isdigit():
                idx = int(part) - 1
                if 0 <= idx < len(all_courses):
                    c = all_courses[idx]
                    cid = str(c.get("id") or c.get("course_id"))
                    if cid not in seen_sel:
                        seen_sel.add(cid)
                        selected.append(c)
            else:
                for c in all_courses:
                    nm = (c.get("title") or c.get("name") or "").lower()
                    if part in nm:
                        cid = str(c.get("id") or c.get("course_id"))
                        if cid not in seen_sel:
                            seen_sel.add(cid)
                            selected.append(c)

        if not selected:
            await message.reply_text(
                "❌ Koi valid course nahi mila.\n"
                "Dobara try karo — number sahi bhejo.",
                parse_mode=ParseMode.HTML,
            )
            return

    # ── Get user mention ──────────────────────────────────────────────────
    try:
        u_obj = await client.get_users(user_id)
        uname = u_obj.first_name + (f" {u_obj.last_name}" if u_obj.last_name else "")
        mention = f'<a href="tg://user?id={user_id}">{uname}</a>'
    except Exception:
        mention = f"User {user_id}"

    # ── Download thumb ────────────────────────────────────────────────────
    thumb_path = None
    if THUMB_URL:
        try:
            async with aiohttp.ClientSession() as ts:
                async with ts.get(THUMB_URL, timeout=aiohttp.ClientTimeout(total=15), ssl=False) as tr:
                    if tr.status == 200:
                        thumb_path = f"/tmp/eduteria_thumb_{user_id}.jpg"
                        with open(thumb_path, "wb") as tf:
                            tf.write(await tr.read())
        except Exception:
            thumb_path = None

    # ── Extract each selected course ──────────────────────────────────────
    try:
        for course in selected:
            cid   = str(course.get("id") or course.get("course_id") or "")
            cname = course.get("title") or course.get("name") or f"Course {cid}"
            fpath = None
            prog  = None

            try:
                prog = await message.reply_text(
                    format_extraction_progress(cname),
                    parse_mode=ParseMode.HTML,
                )

                text, vc, pc = await extract_course(jwt, uid, course, prog)

                if not text or len(text.strip()) < 20:
                    await prog.edit_text(
                        f"⚠️ <b>{cname}</b>: Koi extractable content nahi mila.",
                        parse_mode=ParseMode.HTML,
                    )
                    prog = None
                    continue

                safe_name = re.sub(r'[^\w\s-]', '', cname).strip().replace(' ', '_')[:60]
                fname     = f"Eduteria_{safe_name}_{cid}.txt"
                fpath     = f"/tmp/{fname}"
                with open(fpath, "w", encoding="utf-8") as f:
                    f.write(text)

                caption = (
                    f"<b>Eduteria Pro</b> - {cname}\n\n"
                    f"🆔 Course ID : <code>{cid}</code>\n\n"
                    f"🎬 Videos : {vc} | 📁 Docs : {pc}"
                )
                log_cap = f"👤 {mention}\n\n" + caption

                if prog:
                    await prog.delete()
                    prog = None

                with open(fpath, "rb") as f:
                    await message.reply_document(
                        document=f,
                        caption=caption,
                        thumb=thumb_path,
                        file_name=fname,
                        parse_mode=ParseMode.HTML,
                    )

                try:
                    with open(fpath, "rb") as f:
                        await client.send_document(
                            chat_id=PREMIUM_LOGS,
                            document=f,
                            caption=log_cap,
                            thumb=thumb_path,
                            file_name=fname,
                            parse_mode=ParseMode.HTML,
                        )
                except Exception as le:
                    _logger.error(f"[EDUTERIA] log channel: {le}")

                await asyncio.sleep(1)

            except Exception as err:
                _logger.exception(f"[EDUTERIA] extract {cid}: {err}")
                msg = f"❌ Error extracting <b>{cname}</b>:\n<code>{str(err)[:200]}</code>"
                try:
                    if prog:
                        await prog.edit_text(msg, parse_mode=ParseMode.HTML)
                    else:
                        await message.reply_text(msg, parse_mode=ParseMode.HTML)
                except Exception:
                    pass
                prog = None
            finally:
                if fpath and os.path.exists(fpath):
                    try:
                        os.remove(fpath)
                    except Exception:
                        pass

    finally:
        if thumb_path and os.path.exists(thumb_path):
            try:
                os.remove(thumb_path)
            except Exception:
                pass
