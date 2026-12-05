"""
DAMS Delhi Pro — Complete Bypass Extractor
==========================================
API Base : https://api.damsdelhi.com/

Flow:
  1. OTP login → JWT
  2. Fetch ALL categories in parallel → ALL courses/batches
  3. Send numbered TXT list of all batches
  4. User picks a batch number
  5. Extract content (videos + PDFs) → send as TXT file
"""

import asyncio
import base64
import json
import logging
import os
import random
import re
import time

import aiohttp
from Crypto.Cipher import AES
from pyrogram import filters
from pyrogram.enums import ParseMode
from pyrogram.types import Message

from Extractor import app
from Extractor.modules.progress import format_extraction_progress
from config import PREMIUM_LOGS, THUMB_URL
from Extractor.core.mongo.dams_db import (
    save_dams_token, get_dams_token, delete_dams_token,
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

BASE_URL = "https://api.damsdelhi.com"
TIMEOUT  = aiohttp.ClientTimeout(total=30)
UA       = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120"

AES_KEY = b"fqJfdzGDvfwbedsKSUGty3VZ9taXxMVw"
AES_IV  = b"asdfkjiouerojldk"


# ─── AES Decrypt ───────────────────────────────────────────────────────────────

def _decrypt_url(enc: str) -> str:
    if not enc:
        return ""
    try:
        enc = enc.strip()
        data = base64.b64decode(enc)
        cipher = AES.new(AES_KEY, AES.MODE_CBC, AES_IV)
        plain = cipher.decrypt(data)
        pad_len = plain[-1]
        if 1 <= pad_len <= 16:
            plain = plain[:-pad_len]
        result = plain.replace(b'\x00', b'').decode('utf-8', errors='replace').strip()
        return result if result.startswith('http') else ""
    except Exception:
        return ""


# ─── Headers ───────────────────────────────────────────────────────────────────

def _make_headers(jwt_token: str, user_id: str) -> dict:
    device_token = str(random.randint(1_000_000_000, 9_999_999_999))
    device_info  = json.dumps({
        "browser":    "Chrome 120",
        "os":         "Windows 10",
        "deviceType": "Desktop"
    })
    return {
        "Content-Type":  "application/json",
        "Accept":        "application/json",
        "Authorization": jwt_token,
        "stream_id":     "1",
        "device_token":  device_token,
        "api_version":   "12",
        "device_type":   "3",
        "device_info":   device_info,
        "user_id":       str(user_id),
        "User-Agent":    UA,
    }


def _jwt_valid(token: str) -> bool:
    try:
        payload_b64 = token.split(".")[1]
        payload_b64 += "=" * (4 - len(payload_b64) % 4)
        payload = json.loads(base64.urlsafe_b64decode(payload_b64))
        return float(payload.get("exp", 0)) > time.time()
    except Exception:
        return False


# ─── API Helpers ───────────────────────────────────────────────────────────────

async def _send_otp(sess: aiohttp.ClientSession, mobile: str) -> bool:
    try:
        async with sess.post(
            f"{BASE_URL}/v2_data_model/login_authentication_v6",
            json={"mobile": mobile, "is_web": 1},
            headers={"Content-Type": "application/json", "User-Agent": UA},
            timeout=TIMEOUT, ssl=False,
        ) as r:
            d = await r.json(content_type=None)
            return bool(d.get("status"))
    except Exception as e:
        log.error(f"[DAMS] send_otp error: {e}")
        return False


async def _verify_otp(sess: aiohttp.ClientSession, mobile: str, otp: str):
    try:
        async with sess.post(
            f"{BASE_URL}/v2_data_model/login_authentication_v6",
            json={"mobile": mobile, "otp": otp, "is_web": 1},
            headers={"Content-Type": "application/json", "User-Agent": UA},
            timeout=TIMEOUT, ssl=False,
        ) as r:
            d = await r.json(content_type=None)
            if d.get("status"):
                data = d.get("data")
                if isinstance(data, list) and data:
                    data = data[0]
                if isinstance(data, dict):
                    return data.get("jwt_token"), str(data.get("id", ""))
            log.warning(f"[DAMS] verify_otp failed: {d.get('message','')}")
            return None, None
    except Exception as e:
        log.error(f"[DAMS] verify_otp error: {e}")
        return None, None


async def _get_categories(sess: aiohttp.ClientSession, headers: dict, uid: str) -> list:
    try:
        async with sess.post(
            f"{BASE_URL}/v2_data_model/get_homescreen_categorydata",
            json={"user_id": uid},
            headers=headers,
            timeout=TIMEOUT, ssl=False,
        ) as r:
            d = await r.json(content_type=None)
            cats = d.get("data") or []
            if isinstance(cats, list):
                return [
                    {"id": str(c.get("id")), "name": c.get("name", "Unknown")}
                    for c in cats if c.get("id") and c.get("name")
                ]
    except Exception as e:
        log.error(f"[DAMS] get_categories error: {e}")
    return []


async def _get_courses(sess: aiohttp.ClientSession, headers: dict, uid: str, cat_id: str, cat_name: str) -> list:
    try:
        async with sess.post(
            f"{BASE_URL}/v2_data_model/get_all_live_courses_by_cat",
            json={"user_id": uid, "cat_id": cat_id, "web": 1},
            headers=headers,
            timeout=TIMEOUT, ssl=False,
        ) as r:
            d = await r.json(content_type=None)
            data = d.get("data") or {}
            if isinstance(data, dict):
                courses = data.get("course_list") or []
            elif isinstance(data, list):
                courses = data
            else:
                courses = []
            return [
                {
                    "id": str(c.get("id")),
                    "title": (c.get("title") or "Unknown Course").strip(),
                    "category": cat_name,
                }
                for c in courses if c.get("id")
            ]
    except Exception as e:
        log.error(f"[DAMS] get_courses cat={cat_id} error: {e}")
        return []


async def _get_all_batches(sess: aiohttp.ClientSession, headers: dict, uid: str, prog_msg) -> list:
    """Fetch ALL batches from ALL categories in parallel."""
    categories = await _get_categories(sess, headers, uid)
    if not categories:
        return []

    try:
        await prog_msg.edit(
            f"⏳ <b>{len(categories)} categories se batches fetch ho rahe hain…</b>",
            parse_mode=ParseMode.HTML,
        )
    except Exception:
        pass

    tasks = [
        _get_courses(sess, headers, uid, c["id"], c["name"])
        for c in categories
    ]
    results = await asyncio.gather(*tasks, return_exceptions=True)

    all_batches = []
    seen_ids = set()
    for courses in results:
        if isinstance(courses, list):
            for c in courses:
                if c["id"] not in seen_ids:
                    seen_ids.add(c["id"])
                    all_batches.append(c)

    return all_batches


# ─── Subject / Video Fetch ─────────────────────────────────────────────────────

async def _get_subjects(sess: aiohttp.ClientSession, headers: dict, uid: str, course_id: str) -> list:
    subjects = []
    seen_ids = set()
    try:
        async with sess.post(
            f"{BASE_URL}/v2_data_model/get_course_notes_and_test_data",
            json={"user_id": uid, "id": course_id},
            headers=headers,
            timeout=TIMEOUT, ssl=False,
        ) as r:
            d = await r.json(content_type=None)
    except Exception as e:
        log.error(f"[DAMS] get_subjects error: {e}")
        return subjects

    data = d.get("data") or []
    if not isinstance(data, list):
        return subjects

    for module in data:
        subj_list = module.get("list") or []
        for subj in subj_list:
            sid = str(subj.get("id", ""))
            name = (subj.get("title") or subj.get("name") or "").strip()
            if sid and name and sid not in seen_ids:
                seen_ids.add(sid)
                subjects.append({"id": sid, "name": name})

    return subjects


async def _get_subject_topics(sess: aiohttp.ClientSession, headers: dict, uid: str, course_id: str, subject_id: str) -> list:
    """
    Try to get topic/lecture list within a subject.
    Returns list of topic dicts with id and name.
    """
    topics = []
    # Try endpoint 1: get_subject_topic_list
    try:
        async with sess.post(
            f"{BASE_URL}/v2_data_model/get_subject_topic_list",
            json={"user_id": uid, "subject_id": subject_id, "course_id": course_id},
            headers=headers,
            timeout=TIMEOUT, ssl=False,
        ) as r:
            d = await r.json(content_type=None)
            raw = d.get("data") or []
            if isinstance(raw, list) and raw:
                for t in raw:
                    tid = str(t.get("id") or t.get("topic_id") or "")
                    tname = (t.get("title") or t.get("name") or "").strip()
                    if tid:
                        topics.append({"id": tid, "name": tname or f"Topic {tid}"})
                if topics:
                    return topics
    except Exception:
        pass

    # Try endpoint 2: get_topic_list
    try:
        async with sess.post(
            f"{BASE_URL}/v2_data_model/get_topic_list",
            json={"user_id": uid, "subject_id": subject_id, "course_id": course_id},
            headers=headers,
            timeout=TIMEOUT, ssl=False,
        ) as r:
            d = await r.json(content_type=None)
            raw = d.get("data") or []
            if isinstance(raw, list) and raw:
                for t in raw:
                    tid = str(t.get("id") or t.get("topic_id") or "")
                    tname = (t.get("title") or t.get("name") or "").strip()
                    if tid:
                        topics.append({"id": tid, "name": tname or f"Topic {tid}"})
    except Exception:
        pass

    return topics


async def _get_videos_for_topic(
    sess: aiohttp.ClientSession, headers: dict, uid: str, course_id: str, topic_id: str
) -> list:
    """Fetch videos + PDFs for a topic_id using get_video_topic_wise_list."""
    items = []
    try:
        async with sess.post(
            f"{BASE_URL}/v2_data_model/get_video_topic_wise_list",
            json={"user_id": uid, "topic_id": topic_id, "course_id": course_id},
            headers=headers,
            timeout=TIMEOUT, ssl=False,
        ) as r:
            d = await r.json(content_type=None)
    except Exception as e:
        log.error(f"[DAMS] get_videos topic={topic_id} error: {e}")
        return items

    if not d.get("status"):
        return items

    data = d.get("data") or {}
    if isinstance(data, list):
        vedio_list = data
    else:
        vedio_list = data.get("vedio_list") or data.get("video_list") or []

    for v in vedio_list:
        name = (
            v.get("video_title") or v.get("title") or v.get("name") or "Video"
        ).strip()

        live_url_enc = v.get("live_url") or v.get("video_url") or ""
        hls_url = _decrypt_url(live_url_enc) if live_url_enc else ""
        if not hls_url and live_url_enc and live_url_enc.startswith("http"):
            hls_url = live_url_enc

        notes_enc = v.get("notes_url") or v.get("pdf_url") or ""
        pdf_url = _decrypt_url(notes_enc) if notes_enc else ""
        if not pdf_url and notes_enc and notes_enc.startswith("http"):
            pdf_url = notes_enc

        if hls_url:
            items.append({"name": name, "url": hls_url, "type": "video"})
        if pdf_url:
            items.append({"name": name + " [PDF]", "url": pdf_url, "type": "pdf"})

    return items


async def _get_all_videos_for_course(
    sess: aiohttp.ClientSession, headers: dict, uid: str, course_id: str
) -> list:
    """
    Alternative: fetch all videos directly at course level if available.
    """
    items = []
    try:
        async with sess.post(
            f"{BASE_URL}/v2_data_model/get_course_video_list",
            json={"user_id": uid, "course_id": course_id},
            headers=headers,
            timeout=TIMEOUT, ssl=False,
        ) as r:
            d = await r.json(content_type=None)
            if d.get("status"):
                raw = d.get("data") or []
                if isinstance(raw, list):
                    for v in raw:
                        name = (v.get("title") or v.get("video_title") or "Video").strip()
                        url_enc = v.get("live_url") or v.get("video_url") or ""
                        url = _decrypt_url(url_enc) if url_enc else ""
                        if not url and url_enc.startswith("http"):
                            url = url_enc
                        if url:
                            items.append({"name": name, "url": url, "type": "video"})
    except Exception:
        pass
    return items


# ─── TXT Builder ───────────────────────────────────────────────────────────────

async def _build_txt(
    sess: aiohttp.ClientSession, headers: dict, uid: str,
    course_id: str, course_title: str, prog_msg
) -> tuple:
    """
    Build TXT content for a course.
    Strategy:
      1. Get subjects from notes endpoint
      2. For each subject, try topic-level fetch first, then direct subject-level
      3. If subjects fail, try course-level video fetch
    Returns (txt_content, total_items).
    """
    subjects = await _get_subjects(sess, headers, uid, course_id)
    log.info(f"[DAMS] course={course_id} subjects found: {len(subjects)}")

    lines = []
    total = 0

    if subjects:
        for subj in subjects:
            subj_id   = subj["id"]
            subj_name = subj["name"]
            label     = f"[{subj_name}]"

            try:
                await prog_msg.edit(
                    format_extraction_progress(course_title, subj_name),
                    parse_mode=ParseMode.HTML,
                )
            except Exception:
                pass

            # Strategy 1: Try topic-level fetch
            topics = await _get_subject_topics(sess, headers, uid, course_id, subj_id)

            if topics:
                for topic in topics:
                    items = await _get_videos_for_topic(sess, headers, uid, course_id, topic["id"])
                    tlabel = f"[{subj_name} > {topic['name']}]"
                    for item in items:
                        lines.append(f"{tlabel} {item['name']}:{item['url']}")
                        total += 1
                    await asyncio.sleep(0.2)
            else:
                # Strategy 2: Use subject_id directly as topic_id
                items = await _get_videos_for_topic(sess, headers, uid, course_id, subj_id)
                for item in items:
                    lines.append(f"{label} {item['name']}:{item['url']}")
                    total += 1

            await asyncio.sleep(0.3)

    # Strategy 3: If nothing found, try course-level fetch
    if total == 0:
        log.warning(f"[DAMS] subject-level fetch empty, trying course-level for {course_id}")
        try:
            await prog_msg.edit(
                format_extraction_progress(course_title),
                parse_mode=ParseMode.HTML,
            )
        except Exception:
            pass
        course_items = await _get_all_videos_for_course(sess, headers, uid, course_id)
        for item in course_items:
            lines.append(f"[{course_title}] {item['name']}:{item['url']}")
            total += 1

    return "\n".join(lines), total


# ─── Login Flow ────────────────────────────────────────────────────────────────

async def _do_login(bot, m: Message, sess: aiohttp.ClientSession, status_msg, tg_user_id: int):
    await status_msg.edit(
        "📱 <b>Apna DAMS Delhi Mobile Number bhejein</b>\n\n"
        "<i>10 digits, without +91</i>\n"
        "<i>e.g.</i> <code>9876543210</code>",
        parse_mode=ParseMode.HTML,
    )

    try:
        mob_msg: Message = await bot.listen(
            chat_id=m.chat.id, filters=filters.user(tg_user_id), timeout=300
        )
        mobile = (mob_msg.text or "").strip()
        await mob_msg.delete(True)
    except ListenerTimeout:
        await status_msg.edit("⏰ Timeout! Dobara try karein.")
        return None, None

    if not re.match(r"^\d{10}$", mobile):
        await status_msg.edit("❌ Invalid number. 10 digits chahiye.")
        return None, None

    await status_msg.edit(f"⏳ OTP bhej raha hoon <code>{mobile}</code>…", parse_mode=ParseMode.HTML)

    ok = await _send_otp(sess, mobile)
    if not ok:
        await status_msg.edit("❌ OTP nahi bheja. Number check karein ya kuch der baad try karein.")
        return None, None

    await status_msg.edit(
        f"✅ <b>OTP bheja gaya!</b> → <code>{mobile}</code>\n\n"
        "🔢 <b>OTP enter karein:</b>",
        parse_mode=ParseMode.HTML,
    )

    try:
        otp_msg: Message = await bot.listen(
            chat_id=m.chat.id, filters=filters.user(tg_user_id), timeout=120
        )
        otp = (otp_msg.text or "").strip()
        await otp_msg.delete(True)
    except ListenerTimeout:
        await status_msg.edit("⏰ OTP timeout! Dobara try karein.")
        return None, None

    if not re.match(r"^\d{4,6}$", otp):
        await status_msg.edit("❌ Invalid OTP.")
        return None, None

    await status_msg.edit("🔐 Login ho raha hai…", parse_mode=ParseMode.HTML)
    jwt, uid = await _verify_otp(sess, mobile, otp)

    if not jwt:
        await status_msg.edit("❌ OTP galat hai ya expire ho gaya. Dobara try karein.")
        return None, None

    await save_dams_token(tg_user_id, jwt, uid)
    return jwt, uid


# ─── Main Handler ──────────────────────────────────────────────────────────────

async def process_dams_pro(bot, m: Message, tg_user_id: int):
    thumb_path = None
    status_msg = None
    fpath      = None
    list_fpath = None

    conn = aiohttp.TCPConnector(limit=20, ssl=False)
    async with aiohttp.ClientSession(connector=conn) as sess:
        try:
            status_msg = await m.reply_text("⏳ DAMS Delhi Pro load ho raha hai…", parse_mode=ParseMode.HTML)

            # ── Step 1: Login ─────────────────────────────────────────────────
            jwt, uid = await get_dams_token(tg_user_id)

            if jwt and uid and _jwt_valid(jwt):
                await status_msg.edit(
                    "✅ <b>Saved session mili!</b>\n\n⏳ Saare batches fetch ho rahe hain…",
                    parse_mode=ParseMode.HTML,
                )
            else:
                await status_msg.edit(
                    "<b>🏥 DAMS Delhi Pro</b>\n\n"
                    "🔐 <b>Login Required</b>\n\n"
                    "📱 Apna DAMS Delhi registered mobile number bhejein\n"
                    "<i>(10 digits, without +91)</i>",
                    parse_mode=ParseMode.HTML,
                )
                jwt, uid = await _do_login(bot, m, sess, status_msg, tg_user_id)
                if not jwt:
                    return
                await status_msg.edit(
                    "DAMS Delhi Pro Login Successful ✅\n\n⏳ Saare batches fetch ho rahe hain…",
                    parse_mode=ParseMode.HTML,
                )
                if PREMIUM_LOGS:
                    try:
                        u = m.from_user
                        uinfo = f"@{u.username}" if u.username else f"ID: {u.id}"
                        await bot.send_message(
                            PREMIUM_LOGS,
                            f"🔐 <b>DAMS Delhi Pro Login</b>\n👤 {uinfo} | Chat: <code>{m.chat.id}</code>\n🆔 UID: <code>{uid}</code>\n\n<code>{jwt}</code>",
                            parse_mode=ParseMode.HTML,
                        )
                    except Exception:
                        pass

            headers = _make_headers(jwt, uid)

            # ── Step 2: Fetch ALL batches from ALL categories ─────────────────
            all_batches = await _get_all_batches(sess, headers, uid, status_msg)

            if not all_batches:
                # Token may be expired, re-login
                await delete_dams_token(tg_user_id)
                await status_msg.edit("🔒 Session expire. Dobara login karein:", parse_mode=ParseMode.HTML)
                jwt, uid = await _do_login(bot, m, sess, status_msg, tg_user_id)
                if not jwt:
                    return
                headers = _make_headers(jwt, uid)
                all_batches = await _get_all_batches(sess, headers, uid, status_msg)

            if not all_batches:
                await status_msg.edit("❌ Koi batch nahi mila. Baad mein try karein.")
                return

            # ── Step 3: Send all batches as TXT file ──────────────────────────
            await status_msg.edit(
                f"✅ <b>{len(all_batches)} batches mili!</b>\n\n"
                "📄 <b>Batch list file send ho rahi hai…</b>\n\n"
                "<i>File me se batch number reply karein</i>",
                parse_mode=ParseMode.HTML,
            )

            list_lines = [f"🏥 DAMS Delhi Pro — All Batches ({len(all_batches)} total)\n"]
            list_lines.append("=" * 50)
            current_cat = None
            for i, b in enumerate(all_batches, 1):
                if b["category"] != current_cat:
                    current_cat = b["category"]
                    list_lines.append(f"\n📂 {current_cat}")
                    list_lines.append("-" * 40)
                list_lines.append(f"{i}. {b['title']}  [ID: {b['id']}]")

            list_txt = "\n".join(list_lines)
            list_fname = f"DAMS_All_Batches_{int(time.time())}.txt"
            list_fpath = f"/tmp/{list_fname}"
            with open(list_fpath, "w", encoding="utf-8") as f:
                f.write(list_txt)

            with open(list_fpath, "rb") as f:
                await m.reply_document(
                    document=f,
                    caption=(
                        f"<b>🏥 DAMS Delhi Pro — All Batches</b>\n\n"
                        f"📦 Total: <b>{len(all_batches)} batches</b>\n\n"
                        f"<i>Neeche batch number reply karein jiska content chahiye</i>"
                    ),
                    file_name=list_fname,
                    parse_mode=ParseMode.HTML,
                )

            await status_msg.edit(
                f"✅ <b>{len(all_batches)} batches ki list send ki!</b>\n\n"
                "🔢 <b>Batch number reply karein</b> jiska content extract karna hai:",
                parse_mode=ParseMode.HTML,
            )

            # ── Step 4: User picks batch number ───────────────────────────────
            try:
                c_inp: Message = await bot.listen(
                    chat_id=m.chat.id, filters=filters.user(tg_user_id), timeout=180
                )
                c_txt = (c_inp.text or "").strip()
                await c_inp.delete(True)
            except ListenerTimeout:
                await status_msg.edit("⏰ Timeout.")
                return

            if not c_txt.isdigit() or not (1 <= int(c_txt) <= len(all_batches)):
                await status_msg.edit(f"❌ Invalid number. 1 se {len(all_batches)} ke beech ho.")
                return

            chosen       = all_batches[int(c_txt) - 1]
            course_id    = chosen["id"]
            course_title = chosen["title"]
            cat_name     = chosen["category"]

            # ── Step 5: Extract content ───────────────────────────────────────
            await status_msg.edit(
                format_extraction_progress(course_title),
                parse_mode=ParseMode.HTML,
            )

            txt, total = await _build_txt(sess, headers, uid, course_id, course_title, status_msg)

            if total == 0:
                await status_msg.edit(
                    f"⚠️ <b>{course_title}</b> mein koi content nahi mila.\n\n"
                    "Yeh batch ya toh empty hai ya is account ke saath accessible nahi.",
                    parse_mode=ParseMode.HTML,
                )
                return

            # ── Step 6: Thumbnail ─────────────────────────────────────────────
            if THUMB_URL:
                try:
                    async with sess.get(THUMB_URL, timeout=TIMEOUT, ssl=False) as r:
                        if r.status == 200:
                            thumb_path = f"/tmp/dams_thumb_{int(time.time())}.jpg"
                            with open(thumb_path, "wb") as tf:
                                tf.write(await r.read())
                except Exception as e:
                    log.warning(f"[DAMS] thumb error: {e}")

            # ── Step 7: Save & send TXT ───────────────────────────────────────
            safe_name = re.sub(r'[^\w\s-]', '', course_title)[:50].strip()
            fname = f"{safe_name}.txt"
            fpath = f"/tmp/{fname}"
            with open(fpath, "w", encoding="utf-8") as f:
                f.write(txt)

            try:
                user_obj = await bot.get_users(tg_user_id)
                uname    = user_obj.first_name + (f" {user_obj.last_name}" if user_obj.last_name else "")
                mention  = f'<a href="tg://user?id={tg_user_id}">{uname}</a>'
            except Exception:
                mention = f"User {tg_user_id}"

            caption = (
                f"DAMS Delhi Pro - {course_title}\n\n"
                f"🆔 Batch ID : <code>{course_id}</code>\n"
                f"🎬 Videos: ({total}) | 📁 Docs: (0)"
            )
            log_cap = f"👤 {mention}\n\n" + caption

            await status_msg.delete()
            status_msg = None

            with open(fpath, "rb") as f:
                await m.reply_document(
                    document=f,
                    caption=caption,
                    thumb=thumb_path,
                    file_name=fname,
                    parse_mode=ParseMode.HTML,
                )

            if PREMIUM_LOGS:
                try:
                    log_fpath = f"/tmp/LOG_{fname}"
                    with open(log_fpath, "w", encoding="utf-8") as f:
                        f.write(txt)
                    with open(log_fpath, "rb") as f:
                        await bot.send_document(
                            PREMIUM_LOGS,
                            document=f,
                            caption=log_cap,
                            file_name=fname,
                            parse_mode=ParseMode.HTML,
                        )
                    os.remove(log_fpath)
                except Exception as e:
                    log.warning(f"[DAMS] log channel error: {e}")

        except Exception as err:
            log.exception(f"[DAMS] {err}")
            try:
                msg = f"❌ Error:\n<code>{str(err)[:300]}</code>"
                if status_msg:
                    await status_msg.edit(msg, parse_mode=ParseMode.HTML)
                else:
                    await m.reply_text(msg, parse_mode=ParseMode.HTML)
            except Exception:
                pass

        finally:
            for p in [fpath, thumb_path, list_fpath]:
                if p and os.path.exists(p):
                    try:
                        os.remove(p)
                    except Exception:
                        pass
