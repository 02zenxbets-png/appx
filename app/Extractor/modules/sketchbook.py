"""
Sketchbook by Abhishek (sketchbookbyabhishek.in) — Full Extractor
==================================================================
Backend : Videocrypt  appapi.videocrypt.in/data_model  (App ID 876)
Auth    : Mobile + Password  (AES-128-CBC encrypted request/response)
Flow    : Login → ALL courses list → User picks → Recursive folder extraction
TXT fmt : (Section) Title:URL  — same as Param / Chandra pattern

Discovery notes:
- appId 876 found via Next.js SSR data: /_next/data/{buildId}/index.json
- content/get_folder_list requires `type` (from tile.type) + `revert_api` (from tile.revert_api)
- Folder tree is multi-level recursive (depth up to ~5)
- file_url = m3u8 HLS (non-DRM), join_url = direct S3 mp4 (fallback)
"""

import asyncio
import base64
import json
import logging
import os
import re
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
APP_ID      = "876"

KEY_BASE = "%!F*&^$)_*%3f&B+"
IV_BASE  = "#*$DJvyw2w%!_-$@"

TIMEOUT = aiohttp.ClientTimeout(total=30)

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
    key     = _h_derive(KEY_BASE, g).encode()
    iv      = _h_derive(IV_BASE,  g).encode()
    cipher  = AES.new(key, AES.MODE_CBC, iv)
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
        {"mobile": mobile, "password": password, "is_social": 0, "device_id": "sketch-bot-001"},
        "jwt", "0",
    )
    if not result.get("status"):
        raise ValueError(result.get("message", "Login failed"))
    jwt = result["data"]["jwt"]
    uid = _jwt_uid(jwt)
    return jwt, uid


# ─── All Courses ──────────────────────────────────────────────────────────────

async def _get_all_courses(session: aiohttp.ClientSession, jwt: str, uid: str) -> list:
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
            log.warning(f"[SKETCHBOOK] get_all_courses page={page}: {e}")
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


# ─── URL Helpers ──────────────────────────────────────────────────────────────

def _best_url(item: dict) -> str:
    is_drm     = item.get("is_drm") in ("1", 1)
    file_url   = (item.get("file_url") or "").strip()
    join_url   = (item.get("join_url") or "").strip()
    vdc_id     = (item.get("vdc_id") or "").strip()
    pdf_url    = (item.get("pdf_url") or item.get("document_url") or "").strip()
    video_type = str(item.get("video_type") or "")
    thumb      = (item.get("thumbnail_url") or "").strip()

    # PDF — check pdf_url and file_url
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

    # Non-DRM: prefer m3u8 file_url (HLS)
    if not is_drm:
        if ".m3u8" in file_url:
            return file_url
        bitrates = item.get("bitrate_urls") or []
        for b in bitrates:
            if ".m3u8" in b.get("url", ""):
                return b["url"]
        # Direct S3 mp4 via join_url as fallback
        if join_url and join_url.startswith("http"):
            return join_url

    # DRM fallback → MPD via vdc_id
    if vdc_id:
        return f"https://appapi.videocrypt.in/{APP_ID}/{vdc_id}.mpd"
    if ".mpd" in file_url:
        return file_url
    if ".m3u8" in file_url:
        return file_url
    if join_url and join_url.startswith("http"):
        return join_url

    return file_url


def _item_type(item: dict) -> str:
    url = _best_url(item)
    if (
        url.lower().endswith(".pdf")
        or "file_manager/pdf" in url
        or ".pdf" in (item.get("pdf_url") or "").lower()
    ):
        return "PDF"
    if "youtu" in url:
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
        log.debug(f"[SKETCHBOOK] folder_list tile={tile_id} folder={folder_id}: {e}")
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
    """
    if depth > 7:
        return []

    data  = await _fetch_folder(
        session, course_id, tile_id, folder_id, tile_type, revert_api, jwt, uid
    )
    items = []

    for f in data.get("file_result") or []:
        title   = (f.get("title") or "Untitled").strip()
        url     = _best_url(f)
        ftype   = _item_type(f)
        item_id = str(f.get("id") or "")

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


# ─── Course Extractor ─────────────────────────────────────────────────────────

async def _extract_course(
    session: aiohttp.ClientSession,
    course_id: str,
    jwt: str,
    uid: str,
    progress_msg: Message,
) -> tuple:
    """
    Extract all content from a Sketchbook course.
    Returns (lines, course_title, video_count, pdf_count).

    KEY BEHAVIOURS:
    - Uses course/get_course_detail (not deprecated endpoint)
    - content/get_folder_list requires tile.type + tile.revert_api
    - tile_id=0 is invalid → skip but collect revert_api
    - Tries ALL collected revert_apis on each valid tile (catches combo tiles)
    - Section names: from folder_path (depth-first tree label)
    - Deduplicates by item_id fallback to URL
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
        format_extraction_progress(
            course_title, f"{len(tiles)} tiles", "Content fetch ho raha hai"
        ),
        parse_mode=ParseMode.HTML,
    )

    # Step 2: Gather all unique revert_apis + valid tile entries
    seen_revert: set     = set()
    all_revert_apis: list = []
    valid_tiles: list     = []   # (tile_id, tile_type, tile_name, revert_api)

    for tile in tiles:
        tile_type  = (tile.get("type") or "").lower().strip()
        tile_id    = str(tile.get("id") or "0").strip()
        revert_api = (tile.get("revert_api") or "0#0#0#0").strip()
        tile_name  = (tile.get("tile_name") or tile_type or "Content").strip()

        # Always collect unique revert_apis (even from tile_id=0)
        if revert_api not in seen_revert:
            seen_revert.add(revert_api)
            all_revert_apis.append(revert_api)

        # Skip non-content tiles (overview, tile_id=0)
        if tile_type == "overview" or tile_id == "0":
            continue

        valid_tiles.append((tile_id, tile_type, tile_name, revert_api))

    await progress_msg.edit(
        f"⏳ <b>{course_title}</b>\n"
        f"📂 Valid tiles: {len(valid_tiles)} | revert_apis: {len(all_revert_apis)}",
        parse_mode=ParseMode.HTML,
    )

    # Step 3: For each valid tile, try EVERY collected revert_api
    all_items: list    = []
    seen_item_ids: set = set()

    for (tile_id, tile_type, tile_name, tile_revert) in valid_tiles:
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
                    if not dedup_key or dedup_key in seen_item_ids:
                        continue
                    seen_item_ids.add(dedup_key)
                    if url:
                        all_items.append((path, title, url, ftype, item_topic_id))
                        added += 1
                if added:
                    await asyncio.sleep(0.3)
            except Exception as e:
                log.warning(f"[SKETCHBOOK] tile={tile_id} revert={revert_api}: {e}")
                continue

    if not all_items:
        return None, "No content found (course may be locked/empty)", 0, 0

    # Step 4: Build TXT lines — (Section) Title:URL
    lines       = []
    video_count = 0
    pdf_count   = 0

    for (section, title, url, ftype, _topic_id) in all_items:
        label = section if section else course_title
        lines.append(f"({label}) {title}:{url}")
        if ftype == "PDF":
            pdf_count  += 1
        else:
            video_count += 1

    if thumb_url:
        lines.append(f"batch thumbnail:{thumb_url}")

    return lines, course_title, video_count, pdf_count


# ─── Core Handler ─────────────────────────────────────────────────────────────

async def process_sketchbook_pro(client, message: Message, user_id: int):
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
                    "<b>🎨 Sketchbook by Abhishek Extractor</b>\n\n"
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
                                f"🔐 <b>Sketchbook Login</b>\n👤 {uinfo} | Chat: <code>{message.chat.id}</code>\n📱 <code>{mobile_no}</code>\n🆔 UID: <code>{uid}</code>\n\n<code>{jwt}</code>",
                                parse_mode=ParseMode.HTML,
                            )
                        except Exception:
                            pass

            # ── 3. Fetch ALL platform courses ──────────────────────────────
            await status_msg.edit(
                f"✅ <b>Login ho gaya!</b> <code>{mobile}</code>\n\n"
                "⏳ <b>Sketchbook ke ALL courses fetch ho rahe hain...</b>",
                parse_mode=ParseMode.HTML,
            )

            courses = await _get_all_courses(session, jwt, uid)

            if not courses:
                await status_msg.edit(
                    "❌ <b>Koi course nahi mila.</b> Account check karein.",
                    parse_mode=ParseMode.HTML,
                )
                return

            # ── 4. Show course list ────────────────────────────────────────
            course_list_text = "\n".join(
                f"{i+1}. {c['name']}" for i, c in enumerate(courses)
            )
            await status_msg.edit(
                f"<b>🎨 Sketchbook — {len(courses)} Courses</b>\n\n"
                f"<code>{course_list_text}</code>\n\n"
                "📌 Course number bhejo (ya <code>all</code> for sab):",
                parse_mode=ParseMode.HTML,
            )

            try:
                sel_inp = await client.listen(message.chat.id, timeout=180)
                sel_text = (sel_inp.text or "").strip().lower()
                await sel_inp.delete(True)
            except ListenerTimeout:
                await status_msg.edit("⏰ <b>Timeout!</b>", parse_mode=ParseMode.HTML)
                return

            # ── 5. Determine selected courses ─────────────────────────────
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
                        "❌ <b>Invalid selection.</b> Number(s) bhejo.",
                        parse_mode=ParseMode.HTML,
                    )
                    return

            # ── 6. Extract each selected course ───────────────────────────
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
                fname       = f"sketchbook_{safe_name}.txt"

                buf = BytesIO(txt_content.encode())
                buf.name = fname

                caption = (
                    f"<b>🎨 Sketchbook by Abhishek</b>\n"
                    f"📚 <b>Course:</b> {course_title}\n"
                    f"🎬 Videos: <b>{vc}</b> | 📄 PDFs: <b>{pc}</b>\n"
                    f"📦 Total: <b>{vc + pc}</b> items"
                )

                # Thumbnail
                thumb_path = None
                try:
                    async with session.get(THUMB_URL, timeout=aiohttp.ClientTimeout(total=10)) as tr:
                        if tr.status == 200:
                            tdata = await tr.read()
                            thumb_path = f"/tmp/sketchbook_thumb_{user_id}.jpg"
                            with open(thumb_path, "wb") as tf:
                                tf.write(tdata)
                except Exception:
                    pass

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
            log.exception(f"[SKETCHBOOK] process_sketchbook_pro: {e}")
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


