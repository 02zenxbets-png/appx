"""
NPrep Pro — OTP Login + Full Course Extractor
==============================================
Flow:
  1. Check MongoDB for saved token  → skip login if found
  2. If no token / expired          → OTP login (phone_number + 4-digit otp)
  3. After login                    → save token to MongoDB, show token
  4. Fetch all subjects/courses     → traverse video chain per subject
  5. Output TXT file with all videos & PDFs

APK-confirmed fields (v3 API):
  - POST /auth/request-otp  { phone_number }
  - POST /auth/login        { phone_number, otp }  ← OTP is 4 digits
  - GET  /video/subjects    → subjects list (navigation: "app/video/{sid}/{cid}")
  - GET  /video/courses     → alternate courses list
  - GET  /video             → first video for subject_id / course_id params
  - Video URL fields: playbackUrl, playback_url, dashUrl, url, hls_url, hlsUrl
  - CloudFront DRM: cloudFrontPolicy, cloudFrontSignature, cloudFrontKeyPairId, licenseUrl
  - PDF fields: notes, pdf_url, pdfUrl, study_material, study_materials, document_url,
                material_url, note_url, resource_url, pdf_link, attachments, materials
"""

import logging
import os
import re
import time

import aiohttp
from pyrogram import filters
from pyrogram.enums import ParseMode
from pyrogram.types import Message

from Extractor import app
from Extractor.modules.progress import format_extraction_progress
from config import PREMIUM_LOGS, THUMB_URL
from Extractor.core.mongo.nprep_db import (
    save_nprep_token, get_nprep_token, delete_nprep_token,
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

BASE_URL = "https://api.nprep.in/v3"
MAX_CHAIN = 2000   # safety cap for next_video_id traversal

_HDR = {
    "Content-Type": "application/json",
    "Accept":        "application/json",
    "User-Agent":    "okhttp/4.9.1",
}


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
            if isinstance(data, dict):
                data["_http_status"] = r.status
            else:
                data = {"_data": data, "_http_status": r.status}
            return data
    except Exception as e:
        log.error(f"[NPREP] POST {path}: {e}")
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
            status = r.status
            data = await r.json(content_type=None)
            if isinstance(data, dict):
                data["_http_status"] = status
            elif isinstance(data, list):
                return {"_list": data, "_http_status": status}
            else:
                return {"_http_status": status}
            return data
    except Exception as e:
        log.error(f"[NPREP] GET {path}: {e}")
        return {}


# ─── API calls ─────────────────────────────────────────────────────────────────

async def api_request_otp(sess, phone):
    """POST /auth/request-otp → True on success."""
    resp = await _post(sess, "/auth/request-otp", {"phone_number": phone})
    status = resp.get("_http_status", 0)
    return status in (200, 201)


async def api_verify_otp(sess, phone, otp):
    """POST /auth/login → JWT token string or None."""
    resp = await _post(sess, "/auth/login", {"phone_number": phone, "otp": otp})
    if resp.get("_http_status") not in (200, 201):
        log.warning(f"[NPREP] Login failed: {resp}")
        return None

    # Top-level token fields
    for key in ("token", "access_token", "accessToken", "jwt", "auth_token", "authToken"):
        v = resp.get(key)
        if v and isinstance(v, str) and len(v) > 10:
            return v

    # Nested under data / user / result
    for wrapper in ("data", "user", "result", "response"):
        inner = resp.get(wrapper)
        if isinstance(inner, dict):
            for key in ("token", "access_token", "accessToken", "jwt", "auth_token", "authToken"):
                v = inner.get(key)
                if v and isinstance(v, str) and len(v) > 10:
                    return v

    log.warning(f"[NPREP] Token not found in login response: {list(resp.keys())}")
    return None


async def api_subjects(sess, token):
    """
    GET /video/subjects → list of subjects.
    Falls back to /video/courses if subjects is empty.
    Returns (subjects_list, token_expired).
    """
    resp = await _get(sess, "/video/subjects", token)
    if resp.get("_http_status") in (401, 403):
        return [], True

    subjects = _extract_list(resp)
    if subjects:
        return subjects, False

    # Fallback: /video/courses
    resp2 = await _get(sess, "/video/courses", token)
    if resp2.get("_http_status") in (401, 403):
        return [], True
    subjects2 = _extract_list(resp2)
    return subjects2, False


def _extract_list(resp):
    """Extract a list from various possible response shapes."""
    # Direct list wrapper
    if "_list" in resp:
        return resp["_list"]
    # Common wrapper keys
    for key in ("data", "subjects", "courses", "results", "items", "list",
                "content", "lectures", "chapters", "topics", "batches"):
        v = resp.get(key)
        if isinstance(v, list) and v:
            return v
    return []


async def api_first_video(sess, token, subject_id, course_id):
    """GET /video?subject_id=X&course_id=Y → first video dict."""
    resp = await _get(
        sess,
        f"/video?subject_id={subject_id}&course_id={course_id}",
        token,
    )
    if isinstance(resp, dict) and resp.get("_http_status") not in (401, 403, 404):
        return resp
    return {}


async def api_video_by_id(sess, token, subject_id, course_id, video_id):
    """GET /video?subject_id=X&course_id=Y&video_id=Z → video dict."""
    resp = await _get(
        sess,
        f"/video?subject_id={subject_id}&course_id={course_id}&video_id={video_id}",
        token,
    )
    if isinstance(resp, dict) and resp.get("_http_status") not in (401, 403, 404):
        return resp
    return {}


# ─── Field extractors ──────────────────────────────────────────────────────────

def _video_url(v):
    """
    Extract video URL from a video dict.
    Priority: playbackUrl (confirmed APK field) → hls/dash fields → url
    For DRM-protected streams, appends CloudFront cookie params as a suffix.
    """
    url = ""

    # Priority order — playbackUrl is confirmed from APK decompile
    for k in (
        "playbackUrl", "playback_url",
        "dashUrl",     "dash_url",     "mpd_url",    "mpdUrl",
        "hlsUrl",      "hls_url",
        "streamUrl",   "stream_url",
        "videoUrl",    "video_url",
        "url",
        "mediaUrl",    "media_url",
        "cloudfront_url", "cdn_url",
    ):
        val = v.get(k)
        if val and isinstance(val, str) and val.startswith("http"):
            url = val
            break

    if not url:
        return ""

    # Attach CloudFront signed-cookie params if present (needed for DRM streams)
    cf_policy    = v.get("cloudFrontPolicy")    or v.get("cloud_front_policy")    or ""
    cf_sig       = v.get("cloudFrontSignature") or v.get("cloud_front_signature") or ""
    cf_kp        = v.get("cloudFrontKeyPairId") or v.get("cloud_front_key_pair_id") or ""
    license_url  = v.get("licenseUrl")          or v.get("license_url")           or ""

    suffix_parts = []
    if cf_policy:  suffix_parts.append(f"CF-Policy={cf_policy}")
    if cf_sig:     suffix_parts.append(f"CF-Signature={cf_sig}")
    if cf_kp:      suffix_parts.append(f"CF-KeyPairId={cf_kp}")
    if license_url: suffix_parts.append(f"LicenseURL={license_url}")

    if suffix_parts:
        url = url + "|" + "|".join(suffix_parts)

    return url


def _pdf_urls(v):
    """
    Extract PDF/document URLs from a video/lecture dict.
    Checks all known field names used by NPrep API.
    """
    urls = []

    # Scalar string fields
    for k in (
        "notes", "note",
        "pdfUrl", "pdf_url", "pdf",
        "documentUrl", "document_url",
        "studyMaterial", "study_material",
        "materialUrl", "material_url",
        "noteUrl", "note_url",
        "resourceUrl", "resource_url",
        "pdfLink", "pdf_link",
        "fileUrl", "file_url",
        "downloadUrl", "download_url",
    ):
        val = v.get(k)
        if val and isinstance(val, str) and val.startswith("http"):
            urls.append(val)

    # List/array fields that may contain multiple PDFs
    for k in (
        "pdfs", "documents", "materials", "attachments",
        "study_materials", "studyMaterials",
        "resources", "files", "notes_list",
    ):
        lst = v.get(k)
        if isinstance(lst, list):
            for item in lst:
                if isinstance(item, str) and item.startswith("http"):
                    urls.append(item)
                elif isinstance(item, dict):
                    for fk in ("url", "pdf_url", "pdfUrl", "link", "file_url",
                               "fileUrl", "download_url", "downloadUrl"):
                        fv = item.get(fk)
                        if fv and isinstance(fv, str) and fv.startswith("http"):
                            urls.append(fv)
                            break

    return list(dict.fromkeys(urls))  # deduplicate preserving order


def _video_title(v):
    """Extract lecture/video title."""
    for k in ("title", "name", "lectureTitle", "lecture_title",
              "videoTitle", "video_title", "topic", "heading", "label"):
        val = v.get(k)
        if val and isinstance(val, str) and val.strip():
            return val.strip()
    return "Lecture"


def _subject_name(subj):
    """Extract subject/course name."""
    for k in ("title", "name", "subjectName", "subject_name",
              "subjectTitle", "subject_title", "courseName", "course_name",
              "heading", "label"):
        v = subj.get(k)
        if v and isinstance(v, str) and v.strip():
            return v.strip()
    return "Subject"


def _parse_navigation(subj):
    """
    Parse subject navigation to get (subject_id, course_id).
    Handles navigation strings like 'app/video/95/119'.
    Falls back to direct id fields.
    """
    nav = subj.get("navigation") or subj.get("nav") or subj.get("route") or ""
    m = re.search(r'video/(\d+)/(\d+)', str(nav))
    if m:
        return m.group(1), m.group(2)

    # Direct id fields
    sid = (subj.get("subject_id") or subj.get("subjectId") or
           subj.get("id") or subj.get("_id") or subj.get("courseId") or
           subj.get("course_id"))
    cid = (subj.get("course_id") or subj.get("courseId") or
           subj.get("batchId") or subj.get("batch_id"))

    if sid and cid and str(sid) != str(cid):
        return str(sid), str(cid)
    if sid:
        return str(sid), str(sid)

    return None, None


def _clean_fname(name):
    return re.sub(r'[\\/:*?"<>|\n\r\t]+', "_", name).strip()[:80]


# ─── Login flow ────────────────────────────────────────────────────────────────

async def _do_login(bot, m, sess, status_msg, user_id):
    await status_msg.edit(
        "📱 <b>NPrep Pro Login</b>\n\n"
        "Send Your <b>Mobile Number</b> or <b>Token</b>\n\n"
        "<i>Eg.</i> <code>9876543210</code>\n"
        "<i>Eg.</i> <code>eyJh...</code>",
        parse_mode=ParseMode.HTML,
    )

    try:
        inp = await bot.listen(
            chat_id=m.chat.id,
            filters=filters.user(user_id),
            timeout=300,
        )
        raw = inp.text.strip() if inp.text else ""
        await inp.delete(True)
    except ListenerTimeout:
        await status_msg.edit("⏰ Timeout! Try again.", parse_mode=ParseMode.HTML)
        return None

    # Direct token
    if raw.startswith("eyJ"):
        return raw

    phone = re.sub(r'\D', '', raw)
    if len(phone) < 10:
        await status_msg.edit(
            "❌ Invalid input. Send a 10-digit mobile number or JWT token.",
            parse_mode=ParseMode.HTML)
        return None

    await status_msg.edit(
        f"⏳ Sending OTP to <code>{phone}</code>…",
        parse_mode=ParseMode.HTML)

    if not await api_request_otp(sess, phone):
        await status_msg.edit(
            f"❌ Could not send OTP to <code>{phone}</code>.\n"
            "Check the number and try again.",
            parse_mode=ParseMode.HTML)
        return None

    await status_msg.edit(
        f"✅ OTP Sent To : <code>{phone}</code>\n\n"
        "📨 <b>Send The 4-Digit OTP You Received</b>",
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

    if len(otp) != 4:
        await status_msg.edit(
            f"❌ OTP must be exactly 4 digits. You entered: <code>{otp}</code>\n"
            "Try again.",
            parse_mode=ParseMode.HTML)
        return None

    await status_msg.edit("🔐 Verifying OTP…", parse_mode=ParseMode.HTML)
    token = await api_verify_otp(sess, phone, otp)

    if not token:
        await status_msg.edit(
            "❌ <b>Login Failed!</b>\n\nWrong OTP or expired. Try again.",
            parse_mode=ParseMode.HTML)
        return None

    return token


# ─── Core extractor ────────────────────────────────────────────────────────────

async def _extract_all(sess, token, progress_msg):
    """
    Fetch all subjects → for each subject traverse video chain.
    Returns (lines, vc, pc) or "EXPIRED" or None.
    """
    subjects, expired = await api_subjects(sess, token)
    if expired:
        return "EXPIRED"

    if not subjects:
        await progress_msg.edit(
            "❌ No subjects found for this account.\n"
            "Make sure the account has an active subscription.",
            parse_mode=ParseMode.HTML)
        return None

    lines = []
    vc = pc = 0

    for subj in subjects:
        subj_name = _subject_name(subj).upper()
        subject_id, course_id = _parse_navigation(subj)

        if not subject_id or not course_id:
            log.warning(f"[NPREP] Cannot parse IDs from subject: {subj}")
            continue

        await progress_msg.edit(
            format_extraction_progress(subj_name),
            parse_mode=ParseMode.HTML,
        )

        # Get first video
        first_vid = await api_first_video(sess, token, subject_id, course_id)
        if not first_vid:
            log.warning(f"[NPREP] No first video for {subj_name} ({subject_id}/{course_id})")
            continue

        # Traverse linked-list chain via next_video_id
        visited = set()
        current = first_vid
        count = 0

        while current and count < MAX_CHAIN:
            vid_id = (current.get("id") or current.get("video_id") or
                      current.get("_id") or current.get("videoId") or "")
            if vid_id and str(vid_id) in visited:
                break
            if vid_id:
                visited.add(str(vid_id))

            title  = _video_title(current)
            prefix = f"({subj_name}) {title}"

            vurl = _video_url(current)
            if vurl:
                lines.append(f"{prefix}:{vurl}")
                vc += 1
            else:
                # Log missing URL for debugging (first 3 per subject)
                if count < 3:
                    keys = [k for k in current.keys() if not k.startswith("_")]
                    log.warning(f"[NPREP] No video URL in keys: {keys}")

            for purl in _pdf_urls(current):
                lines.append(f"{prefix} [PDF]:{purl}")
                pc += 1

            # Try multiple next-video field names
            next_id = (current.get("next_video_id") or
                       current.get("nextVideoId") or
                       current.get("next_id") or
                       current.get("nextId"))
            if not next_id:
                break

            current = await api_video_by_id(sess, token, subject_id, course_id, next_id)
            count += 1

    if not lines:
        await progress_msg.edit(
            "❌ <b>No content found.</b>\n\n"
            "The account may not have any recorded lectures.",
            parse_mode=ParseMode.HTML)
        return None

    return lines, vc, pc


# ─── Main handler ──────────────────────────────────────────────────────────────

async def process_nprep_pro(bot, m: Message, user_id: int):
    status_msg = None
    thumb_path = None
    filename   = None

    conn = aiohttp.TCPConnector(limit=30, ssl=False)
    async with aiohttp.ClientSession(connector=conn) as sess:
        try:
            status_msg = await m.reply_text("⏳", parse_mode=ParseMode.HTML)

            # ── 1. Saved token ────────────────────────────────────────────
            token = await get_nprep_token(user_id)
            if not token:
                token = await _do_login(bot, m, sess, status_msg, user_id)
                if not token:
                    return
                await save_nprep_token(user_id, token)
                if PREMIUM_LOGS:
                    try:
                        u = m.from_user
                        uinfo = f"@{u.username}" if u.username else f"ID: {u.id}"
                        await bot.send_message(
                            PREMIUM_LOGS,
                            f"🔐 <b>NPrep Pro Login</b>\n"
                            f"👤 {uinfo} | Chat: <code>{m.chat.id}</code>\n\n"
                            f"<code>{token}</code>",
                            parse_mode=ParseMode.HTML,
                        )
                    except Exception:
                        pass

            # ── 2. Show token ─────────────────────────────────────────────
            await status_msg.edit(
                f"<b>NPrep Pro Login Successful ✅</b>\n\n"
                f"<code>{token}</code>\n\n"
                f"{format_extraction_progress('All content', 'Please wait')}",
                parse_mode=ParseMode.HTML,
            )

            # ── 3. Fetch thumbnail ────────────────────────────────────────
            if THUMB_URL:
                try:
                    async with sess.get(
                        THUMB_URL, timeout=aiohttp.ClientTimeout(total=15),
                    ) as r:
                        if r.status == 200:
                            thumb_path = f"nprep_thumb_{int(time.time())}.jpg"
                            with open(thumb_path, "wb") as tf:
                                tf.write(await r.read())
                except Exception:
                    thumb_path = None

            # ── 4. User mention for logs ──────────────────────────────────
            try:
                user_obj = await bot.get_users(user_id)
                uname    = user_obj.first_name + (
                    f" {user_obj.last_name}" if user_obj.last_name else "")
                mention  = f'<a href="tg://user?id={user_id}">{uname}</a>'
            except Exception:
                mention = f"User {user_id}"

            # ── 5. Extract ────────────────────────────────────────────────
            progress_msg = await m.reply_text(
                "⏳ Fetching subjects…", parse_mode=ParseMode.HTML)

            result = await _extract_all(sess, token, progress_msg)

            # Token expired → clear + re-login + retry once
            if result == "EXPIRED":
                await delete_nprep_token(user_id)
                await progress_msg.edit(
                    "🔒 Session expired. Please login again.\n\n"
                    "📱 Send Your <b>Mobile Number</b> or <b>Token</b>",
                    parse_mode=ParseMode.HTML,
                )
                token = await _do_login(bot, m, sess, progress_msg, user_id)
                if not token:
                    return
                await save_nprep_token(user_id, token)
                progress_msg = await m.reply_text(
                    format_extraction_progress("Retrying after session renewal"),
                    parse_mode=ParseMode.HTML,
                )
                result = await _extract_all(sess, token, progress_msg)

            if result is None or result == "EXPIRED":
                return

            lines, vc, pc = result

            filename = f"NPrep_Pro_{int(time.time())}.txt"
            with open(filename, "w", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")

            caption = (
                f"NPrep Pro\n\n"
                f"🎬 Videos: ({vc}) | 📁 Docs: ({pc})"
            )
            log_cap = f"👤 {mention}\n\n" + caption

            await progress_msg.delete()
            await status_msg.delete()

            with open(filename, "rb") as f:
                await m.reply_document(
                    document=f, caption=caption,
                    thumb=thumb_path, file_name=filename,
                    parse_mode=ParseMode.HTML,
                )

            try:
                with open(filename, "rb") as f:
                    await bot.send_document(
                        chat_id=PREMIUM_LOGS, document=f,
                        caption=log_cap, thumb=thumb_path,
                        file_name=filename, parse_mode=ParseMode.HTML,
                    )
            except Exception as le:
                log.error(f"[NPREP] Log ch: {le}")

        except Exception as err:
            log.exception(f"[NPREP] {err}")
            try:
                msg = f"❌ Error:\n<code>{str(err)[:300]}</code>"
                if status_msg:
                    await status_msg.edit(msg, parse_mode=ParseMode.HTML)
                else:
                    await m.reply_text(msg, parse_mode=ParseMode.HTML)
            except Exception:
                pass

        finally:
            for path in (filename, thumb_path):
                if path and os.path.exists(path):
                    try:
                        os.remove(path)
                    except Exception:
                        pass
