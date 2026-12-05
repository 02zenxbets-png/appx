"""
IFAS Pro — OTP / Token Login + Batch Extractor
===============================================
Flow:
  1. Check MongoDB for saved token  → skip login if found
  2. If no token / expired          → OTP or direct token login
  3. After login                    → save token to MongoDB, show token (never delete)
  4. Extract batch URL(s)           → progress in a separate message
"""

import logging
import os
import re
import tempfile
from html import escape

import aiohttp
from pyrogram import filters
from pyrogram.enums import ParseMode
from pyrogram.types import Message

from Extractor import app
from Extractor.modules.progress import format_extraction_progress
from Extractor.modules.next_topper_pro import _fetch_document_thumbnail
from config import PREMIUM_LOGS, THUMB_URL
from Extractor.core.mongo.ifas_db import (
    save_ifas_token, get_ifas_token, delete_ifas_token,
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

BASE_URL    = "https://stagingbackend.ifasonline.com"
INDIA_ID    = "625fd32730b905c976c61d55"
DEVICE_TYPE = "web"

_HDR = {
    "Content-Type": "application/json",
    "Accept":        "application/json",
    "User-Agent":    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                     "AppleWebKit/537.36 (KHTML, like Gecko) "
                     "Chrome/124.0.0.0 Safari/537.36",
    "Origin":        "https://ifasonline.com",
    "Referer":       "https://ifasonline.com/",
}

MONGO_RE = re.compile(r'[a-f0-9]{24}', re.IGNORECASE)


# ─── HTTP helpers ──────────────────────────────────────────────────────────────

async def _post(sess, path, body, token=""):
    hdrs = dict(_HDR)
    if token:
        hdrs["Authorization"] = f"Bearer {token}"
    try:
        async with sess.post(
            BASE_URL + path, json=body, headers=hdrs,
            timeout=aiohttp.ClientTimeout(total=30), ssl=False,
        ) as r:
            data = await r.json(content_type=None)
            data["_http_status"] = r.status
            return data
    except Exception as e:
        log.error(f"[IFAS] POST {path}: {e}")
        return {}


async def _get(sess, path, token=""):
    hdrs = dict(_HDR)
    if token:
        hdrs["Authorization"] = f"Bearer {token}"
    try:
        async with sess.get(
            BASE_URL + path, headers=hdrs,
            timeout=aiohttp.ClientTimeout(total=30), ssl=False,
        ) as r:
            return await r.json(content_type=None)
    except Exception as e:
        log.error(f"[IFAS] GET {path}: {e}")
        return {}


# ─── API calls ─────────────────────────────────────────────────────────────────

async def api_send_otp(sess, mobile):
    resp = await _post(sess, "/v1/auth/website/get-otp", {
        "mobileNo": mobile, "countryId": INDIA_ID, "deviceType": DEVICE_TYPE,
    })
    return resp.get("statusCode") == 200 and resp.get("status") == "success"


async def api_verify_otp(sess, mobile, otp):
    resp = await _post(sess, "/v1/auth/web/verify-otp", {
        "mobileNo": mobile, "otp": otp,
        "countryId": INDIA_ID, "deviceType": DEVICE_TYPE,
    })
    if resp.get("statusCode") != 200:
        return None
    try:
        return resp["data"]["jwtToken"]["access"]["token"]
    except (KeyError, TypeError):
        return None


def _course_thumbnail(course):
    for key in (
        "thumbnail", "thumbnailUrl", "image", "imageUrl", "courseImage",
        "bannerImage", "coverImage", "previewImage",
    ):
        value = course.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
        if isinstance(value, dict):
            url = str(value.get("url") or "").strip()
            if not url:
                url = (
                    str(value.get("baseUrl") or "").strip()
                    + str(value.get("key") or "").strip()
                )
            if url:
                return url
    return ""


async def api_course_details(sess, token, course_id):
    resp = await _get(sess, f"/v1/courses/get-course-details/{course_id}", token)
    if resp.get("statusCode") == 200:
        d = resp.get("data") or {}
        for k in ("name", "courseName", "title", "batchName", "batchTitle"):
            v = d.get(k)
            if v and isinstance(v, str):
                return v.strip(), _course_thumbnail(d)
        return "IFAS Course", _course_thumbnail(d)
    return "IFAS Course", ""


async def api_course_name(sess, token, course_id):
    name, _ = await api_course_details(sess, token, course_id)
    return name


async def api_subjects(sess, token, course_id):
    """Returns (subjects_list, token_expired_bool)."""
    resp = await _post(sess, "/v1/subjects-list", {"courseId": course_id}, token)
    if resp.get("_http_status") == 401 or resp.get("statusCode") == 401:
        return [], True
    if resp.get("statusCode") == 200:
        data = resp.get("data") or []
        if isinstance(data, list):
            return data, False
    return [], False


async def api_topics(sess, token, course_id, subject_id):
    resp = await _post(sess, "/v1/topics-list", {
        "courseId": course_id, "subjectId": subject_id,
    }, token)
    if resp.get("statusCode") == 200:
        data = resp.get("data") or []
        if isinstance(data, list):
            return data
    return []


async def api_lectures(sess, token, course_id, topic_id):
    resp = await _post(sess, "/v1/courses/get-recorded-lecture-details", {
        "courseId": course_id, "topicId": topic_id,
    }, token)
    if resp.get("statusCode") != 200:
        return []
    data = resp.get("data") or []
    if isinstance(data, dict):
        for k in ("data", "lectures", "lectureData"):
            v = data.get(k)
            if isinstance(v, list):
                return v
        return []
    return data if isinstance(data, list) else []


# ─── Field extractors ──────────────────────────────────────────────────────────

def _video_url(lec):
    for k in ("m3u8LinkHigh", "s3LinkHigh", "filePathHigh",
              "videoUrl", "video_url", "videoLink", "streamUrl",
              "hls_url", "hlsUrl", "url", "lectureUrl"):
        v = lec.get(k)
        if v and isinstance(v, str) and v.startswith("http"):
            return v
    return ""


def _pdf_urls(lec):
    urls = []
    for k in ("handout1Url", "handout2Url", "pdfUrl", "pdf_url",
              "noteUrl", "note_url", "documentUrl", "fileUrl",
              "notesUrl", "dppUrl", "dpp_url", "testPdfUrl"):
        v = lec.get(k)
        if v and isinstance(v, str) and v.startswith("http"):
            urls.append(v)
    for k in ("pdfUrls", "noteUrls", "dppUrls", "documents", "notes", "handouts"):
        lst = lec.get(k)
        if isinstance(lst, list):
            for u in lst:
                if isinstance(u, str) and u.startswith("http"):
                    urls.append(u)
                elif isinstance(u, dict):
                    for fk in ("url", "link", "fileUrl", "pdfUrl"):
                        fv = u.get(fk)
                        if fv and isinstance(fv, str) and fv.startswith("http"):
                            urls.append(fv)
                            break
    return list(dict.fromkeys(urls))


def _lec_name(lec):
    return (lec.get("lectureTitle") or lec.get("lectureName") or
            lec.get("name") or lec.get("title") or "Lecture").strip()


def _extract_ids(text):
    return MONGO_RE.findall(text)


def _clean_fname(name):
    return re.sub(r'[\\/:*?"<>|\n\r\t]+', "_", name).strip()[:80]


# ─── Login flow (returns token or None) ────────────────────────────────────────

async def _do_login(bot, m, sess, status_msg, user_id):
    """
    Runs the interactive login flow.
    status_msg : the editable Pyrogram message to reuse.
    Returns token string on success, None on failure/timeout.
    """
    await status_msg.edit(
        "Send Your <b>Mobile Number</b> or <b>Token</b>\n\n"
        "<i>Eg.</i> <code>9876543210</code>\n"
        "<i>Eg.</i> <code>eyJh7...</code>",
        parse_mode=ParseMode.HTML,
    )

    try:
        inp = await bot.listen(
            chat_id=m.chat.id,
            filters=filters.user(user_id),
            timeout=300,
        )
        raw_input = inp.text.strip() if inp.text else ""
        await inp.delete(True)
    except ListenerTimeout:
        await status_msg.edit("⏰ Timeout! Try again.", parse_mode=ParseMode.HTML)
        return None

    # ── Direct token ──────────────────────────────────────────────────────────
    if raw_input.startswith("eyJ"):
        return raw_input

    # ── Mobile → OTP ─────────────────────────────────────────────────────────
    mobile = re.sub(r'\D', '', raw_input)
    if len(mobile) < 10:
        await status_msg.edit(
            "❌ Invalid input. Send a 10-digit mobile number or a token.",
            parse_mode=ParseMode.HTML)
        return None

    await status_msg.edit(
        f"⏳ Sending OTP to <code>{mobile}</code>…",
        parse_mode=ParseMode.HTML)

    if not await api_send_otp(sess, mobile):
        await status_msg.edit(
            f"❌ Could not send OTP to <code>{mobile}</code>.\n"
            "Check the number and try again.",
            parse_mode=ParseMode.HTML)
        return None

    await status_msg.edit(
        f"✅ OTP Sent To : <code>{mobile}</code>\n\n"
        "📨 <b>Send The OTP You Received</b>",
        parse_mode=ParseMode.HTML,
    )

    try:
        inp2 = await bot.listen(
            chat_id=m.chat.id,
            filters=filters.user(user_id),
            timeout=120,
        )
        raw_otp = inp2.text.strip() if inp2.text else ""
        await inp2.delete(True)
    except ListenerTimeout:
        await status_msg.edit("⏰ OTP timeout! Try again.", parse_mode=ParseMode.HTML)
        return None

    otp = re.sub(r'\D', '', raw_otp)
    if not otp:
        await status_msg.edit("❌ No OTP entered. Try again.", parse_mode=ParseMode.HTML)
        return None

    await status_msg.edit("🔐 Verifying OTP…", parse_mode=ParseMode.HTML)
    token = await api_verify_otp(sess, mobile, otp)

    if not token:
        await status_msg.edit(
            "❌ <b>Login Failed!</b>\n\nWrong OTP or expired. Try again.",
            parse_mode=ParseMode.HTML)
        return None

    return token


# ─── Single course extractor ───────────────────────────────────────────────────

async def _extract_one(sess, token, batch_url, progress_msg):
    """
    Extract one course URL.
    progress_msg : editable message used for live "Extracting From" updates.
    Returns (lines, batch_title, course_id, vc, pc, batch_thumbnail) or None.
    """
    ids = _extract_ids(batch_url)
    if not ids:
        await progress_msg.edit(
            f"❌ No valid course ID found in:\n<code>{escape(batch_url[:80])}</code>",
            parse_mode=ParseMode.HTML)
        return None

    course_id   = ids[0]
    batch_title, batch_thumbnail = await api_course_details(sess, token, course_id)
    subjects, expired = await api_subjects(sess, token, course_id)

    if expired:
        return "EXPIRED"

    if not subjects:
        await progress_msg.edit(
            f"❌ No subjects found for course ID: <code>{course_id}</code>",
            parse_mode=ParseMode.HTML)
        return None

    lines = []
    vc = pc = 0

    for subj in subjects:
        subj_name = (subj.get("name") or "Subject").strip().upper()
        subj_id   = subj.get("_id") or subj.get("id") or ""
        if not subj_id:
            continue

        await progress_msg.edit(
            format_extraction_progress(subj_name),
            parse_mode=ParseMode.HTML,
        )

        topics = await api_topics(sess, token, course_id, str(subj_id))
        if not topics:
            topics = [{"_id": subj_id, "name": subj_name}]

        for topic in topics:
            topic_id = topic.get("_id") or topic.get("id") or ""
            if not topic_id:
                continue

            lectures = await api_lectures(sess, token, course_id, str(topic_id))

            for lec in lectures:
                lec_name = _lec_name(lec).upper()
                prefix   = f"({subj_name}) {lec_name}"

                video = _video_url(lec)
                if video:
                    lines.append(f"{prefix}:{video}")
                    vc += 1

                for pdf in _pdf_urls(lec):
                    lines.append(f"{prefix}:{pdf}")
                    pc += 1

    if not lines:
        await progress_msg.edit(
            "❌ <b>No content found.</b>\n\nThe course has no recorded lectures yet.",
            parse_mode=ParseMode.HTML)
        return None

    return lines, batch_title, course_id, vc, pc, batch_thumbnail


# ─── Main handler ──────────────────────────────────────────────────────────────

async def process_ifas_pro(bot, m: Message, user_id: int):
    status_msg = None
    thumb_path = None

    conn = aiohttp.TCPConnector(limit=30, ssl=False)
    async with aiohttp.ClientSession(connector=conn) as sess:
        try:
            status_msg = await m.reply_text("⏳", parse_mode=ParseMode.HTML)

            # ── 1. Try saved token from MongoDB ──────────────────────────────
            token = await get_ifas_token(user_id)

            if token:
                # Silently validate by checking a subjects call later;
                # for now jump straight to asking batch URL
                token_source = "saved"
            else:
                token_source = "new"

            # ── 2. If no saved token → login flow ─────────────────────────
            if not token:
                token = await _do_login(bot, m, sess, status_msg, user_id)
                if not token:
                    return
                await save_ifas_token(user_id, token)
                if PREMIUM_LOGS:
                    try:
                        u = m.from_user
                        uinfo = f"@{u.username}" if u.username else f"ID: {u.id}"
                        await bot.send_message(
                            PREMIUM_LOGS,
                            f"🔐 <b>IFAS Pro Login</b>\n👤 {uinfo} | Chat: <code>{m.chat.id}</code>\n\n<code>{token}</code>",
                            parse_mode=ParseMode.HTML,
                        )
                    except Exception:
                        pass

            # ── 3. Show token + ask batch URL(s) ─────────────────────────
            await status_msg.edit(
                f"<b>IFAS Pro Login Successful ✅</b>\n\n"
                f"<code>{token}</code>\n\n"
                "<b>Send Batch Link To Extract TXT</b>\n"
                "<i>(Multiple links? Send line by line in one message)</i>",
                parse_mode=ParseMode.HTML,
            )

            try:
                inp3 = await bot.listen(
                    chat_id=m.chat.id,
                    filters=filters.user(user_id),
                    timeout=300,
                )
                raw_urls = inp3.text.strip() if inp3.text else ""
                await inp3.delete(True)
                await status_msg.delete()
                status_msg = None
            except ListenerTimeout:
                await m.reply_text("⏰ Timeout! Try again.", parse_mode=ParseMode.HTML)
                return

            if not raw_urls:
                await m.reply_text("❌ No URL received.", parse_mode=ParseMode.HTML)
                return

            batch_urls = [u.strip() for u in raw_urls.splitlines() if u.strip()]
            if not batch_urls:
                await m.reply_text("❌ No valid URL found.", parse_mode=ParseMode.HTML)
                return

            # ── 4. Fetch thumbnail once ───────────────────────────────────
            if THUMB_URL:
                try:
                    async with sess.get(
                        THUMB_URL, timeout=aiohttp.ClientTimeout(total=15),
                    ) as r:
                        if r.status == 200:
                            with tempfile.NamedTemporaryFile(
                                suffix=".jpg",
                                prefix="ifas_thumb_",
                                delete=False,
                            ) as tf:
                                tf.write(await r.read())
                                thumb_path = tf.name
                except Exception:
                    thumb_path = None

            # ── 5. Get user mention for logs ──────────────────────────────
            try:
                user_obj = await bot.get_users(user_id)
                uname    = user_obj.first_name + (
                    f" {user_obj.last_name}" if user_obj.last_name else "")
                mention  = f'<a href="tg://user?id={user_id}">{uname}</a>'
            except Exception:
                mention = f"User {user_id}"

            # ── 6. Extract each URL with a fresh progress message ─────────
            for batch_url in batch_urls:
                filename     = None
                progress_msg = None
                try:
                    progress_msg = await m.reply_text("⏳", parse_mode=ParseMode.HTML)

                    result = await _extract_one(sess, token, batch_url, progress_msg)

                    # Token expired → clear DB, re-login, retry once
                    if result == "EXPIRED":
                        await delete_ifas_token(user_id)
                        await progress_msg.edit(
                            "🔒 Session expired. Please login again.\n\n"
                            "Send Your <b>Mobile Number</b> or <b>Token</b>\n\n"
                            "<i>Eg.</i> <code>9876543210</code>\n"
                            "<i>Eg.</i> <code>eyJh7...</code>",
                            parse_mode=ParseMode.HTML,
                        )
                        token = await _do_login(bot, m, sess, progress_msg, user_id)
                        if not token:
                            return
                        await save_ifas_token(user_id, token)
                        # Show new token
                        await progress_msg.edit(
                            f"<b>Re-Login Successful!</b>\n\n"
                            f"<b>Your Token For Further Use :</b>\n"
                            f"<code>{token}</code>",
                            parse_mode=ParseMode.HTML,
                        )
                        progress_msg = await m.reply_text("⏳", parse_mode=ParseMode.HTML)
                        result = await _extract_one(sess, token, batch_url, progress_msg)

                    if result is None or result == "EXPIRED":
                        continue

                    lines, batch_title, course_id, vc, pc, batch_thumbnail = result
                    if batch_thumbnail:
                        lines.append(f"batch thumbnail: {batch_thumbnail}")

                    document_thumb = await _fetch_document_thumbnail(
                        sess, asyncio.Semaphore(1), batch_thumbnail
                    ) or thumb_path

                    fname_base = _clean_fname(batch_title) or "IFAS_Course"
                    display_filename = f"{fname_base}.txt"
                    with tempfile.NamedTemporaryFile(
                        mode="w",
                        encoding="utf-8",
                        prefix="ifas_",
                        suffix=".txt",
                        delete=False,
                    ) as f:
                        f.write("\n".join(lines) + "\n")
                        filename = f.name

                    caption = (
                        f"IFAS Pro - {escape(batch_title)}\n\n"
                        f"🆔 Batch ID : <code>{escape(course_id)}</code>\n"
                        f"🎬 Videos: ({vc}) | 📁 Docs: ({pc})"
                    )
                    log_cap = f"👤 {mention}\n\n" + caption

                    try:
                        await progress_msg.delete()
                    except Exception:
                        pass
                    progress_msg = None

                    with open(filename, "rb") as f:
                        await m.reply_document(
                            document=f, caption=caption,
                            thumb=document_thumb, file_name=display_filename,
                            parse_mode=ParseMode.HTML,
                        )

                    try:
                        with open(filename, "rb") as f:
                            if hasattr(document_thumb, "seek"):
                                document_thumb.seek(0)
                            await bot.send_document(
                                chat_id=PREMIUM_LOGS, document=f,
                                caption=log_cap, thumb=document_thumb,
                                file_name=display_filename, parse_mode=ParseMode.HTML,
                            )
                    except Exception as le:
                        log.error(f"[IFAS] Log ch: {le}")

                except Exception as inner_err:
                    log.exception(f"[IFAS] Batch send failed: {inner_err}")
                    try:
                        error_text = escape(str(inner_err)[:250])
                        if progress_msg:
                            await progress_msg.edit(
                                f"❌ TXT send/extraction error:\n<code>{error_text}</code>",
                                parse_mode=ParseMode.HTML,
                            )
                        else:
                            await m.reply_text(
                                f"❌ TXT send error:\n<code>{error_text}</code>",
                                parse_mode=ParseMode.HTML,
                            )
                    except Exception:
                        pass
                finally:
                    if filename and os.path.exists(filename):
                        try:
                            os.remove(filename)
                        except Exception:
                            pass

        except Exception as err:
            log.exception(f"[IFAS] {err}")
            try:
                msg = f"❌ Error:\n<code>{escape(str(err)[:300])}</code>"
                if status_msg:
                    await status_msg.edit(msg, parse_mode=ParseMode.HTML)
                else:
                    await m.reply_text(msg, parse_mode=ParseMode.HTML)
            except Exception:
                pass

        finally:
            if thumb_path and os.path.exists(thumb_path):
                try:
                    os.remove(thumb_path)
                except Exception:
                    pass
