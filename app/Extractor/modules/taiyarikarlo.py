"""
Taiyari Karlo Pro — Firebase Auth + Firestore Batch Extractor
=============================================================
Backend : Firebase project 'taiyari-karlo'
Auth    : signInWithEmailAndPassword / signUp via Firebase REST
Data    : Firestore - courses/{id}/lessons/{id}/content/{id}

Flow:
  1. Check MongoDB for saved Firebase token  → refresh if found
  2. If no token  → ask mobile + password   → Firebase login/signup
  3. Save refresh_token to MongoDB
  4. Ask for batch name keyword to search
  5. Show matching courses  → user sends course ID
  6. Fetch lessons → content → build TXT → upload
"""

import logging
import os
import re
import time

import aiohttp
from pyrogram.enums import ParseMode
from pyrogram.types import Message

from Extractor import app
from Extractor.modules.progress import format_extraction_progress
from config import PREMIUM_LOGS, THUMB_URL
from Extractor.core.mongo.taiyarikarlo_db import (
    save_tk_token, get_tk_token, delete_tk_token,
)

try:
    from pyromod.exceptions import ListenerTimeout
except ImportError:
    try:
        from pyromod.listen import ListenerTimeout
    except ImportError:
        class ListenerTimeout(Exception):
            pass

log = logging.getLogger(__name__)

FIREBASE_API_KEY  = "AIzaSyBWwJ_B2eSYeIEGPzanJ097kcMnszGvcPo"
FIRESTORE_BASE    = (
    "https://firestore.googleapis.com/v1"
    "/projects/taiyari-karlo/databases/(default)/documents"
)
AUTH_URL          = "https://identitytoolkit.googleapis.com/v1"
REFRESH_URL       = "https://securetoken.googleapis.com/v1/token"

_HDR = {
    "Content-Type": "application/json",
    "Accept":       "application/json",
    "User-Agent":   (
        "Mozilla/5.0 (Linux; Android 12; Pixel 6) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Mobile Safari/537.36"
    ),
}

TIMEOUT = aiohttp.ClientTimeout(total=30)


# ─── Firebase helpers ──────────────────────────────────────────────────────────

async def _fb_post(sess: aiohttp.ClientSession, path: str, body: dict) -> dict:
    url = f"{AUTH_URL}/{path}?key={FIREBASE_API_KEY}"
    try:
        async with sess.post(url, json=body, headers=_HDR, timeout=TIMEOUT, ssl=False) as r:
            return await r.json(content_type=None)
    except Exception as e:
        log.error(f"[TK] firebase POST {path}: {e}")
        return {}


async def firebase_login(sess, email: str, password: str) -> dict:
    """signInWithPassword → returns {idToken, refreshToken, localId} or error."""
    return await _fb_post(sess, "accounts:signInWithPassword", {
        "email": email, "password": password, "returnSecureToken": True,
    })


async def firebase_signup(sess, email: str, password: str) -> dict:
    """signUp → creates account and returns tokens."""
    return await _fb_post(sess, "accounts:signUp", {
        "email": email, "password": password, "returnSecureToken": True,
    })


async def firebase_refresh(sess, refresh_token: str) -> tuple:
    """Refresh expired idToken. Returns (new_id_token, new_refresh_token) or (None, None)."""
    try:
        url = f"{REFRESH_URL}?key={FIREBASE_API_KEY}"
        body = {"grant_type": "refresh_token", "refresh_token": refresh_token}
        async with sess.post(url, json=body, headers=_HDR, timeout=TIMEOUT, ssl=False) as r:
            d = await r.json(content_type=None)
            return d.get("id_token"), d.get("refresh_token")
    except Exception as e:
        log.error(f"[TK] refresh token error: {e}")
        return None, None


# ─── Firestore helpers ─────────────────────────────────────────────────────────

def _fv(field_value: dict):
    """Extract python value from Firestore field value object."""
    for k, v in field_value.items():
        if k == "arrayValue":
            return [_fv(x) for x in v.get("values", [])]
        if k == "mapValue":
            return {fk: _fv(fv) for fk, fv in v.get("fields", {}).items()}
        return v
    return None


async def _fs_get(sess, path: str, token: str = "") -> dict:
    url = f"{FIRESTORE_BASE}/{path}?key={FIREBASE_API_KEY}"
    headers = dict(_HDR)
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        async with sess.get(url, headers=headers, timeout=TIMEOUT, ssl=False) as r:
            return await r.json(content_type=None)
    except Exception as e:
        log.error(f"[TK] Firestore GET {path}: {e}")
        return {}


async def _fs_list_all(sess, collection: str, token: str = "", page_size: int = 100) -> list:
    """Paginate through entire Firestore collection and return all documents."""
    docs = []
    page_token = ""
    while True:
        url = (
            f"{FIRESTORE_BASE}/{collection}"
            f"?key={FIREBASE_API_KEY}&pageSize={page_size}"
        )
        if page_token:
            url += f"&pageToken={page_token}"
        headers = dict(_HDR)
        if token:
            headers["Authorization"] = f"Bearer {token}"
        try:
            async with sess.get(url, headers=headers, timeout=TIMEOUT, ssl=False) as r:
                d = await r.json(content_type=None)
        except Exception as e:
            log.error(f"[TK] Firestore list {collection}: {e}")
            break
        batch = d.get("documents", [])
        docs.extend(batch)
        page_token = d.get("nextPageToken", "")
        if not page_token or not batch:
            break
    return docs


def _doc_fields(doc: dict) -> dict:
    """Extract all field values from a Firestore document dict."""
    raw = doc.get("fields", {})
    return {k: _fv(v) for k, v in raw.items()}


# ─── Course / lesson fetching ──────────────────────────────────────────────────

async def search_courses(sess, keyword: str) -> list:
    """Fetch ALL courses and filter by keyword (case-insensitive)."""
    all_docs = await _fs_list_all(sess, "courses")
    keyword_l = keyword.lower()
    results = []
    for doc in all_docs:
        f = _doc_fields(doc)
        title = str(f.get("title", "")).strip()
        course_type = str(f.get("type", "Course"))
        if keyword_l in title.lower():
            results.append({
                "id":    doc["name"].split("/")[-1],
                "title": title,
                "type":  course_type,
                "price": f.get("new_price", ""),
            })
    return results


async def get_course_title(sess, course_id: str) -> str:
    d = await _fs_get(sess, f"courses/{course_id}")
    f = _doc_fields(d)
    return str(f.get("title", "Taiyari Karlo")).strip()


async def get_lessons(sess, course_id: str) -> list:
    """Returns sorted list of {id, subject, title, index} for the course."""
    docs = await _fs_list_all(sess, f"courses/{course_id}/lessons")
    lessons = []
    for doc in docs:
        f = _doc_fields(doc)
        lessons.append({
            "id":      doc["name"].split("/")[-1],
            "subject": str(f.get("subject", "")).strip(),
            "title":   str(f.get("title", "")).strip(),
            "index":   int(f.get("index", 0)) if f.get("index") is not None else 0,
        })
    lessons.sort(key=lambda x: x["index"])
    return lessons


async def get_content(sess, course_id: str, lesson_id: str) -> list:
    """Returns sorted list of {type, title, url, index} for a lesson."""
    docs = await _fs_list_all(sess, f"courses/{course_id}/lessons/{lesson_id}/content")
    items = []
    for doc in docs:
        f = _doc_fields(doc)
        ctype = str(f.get("type", "")).lower()
        title = str(f.get("title", "")).strip()
        index = int(f.get("index", 0)) if f.get("index") is not None else 0

        if ctype == "video":
            url = (
                str(f.get("hlsUrl", "")).strip()
                or str(f.get("zw_media_url", "")).strip()
            )
        elif ctype == "pdf":
            url = str(f.get("ref", "")).strip()
        elif ctype == "dpp":
            url = str(f.get("ref", "")).strip()
        else:
            url = (
                str(f.get("hlsUrl", "")).strip()
                or str(f.get("ref", "")).strip()
            )

        if url:
            items.append({
                "type":  ctype,
                "title": title,
                "url":   url,
                "index": index,
            })
    items.sort(key=lambda x: x["index"])
    return items


# ─── TXT builder ───────────────────────────────────────────────────────────────

async def build_txt(sess, course_id: str) -> tuple:
    """
    Returns (txt_content, course_title, total_count).
    Format: [CourseTitle (Subject)] ContentTitle:URL
    """
    course_title = await get_course_title(sess, course_id)
    lessons = await get_lessons(sess, course_id)

    lines = []
    total = 0

    for lesson in lessons:
        subject = lesson["subject"] or lesson["title"] or "General"
        content_items = await get_content(sess, course_id, lesson["id"])

        for item in content_items:
            label = f"[{course_title} ({subject})]"
            line  = f"{label} {item['title']}:{item['url']}"
            lines.append(line)
            total += 1

    txt = "\n".join(lines)
    return txt, course_title, total


# ─── Auth flow helpers ─────────────────────────────────────────────────────────

async def _ensure_token(sess, client, message, user_id: int):
    """
    Returns (id_token, uid) — refreshes if stale, else runs full login flow.
    Returns (None, None) if user cancels / error.
    """
    id_token, refresh_token, uid = await get_tk_token(user_id)

    # Try refreshing existing token first
    if refresh_token:
        new_id, new_refresh = await firebase_refresh(sess, refresh_token)
        if new_id:
            await save_tk_token(user_id, new_id, new_refresh, uid)
            return new_id, uid
        # Refresh failed → fall through to full login

    # ── Ask for mobile ─────────────────────────────────────────────────────
    ask = await message.reply_text(
        "**Taiyari Karlo Pro** 🔐\n\n"
        "📱 Apna **mobile number** bhejein:\n"
        "_(10 digits, without +91)_",
        parse_mode=ParseMode.MARKDOWN,
    )
    try:
        mob_msg: Message = await client.listen(message.chat.id, timeout=300)
    except ListenerTimeout:
        await ask.delete()
        await message.reply_text("⏰ Timeout. /start karein dobara.")
        return None, None
    mobile = mob_msg.text.strip() if mob_msg.text else ""
    await mob_msg.delete()
    await ask.delete()

    if not re.match(r"^\d{10}$", mobile):
        await message.reply_text("❌ Invalid mobile number. 10 digits chahiye.")
        return None, None

    # ── Ask for password ───────────────────────────────────────────────────
    ask2 = await message.reply_text(
        "🔑 Apna **password** bhejein:\n"
        "_(Taiyari Karlo app wala, minimum 6 characters)_",
        parse_mode=ParseMode.MARKDOWN,
    )
    try:
        pwd_msg: Message = await client.listen(message.chat.id, timeout=300)
    except ListenerTimeout:
        await ask2.delete()
        await message.reply_text("⏰ Timeout. /start karein dobara.")
        return None, None
    password = pwd_msg.text.strip() if pwd_msg.text else ""
    await pwd_msg.delete()
    await ask2.delete()

    if len(password) < 6:
        await message.reply_text("❌ Password minimum 6 characters hona chahiye.")
        return None, None

    email = f"{mobile}@taiyarikarlo.com"
    wait_msg = await message.reply_text("🔄 Login ho raha hai...")

    # ── Try login first ────────────────────────────────────────────────────
    resp = await firebase_login(sess, email, password)
    err  = (resp.get("error") or {}).get("message", "")

    if resp.get("idToken"):
        id_token     = resp["idToken"]
        refresh_token = resp["refreshToken"]
        uid          = resp.get("localId", "")
        await save_tk_token(user_id, id_token, refresh_token, uid)
        await wait_msg.delete()
        if PREMIUM_LOGS:
            try:
                u = message.from_user
                uinfo = f"@{u.username}" if u.username else f"ID: {u.id}"
                await client.send_message(
                    PREMIUM_LOGS,
                    f"🔐 <b>Taiyari Karlo Login</b>\n👤 {uinfo} | Chat: <code>{message.chat.id}</code>\n📱 <code>{mobile}</code>\n🆔 UID: <code>{uid}</code>\n\n<code>{id_token}</code>",
                    parse_mode=ParseMode.HTML,
                )
            except Exception:
                pass
        return id_token, uid

    # ── If not found, create account ───────────────────────────────────────
    if "EMAIL_NOT_FOUND" in err or "INVALID_LOGIN_CREDENTIALS" in err:
        await wait_msg.edit_text("📋 Account nahi mila. Naya account bana raha hai...")
        resp2 = await firebase_signup(sess, email, password)
        err2  = (resp2.get("error") or {}).get("message", "")

        if resp2.get("idToken"):
            id_token      = resp2["idToken"]
            refresh_token = resp2["refreshToken"]
            uid           = resp2.get("localId", "")
            await save_tk_token(user_id, id_token, refresh_token, uid)
            await wait_msg.delete()
            return id_token, uid

        if "EMAIL_EXISTS" in err2:
            await wait_msg.delete()
            await message.reply_text(
                "❌ Account hai lekin password galat hai.\n"
                "Sahi password try karein ya `/tk_logout` karein."
            )
            return None, None

        await wait_msg.delete()
        await message.reply_text(f"❌ Signup error: `{err2}`")
        return None, None

    if "INVALID_PASSWORD" in err or "INVALID_LOGIN_CREDENTIALS" in err:
        await wait_msg.delete()
        await message.reply_text(
            "❌ Password galat hai.\n"
            "Taiyari Karlo app ka password use karein."
        )
        return None, None

    await wait_msg.delete()
    await message.reply_text(f"❌ Login error: `{err}`\nDobara try karein.")
    return None, None


# ─── Main entry point ──────────────────────────────────────────────────────────

async def process_taiyarikarlo_pro(client, message, user_id: int):
    async with aiohttp.ClientSession() as sess:
        # Step 1: Ensure we have a valid Firebase token
        id_token, uid = await _ensure_token(sess, client, message, user_id)
        if not id_token:
            return

        await message.reply_text(
            "**Taiyari Karlo Pro ✅**\n\n"
            "🔍 Batch ka naam type karein (partial search allowed):\n"
            "_(e.g. `Art Culture`, `Rajasthan History`, `REET`)_",
            parse_mode=ParseMode.MARKDOWN,
        )

        # Step 2: Get search keyword
        try:
            kw_msg: Message = await client.listen(message.chat.id, timeout=300)
        except ListenerTimeout:
            await message.reply_text("⏰ Timeout. Dobara try karein.")
            return
        keyword = kw_msg.text.strip() if kw_msg.text else ""
        await kw_msg.delete()

        if not keyword:
            await message.reply_text("❌ Keyword nahi diya.")
            return

        search_msg = await message.reply_text(f"🔍 Searching `{keyword}`...")
        courses = await search_courses(sess, keyword)

        if not courses:
            await search_msg.edit_text(f"❌ `{keyword}` se koi batch nahi mila. Aur keyword try karein.")
            return

        # Step 3: Show results
        lines = [f"**Taiyari Karlo Pro ✅**\n\n🗂️ **{len(courses)} Batch(es) mila:**\n"]
        for i, c in enumerate(courses[:40], 1):
            price = f"₹{c['price']}" if c.get("price") else ""
            lines.append(f"`{c['id']}` — {c['title']} {price}")
        if len(courses) > 40:
            lines.append(f"\n_...aur {len(courses)-40} batches hain. Keyword refine karein._")
        lines.append("\n📤 **Ek Course ID bhejein:**")

        await search_msg.edit_text(
            "\n".join(lines),
            parse_mode=ParseMode.MARKDOWN,
        )

        # Step 4: Get course ID
        try:
            id_msg: Message = await client.listen(message.chat.id, timeout=300)
        except ListenerTimeout:
            await message.reply_text("⏰ Timeout. Dobara try karein.")
            return
        course_id = id_msg.text.strip() if id_msg.text else ""
        await id_msg.delete()

        if not re.match(r"^\d+$", course_id):
            await message.reply_text("❌ Valid Course ID bhejein (sirf numbers).")
            return

        # Step 5: Extract
        prog_msg = await message.reply_text(
            format_extraction_progress(course_id, "Lessons aur content fetch ho raha hai"),
            parse_mode=ParseMode.HTML,
        )

        try:
            txt, course_title, total = await build_txt(sess, course_id)
        except Exception as e:
            log.error(f"[TK] build_txt error: {e}")
            await prog_msg.edit_text(f"❌ Extract failed: `{e}`")
            return

        if total == 0:
            await prog_msg.edit_text(
                f"⚠️ Course `{course_id}` mein koi video/PDF nahi mila.\n"
                "Ye batch empty ho sakta hai ya unavailable."
            )
            return

        # Step 6: Save & send TXT
        safe_name = re.sub(r'[^\w\s-]', '', course_title)[:50].strip()
        fname = f"TK_{safe_name}_{course_id}.txt"
        fpath = f"/tmp/{fname}"
        with open(fpath, "w", encoding="utf-8") as f:
            f.write(txt)

        caption = (
            f"**Taiyari Karlo Pro ✅**\n\n"
            f"📚 **{course_title}**\n"
            f"🆔 ID: `{course_id}`\n"
            f"📦 Total Items: `{total}`\n\n"
            f"By: **JRF Adda Pro Bot**"
        )

        await prog_msg.delete()

        # Download thumbnail to local tmp file if THUMB_URL is a URL
        thumb_path = None
        if THUMB_URL:
            try:
                async with aiohttp.ClientSession() as thumb_sess:
                    async with thumb_sess.get(THUMB_URL, timeout=TIMEOUT, ssl=False) as r:
                        if r.status == 200:
                            thumb_path = "/tmp/tk_thumb.jpg"
                            with open(thumb_path, "wb") as tf:
                                tf.write(await r.read())
            except Exception as e:
                log.warning(f"[TK] thumb download error: {e}")
                thumb_path = None

        try:
            await client.send_document(
                message.chat.id,
                document=fpath,
                caption=caption,
                parse_mode=ParseMode.MARKDOWN,
                thumb=thumb_path,
                force_document=True,
            )
        except Exception as e:
            log.error(f"[TK] send_document error: {e}")
            await message.reply_text(f"❌ File bhejne mein error: {e}")
        finally:
            try:
                os.remove(fpath)
            except Exception:
                pass
            if thumb_path:
                try:
                    os.remove(thumb_path)
                except Exception:
                    pass

        # Log to premium channel
        if PREMIUM_LOGS:
            try:
                log_fpath = f"/tmp/LOG_{fname}"
                with open(log_fpath, "w", encoding="utf-8") as f:
                    f.write(txt)
                await client.send_document(
                    PREMIUM_LOGS,
                    document=log_fpath,
                    caption=caption,
                    parse_mode=ParseMode.MARKDOWN,
                )
                os.remove(log_fpath)
            except Exception as e:
                log.warning(f"[TK] log channel error: {e}")
