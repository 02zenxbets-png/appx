"""
Param Sir Pro (paramsirclasses.com) — Full Extractor
=====================================================
Backend : Videocrypt appapi.videocrypt.in/data_model  (App ID 626, Org 10003125)
Auth    : Mobile + Password  (AES-128-CBC encrypted request/response)
Flow    : Login → ALL 39 courses list → User picks → Extract lecture+pdf sequence
TXT fmt : (Section) Title:URL  — same as Chandra Academy
Caption : IFAS style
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
APP_ID      = "626"
ORG_ID      = "10003125"

KEY_BASE = "%!F*&^$)_*%3f&B+"
IV_BASE  = "#*$DJvyw2w%!_-$@"

TIMEOUT = aiohttp.ClientTimeout(total=30)

# All tile types that may contain video/pdf content
CONTENT_TILE_TYPES = {
    "video", "live_video", "pdf", "link", "concept",
    "image", "content", "quiz", "notes", "document",
}

# ─── AES Crypto ───────────────────────────────────────────────────────────────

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
    key    = _h_derive(KEY_BASE, g).encode()
    iv     = _h_derive(IV_BASE,  g).encode()
    cipher = AES.new(key, AES.MODE_CBC, iv)
    enc_b64 = base64.b64encode(cipher.encrypt(pad(data.encode(), AES.block_size))).decode()
    iv_b64  = base64.b64encode(b"1234567890123456").decode()
    return f"{enc_b64}:{iv_b64}"


def _vc_decrypt(enc_str: str, g: str) -> dict:
    key       = _h_derive(KEY_BASE, g).encode()
    iv        = _h_derive(IV_BASE,  g).encode()
    cipher_b64 = enc_str.split(":")[0]
    raw = base64.b64decode(cipher_b64 + "==")
    dec = AES.new(key, AES.MODE_CBC, iv)
    plain = unpad(dec.decrypt(raw), AES.block_size)
    return json.loads(plain.decode())


def _jwt_uid(jwt: str) -> str:
    payload_b64  = jwt.split(".")[1]
    payload_b64 += "=" * ((4 - len(payload_b64) % 4) % 4)
    payload = json.loads(base64.urlsafe_b64decode(payload_b64).decode())
    return str(payload.get("id", ""))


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
        {"mobile": mobile, "password": password, "is_social": 0, "device_id": "param-bot-001"},
        "jwt", "0",
    )
    if not result.get("status"):
        raise ValueError(result.get("message", "Login failed"))
    jwt    = result["data"]["jwt"]
    uid    = _jwt_uid(jwt)
    return jwt, uid


# ─── All Courses ──────────────────────────────────────────────────────────────

async def _get_all_courses(session: aiohttp.ClientSession, jwt: str, uid: str) -> list:
    """
    Fetch ALL available courses on the platform.
    Payload from JS bundle: course_type=0, sub_cat=1, main_cat=0, page=1
    Returns up to ~39 courses (single page on this platform).
    """
    courses = []
    seen    = set()

    for page in range(1, 10):
        try:
            result = await _api(
                session,
                "course/get_courses",
                {"course_type": 0, "sub_cat": 1, "main_cat": 0, "page": page},
                jwt, uid,
            )
        except Exception as e:
            log.warning(f"[PARAM] get_all_courses page={page}: {e}")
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
                    "id":    cid,
                    "name":  (c.get("title") or c.get("name") or f"Course {cid}").strip(),
                })
                added += 1

        if added == 0 or len(data) < 10:
            break
        await asyncio.sleep(0.3)

    return courses


# ─── Course Content Extraction ────────────────────────────────────────────────

def _best_url(item: dict) -> str:
    is_drm     = item.get("is_drm") in ("1", 1) or item.get("is_drm_protected") in ("1", 1)
    file_url   = (item.get("file_url") or "").strip()
    vdc_id     = (item.get("vdc_id") or "").strip()
    pdf_url    = (item.get("pdf_url") or item.get("document_url") or "").strip()
    video_type = str(item.get("video_type") or "")
    thumb      = (item.get("thumbnail_url") or "").strip()

    # PDF — check pdf_url AND file_url (also .pdf in cloudfront links)
    if pdf_url.lower().endswith(".pdf") or "file_manager/pdf" in pdf_url:
        return pdf_url
    if file_url.lower().endswith(".pdf") or "file_manager/pdf" in file_url:
        return file_url

    # YouTube — video_type=1 with ytimg thumbnail
    if video_type == "1" and "ytimg.com" in thumb:
        m = re.search(r"ytimg\.com/vi/([^/]+)/", thumb)
        if m:
            return f"https://youtu.be/{m.group(1)}"
    if "youtu" in file_url:
        return file_url

    # Non-DRM: try m3u8 from file_url / bitrate_urls BEFORE building mpd
    if not is_drm:
        if ".m3u8" in file_url:
            return file_url
        bitrates = item.get("bitrate_urls") or []
        for b in bitrates:
            if ".m3u8" in b.get("url", ""):
                return b["url"]
        # Highest-quality download URL if available and no m3u8
        if bitrates:
            for quality in ("720p30", "480p30", "360p30", "240p30"):
                for b in bitrates:
                    if b.get("title") == quality and b.get("url"):
                        return b["url"]
            last_url = bitrates[-1].get("url", "")
            if last_url:
                return last_url

    # DRM (or non-DRM fallback): vdc_id → MPD
    if vdc_id:
        return f"https://appapi.videocrypt.in/{ORG_ID}/{vdc_id}.mpd"

    if ".mpd" in file_url:
        return file_url
    if ".m3u8" in file_url:
        return file_url

    bitrates = item.get("bitrate_urls") or []
    if bitrates:
        last_url = bitrates[-1].get("url", "")
        if last_url:
            return last_url

    return file_url


def _item_type(item: dict) -> str:
    url = _best_url(item)
    if (
        url.lower().endswith(".pdf")
        or "file_manager/pdf" in url
        or "file_manager/pdf" in (item.get("pdf_url") or "")
        or ".pdf" in (item.get("pdf_url") or "").lower()
    ):
        return "PDF"
    if "youtu" in url:
        return "Link"
    return "Video"


async def _fetch_folder(
    session: aiohttp.ClientSession,
    course_id: str,
    tile_id: str,
    folder_id: str,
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
                "type":       "0",
                "revert_api": revert_api,
            },
            jwt, uid,
        )
        if not result.get("status"):
            return {"file_result": [], "folder_result": []}
        return result.get("data") or {"file_result": [], "folder_result": []}
    except Exception as e:
        log.debug(f"[PARAM] folder_list tile={tile_id} folder={folder_id}: {e}")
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
    """
    Recursively collect (folder_path, title, url, item_id, item_type, topic_id) from folder tree.
    topic_id is extracted from the item's payload field for section-name lookup.
    """
    if depth > 6:
        return []

    data  = await _fetch_folder(session, course_id, tile_id, folder_id, revert_api, jwt, uid)
    items = []

    for f in data.get("file_result") or []:
        title   = (f.get("title") or "Untitled").strip()
        url     = _best_url(f)
        ftype   = _item_type(f)
        item_id = str(f.get("id") or "")

        # Extract topic_id from item payload for section-name mapping
        payload = f.get("payload") or {}
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except Exception:
                payload = {}
        item_topic_id = str(payload.get("topic_id", "") if isinstance(payload, dict) else "")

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


async def _extract_course(
    session: aiohttp.ClientSession,
    course_id: str,
    jwt: str,
    uid: str,
    progress_msg: Message,
) -> tuple:
    """
    Extract all content from a course.
    Returns (lines, course_title, video_count, pdf_count).

    KEY BEHAVIOURS:
    - tile_id=0 is invalid for API calls → skip it but collect its revert_api
    - revert_api can have trailing whitespace → always strip
    - For every valid tile_id, try ALL revert_apis collected from ALL tiles
      (the content tile's revert_api "1#0#0#1" gives full content when
       paired with the video tile's tile_id)
    - Section names come from meta.list topic hierarchy (not folder_path or course_title)
    - Thumbnail from desc_header_image appended as last line
    - Deduplicate by item_id (API id field), fallback to URL
    """
    # Step 1: Course detail
    try:
        result = await _api(
            session,
            "course_deprecated/get_course_detail",
            {"course_id": course_id, "parent_id": course_id},
            jwt, uid,
        )
    except Exception as e:
        return None, f"Course detail error: {e}", 0, 0

    if not result.get("status"):
        return None, result.get("message", "Course detail failed"), 0, 0

    course_detail = result["data"].get("course_detail", {})
    course_title  = (course_detail.get("title") or f"Course {course_id}").strip()
    tiles         = result["data"].get("tiles") or []

    # Thumbnail URL — prefer desc_header_image, fall back to cover_image
    thumb_url = (
        course_detail.get("desc_header_image")
        or course_detail.get("cover_image")
        or ""
    ).strip()

    await progress_msg.edit(
        format_extraction_progress(
            course_title, f"{len(tiles)} tiles", "Content fetch ho raha hai"
        ),
        parse_mode=ParseMode.HTML,
    )

    # Step 2: Build topic_id → section_name mapping from meta.list hierarchy
    #   Structure: tile.meta.list = [ {id, title, list: [ {id, title}, ... ]}, ... ]
    #   Outer list  = subjects
    #   Inner list  = topics (each topic → section name in output)
    topic_to_section: dict = {}   # topic_id_str → section_name
    default_section: str  = ""

    for tile in tiles:
        meta = tile.get("meta") or {}
        if not isinstance(meta, dict):
            continue
        for subj in (meta.get("list") or []):
            if not isinstance(subj, dict):
                continue
            subj_name = (subj.get("title") or "").strip()

            # Also register the subject-level topic_id (if present)
            subj_topic_id = str(subj.get("topic_id") or subj.get("id") or "")

            for topic in (subj.get("list") or []):
                if not isinstance(topic, dict):
                    continue
                tid   = str(topic.get("id", ""))
                tname = (topic.get("title") or "").strip()
                if tid and tname:
                    topic_to_section[tid] = tname
                    if not default_section:
                        default_section = tname

            # Subject-level fallback: if subj has topic_id not already mapped
            if subj_topic_id and subj_topic_id not in topic_to_section and subj_name:
                topic_to_section[subj_topic_id] = subj_name
                if not default_section:
                    default_section = subj_name

    # If no section was found from meta, fall back to course title
    if not default_section:
        default_section = course_title

    # Step 3: Gather all unique revert_apis + valid (non-zero) tile entries
    seen_revert  = set()
    all_revert_apis: list = []
    valid_tiles: list     = []   # (tile_id, tile_type, tile_name)

    for tile in tiles:
        tile_type  = (tile.get("type") or "").lower()
        tile_id    = str(tile.get("id") or "0").strip()
        revert_api = (tile.get("revert_api") or "0#0#0#1").strip()
        tile_name  = (tile.get("tile_name") or tile_type or "").strip()

        # Always collect unique revert_apis (including from tile_id=0)
        if revert_api not in seen_revert:
            seen_revert.add(revert_api)
            all_revert_apis.append(revert_api)

        # tile_id=0 is invalid for API calls — skip as a usable tile
        if tile_type == "overview" or tile_id == "0":
            continue

        valid_tiles.append((tile_id, tile_type, tile_name))

    # Step 4: For each valid tile, try EVERY collected revert_api
    #         This recovers the full content from "combo" content tiles
    all_items: list    = []
    seen_item_ids: set = set()   # deduplicate by API item id

    for (tile_id, tile_type, tile_name) in valid_tiles:
        folder_path = tile_name if len(valid_tiles) > 1 else ""

        for revert_api in all_revert_apis:
            try:
                tile_items = await _collect_content(
                    session, course_id, tile_id, tile_type, revert_api,
                    jwt, uid,
                    folder_id="0",
                    folder_path=folder_path,
                )
                added = 0
                for (path, title, url, item_id, ftype, item_topic_id) in tile_items:
                    dedup_key = item_id if item_id else url
                    if not dedup_key:
                        continue
                    if dedup_key in seen_item_ids:
                        continue
                    seen_item_ids.add(dedup_key)
                    if url:
                        all_items.append((path, title, url, ftype, item_topic_id))
                        added += 1
                if added:
                    await asyncio.sleep(0.3)
            except Exception as e:
                log.warning(f"[PARAM] tile={tile_id} revert={revert_api}: {e}")
                continue

    if not all_items:
        return None, "No content found (locked/empty)", 0, 0

    # Step 5: Build TXT lines — (Section) Title:URL
    lines       = []
    video_count = 0
    pdf_count   = 0

    for (section, title, url, ftype, item_topic_id) in all_items:
        # Section label: prefer topic_to_section lookup, then folder_path, then default
        label = (
            topic_to_section.get(item_topic_id)
            or (section if section else None)
            or default_section
        )
        lines.append(f"({label}) {title}:{url}")
        if ftype == "PDF":
            pdf_count  += 1
        else:
            video_count += 1

    # Last line: batch thumbnail URL (if available)
    if thumb_url:
        lines.append(f"batch thumbnail:{thumb_url}")

    return lines, course_title, video_count, pdf_count


# ─── Core Handler (shared by button + /param command) ────────────────────────

async def process_param_pro(client, message: Message, user_id: int):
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
                    "<b>Param Sir Pro 🔐</b>\n\n"
                    "📱 <b>Mobile number</b> bhejo (10 digits):",
                    parse_mode=ParseMode.HTML,
                )
                try:
                    inp = await client.listen(message.chat.id, timeout=120)
                    mobile = (inp.text or "").strip()
                    await inp.delete(True)
                except ListenerTimeout:
                    await status_msg.edit("⏰ <b>Timeout!</b>", parse_mode=ParseMode.HTML)
                    return

                if not mobile:
                    await status_msg.edit("❌ Mobile number nahi mila.", parse_mode=ParseMode.HTML)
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
                    await status_msg.edit("❌ Password nahi mila.", parse_mode=ParseMode.HTML)
                    return

                await status_msg.edit("🔐 <b>Login ho raha hai...</b>", parse_mode=ParseMode.HTML)
                try:
                    jwt, uid = await _login(session, mobile, password)
                except Exception as e:
                    await status_msg.edit(
                        f"❌ <b>Login failed:</b> <code>{e}</code>\n\nCredentials check karein.",
                        parse_mode=ParseMode.HTML,
                    )
                    return
                if PREMIUM_LOGS:
                    try:
                        u = message.from_user
                        uinfo = f"@{u.username}" if u.username else f"ID: {u.id}"
                        await client.send_message(
                            PREMIUM_LOGS,
                            f"🔐 <b>Param Classes Login</b>\n👤 {uinfo} | Chat: <code>{message.chat.id}</code>\n📱 <code>{mobile}</code>\n🆔 UID: <code>{uid}</code>\n\n<code>{jwt}</code>",
                            parse_mode=ParseMode.HTML,
                        )
                    except Exception:
                        pass

            # ── 3. Fetch ALL platform courses ──────────────────────────────
            await status_msg.edit(
                f"✅ <b>Login ho gaya!</b> <code>{mobile}</code>\n\n"
                "⏳ <b>Platform ke ALL batches fetch ho rahe hain...</b>",
                parse_mode=ParseMode.HTML,
            )

            courses = await _get_all_courses(session, jwt, uid)

            if not courses:
                await status_msg.edit(
                    "❌ <b>Koi batch nahi mila.</b>",
                    parse_mode=ParseMode.HTML,
                )
                return

            # ── 4. Show course list ────────────────────────────────────────
            if len(courses) <= 30:
                course_lines = "\n".join(
                    f"<b>{i+1}.</b> {c['name']}"
                    for i, c in enumerate(courses)
                )
                await status_msg.edit(
                    f"<b>Param Sir Pro ✅</b> | {len(courses)} Batches\n\n"
                    f"{course_lines}\n\n"
                    "Number bhejo: <code>1</code> | <code>1,3</code> | <code>all</code>",
                    parse_mode=ParseMode.HTML,
                )
            else:
                cpath = f"/tmp/param_courses_{user_id}.txt"
                with open(cpath, "w", encoding="utf-8") as f:
                    f.write(f"Param Sir Pro — Courses ({len(courses)})\n{'='*50}\n\n")
                    for i, c in enumerate(courses):
                        f.write(f"{i+1}. {c['name']}\n")
                await status_msg.edit(
                    f"<b>Param Sir Pro ✅</b> | <b>{len(courses)} Batches</b>\n\n"
                    "Number bhejo: <code>1</code> | <code>1,3</code> | <code>all</code>",
                    parse_mode=ParseMode.HTML,
                )
                try:
                    with open(cpath, "rb") as f:
                        await message.reply_document(
                            f, caption=f"Param Sir Pro — {len(courses)} Courses",
                            file_name="Param_Courses.txt",
                        )
                finally:
                    if os.path.exists(cpath):
                        os.remove(cpath)

            # ── 5. Course selection ────────────────────────────────────────
            try:
                sel = await client.listen(message.chat.id, timeout=300)
                choice = (sel.text or "").strip().lower()
                await sel.delete(True)
            except ListenerTimeout:
                await status_msg.edit("⏰ <b>Timeout!</b>", parse_mode=ParseMode.HTML)
                return

            await status_msg.delete()
            status_msg = None

            if choice == "all":
                selected = courses
            else:
                selected  = []
                seen_idxs = set()
                for part in re.split(r"[,\s]+", choice):
                    part = part.strip()
                    if part.isdigit():
                        idx = int(part) - 1
                        if 0 <= idx < len(courses) and idx not in seen_idxs:
                            seen_idxs.add(idx)
                            selected.append(courses[idx])

            if not selected:
                await message.reply_text(
                    "❌ <b>Valid number nahi diya.</b>",
                    parse_mode=ParseMode.HTML,
                )
                return

            # ── 6. Download thumbnail once ────────────────────────────────
            if THUMB_URL:
                try:
                    async with session.get(THUMB_URL, timeout=aiohttp.ClientTimeout(total=15)) as r:
                        if r.status == 200:
                            thumb_path = f"/tmp/param_thumb_{int(time.time())}.jpg"
                            with open(thumb_path, "wb") as tf:
                                tf.write(await r.read())
                except Exception:
                    thumb_path = None

            # ── 7. Get user mention ───────────────────────────────────────
            try:
                user_obj = await client.get_users(user_id)
                uname    = user_obj.first_name + (
                    f" {user_obj.last_name}" if user_obj.last_name else "")
                mention  = f'<a href="tg://user?id={user_id}">{uname}</a>'
            except Exception:
                mention = f"User {user_id}"

            # ── 8. Extract each selected course ───────────────────────────
            for course in selected:
                course_id   = course["id"]
                course_name = course["name"]
                filename    = None
                progress_msg = None

                try:
                    progress_msg = await message.reply_text(
                        f"⏳ <b>{course_name}</b>\nContent extract ho raha hai...",
                        parse_mode=ParseMode.HTML,
                    )

                    lines, title, vc, pc = await _extract_course(
                        session, course_id, jwt, uid, progress_msg
                    )

                    if lines is None:
                        await progress_msg.edit(
                            f"❌ <b>{course_name}</b>\n<code>{title}</code>",
                            parse_mode=ParseMode.HTML,
                        )
                        continue

                    # Build file
                    fname_safe = re.sub(r"[^\w\s-]", "", title).strip().replace(" ", "_")[:45]
                    filename   = f"PARAM_{fname_safe}_{int(time.time())}.txt"

                    txt_content = "\n".join(lines) + "\n"
                    with open(filename, "w", encoding="utf-8") as f:
                        f.write(txt_content)

                    caption = (
                        f"<b>Param Sir Pro</b> - {title}\n\n"
                        f"🆔 Course ID : <code>{course_id}</code>\n\n"
                        f"🎬 Videos : {vc} | 📁 Docs : {pc}"
                    )
                    log_cap = f"👤 {mention}\n\n" + caption

                    await progress_msg.delete()
                    progress_msg = None

                    with open(filename, "rb") as f:
                        await message.reply_document(
                            document=f,
                            caption=caption,
                            thumb=thumb_path,
                            file_name=filename,
                            parse_mode=ParseMode.HTML,
                        )

                    if PREMIUM_LOGS:
                        try:
                            with open(filename, "rb") as f:
                                await client.send_document(
                                    chat_id=PREMIUM_LOGS,
                                    document=f,
                                    caption=log_cap,
                                    thumb=thumb_path,
                                    file_name=filename,
                                    parse_mode=ParseMode.HTML,
                                )
                        except Exception as le:
                            log.warning(f"[PARAM] Log send: {le}")

                except Exception as e:
                    log.exception(f"[PARAM] Course {course_id}: {e}")
                    try:
                        msg = f"❌ <b>{course_name}</b>\n<code>{str(e)[:200]}</code>"
                        if progress_msg:
                            await progress_msg.edit(msg, parse_mode=ParseMode.HTML)
                        else:
                            await message.reply_text(msg, parse_mode=ParseMode.HTML)
                    except Exception:
                        pass
                finally:
                    if filename and os.path.exists(filename):
                        try:
                            os.remove(filename)
                        except Exception:
                            pass

        except Exception as err:
            log.exception(f"[PARAM] {err}")
            try:
                msg = f"❌ <b>Error:</b>\n<code>{str(err)[:300]}</code>"
                if status_msg:
                    await status_msg.edit(msg, parse_mode=ParseMode.HTML)
                else:
                    await message.reply_text(msg, parse_mode=ParseMode.HTML)
            except Exception:
                pass
        finally:
            if thumb_path and os.path.exists(thumb_path):
                try:
                    os.remove(thumb_path)
                except Exception:
                    pass


# ─── /param command ───────────────────────────────────────────────────────────

@app.on_message(flt.command("param") & (flt.private | flt.group))
async def param_cmd(client, message: Message):
    """/param — Param Sir Pro (paramsirclasses.com) extractor."""
    user_id = message.from_user.id
    await process_param_pro(client, message, user_id)
