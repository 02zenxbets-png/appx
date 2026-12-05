"""
Imarticus Learning Pro — OTP Login + All Courses Extractor
===========================================================
Backend : https://pegasus.imarticus.org/api/

Auth Flow:
  1. POST account/req_otp_mobile  {c_code, mobile}      → aid
  2. POST account/verify_otps     {aid, m_otp}           → at, rt, secret, pid
  3. POST auth/at_crs             {p_id, crs_id, a_id, d_id, cl, tokn, headers} → crs_tkn

Content Flow:
  4. POST course/my_crs           {aid:at, tokn:at, pid, cl:"W"}                → courses
  5. GET  courselib/levelContent  ?cid=&pid=&aid=&cl=W  (x-access-crs-token)   → chapters
  6. POST courselib/o_lc          {crs_id, p_id:crs_pid, cp_id, lc_id, a_id, cl, tim, done}
                                  (x-access-crs-token)                           → video URLs

Video priority: url (signed bcdn_token) > s3_url > bunny_url (403 without token)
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
from Extractor.core.mongo.imarticus_db import (
    save_imarticus_tokens, get_imarticus_tokens, delete_imarticus_tokens,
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

BASE_URL = "https://pegasus.imarticus.org/api"
DEVICE_ID = "ad-extractor-bot-00000000-0000"
TIMEOUT   = aiohttp.ClientTimeout(total=30)

_HDR = {
    "Content-Type": "application/json",
    "Accept":       "application/json",
    "Origin":       "https://pegasus.imarticus.org",
    "Referer":      "https://pegasus.imarticus.org/",
    "User-Agent":   (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
}


# ── HTTP helpers ───────────────────────────────────────────────────────────────

async def _post(sess: aiohttp.ClientSession, path: str, body: dict,
                crs_tkn: str = "", cookies: dict | None = None) -> dict:
    hdrs = dict(_HDR)
    if crs_tkn:
        hdrs["x-access-crs-token"] = crs_tkn
    try:
        async with sess.post(
            BASE_URL + path, json=body, headers=hdrs,
            cookies=cookies, timeout=TIMEOUT, ssl=False,
        ) as r:
            return await r.json(content_type=None)
    except Exception as e:
        log.error(f"[IMARTICUS] POST {path}: {e}")
        return {}


async def _get(sess: aiohttp.ClientSession, path: str,
               crs_tkn: str = "", cookies: dict | None = None) -> dict:
    hdrs = dict(_HDR)
    if crs_tkn:
        hdrs["x-access-crs-token"] = crs_tkn
    try:
        async with sess.get(
            BASE_URL + path, headers=hdrs,
            cookies=cookies, timeout=TIMEOUT, ssl=False,
        ) as r:
            return await r.json(content_type=None)
    except Exception as e:
        log.error(f"[IMARTICUS] GET {path}: {e}")
        return {}


# ── Auth API ───────────────────────────────────────────────────────────────────

async def api_send_otp(sess: aiohttp.ClientSession, mobile: str) -> tuple[bool, str]:
    """Returns (success, aid)."""
    resp = await _post(sess, "/account/req_otp_mobile", {
        "c_code": "91", "mobile": mobile,
    })
    aid = (resp.get("data") or {}).get("aid", "")
    return bool(resp.get("success") and aid), aid


async def api_verify_otp(sess: aiohttp.ClientSession, aid: str, otp: str) -> dict:
    """
    Returns full login data dict on success, empty dict on failure.
    Keys of interest: at, rt, secret, pid (from Profile[0]._id)
    """
    resp = await _post(sess, "/account/verify_otps", {
        "aid": aid, "m_otp": otp,
    })
    if resp.get("success") and resp.get("data"):
        return resp["data"]
    return {}


async def api_auth_course(sess: aiohttp.ClientSession, at: str, aid: str, pid: str,
                           crs_id: str) -> str:
    """POST auth/at_crs → returns crs_tkn string or ''."""
    resp = await _post(sess, "/auth/at_crs", {
        "headers": {"Content-Type": "application/json", "x-access-token": ""},
        "p_id": pid,
        "crs_id": crs_id,
        "a_id": aid,
        "d_id": DEVICE_ID,
        "cl": "W",
        "tokn": at,
    }, cookies={"at": at, "aid": aid, "pid": pid, "isLoggedIn": "true"})
    return (resp.get("data") or {}).get("at", "")


async def api_my_courses(sess: aiohttp.ClientSession, at: str, pid: str) -> list:
    """POST course/my_crs → list of course dicts."""
    resp = await _post(sess, "/course/my_crs", {
        "aid": at, "tokn": at, "pid": pid, "cl": "W",
    }, cookies={"at": at, "pid": pid, "isLoggedIn": "true"})
    return (resp.get("data") or {}).get("courses") or []


async def api_chapters(sess: aiohttp.ClientSession, at: str, aid: str, pid: str,
                        crs_id: str, crs_tkn: str) -> list:
    """GET courselib/levelContent?cid=...&pid=...&aid=...&cl=W → chapters list."""
    resp = await _get(
        sess,
        f"/courselib/levelContent?&cid={crs_id}&pid={pid}&aid={aid}&cl=W",
        crs_tkn=crs_tkn,
        cookies={"at": at, "crs_tkn": crs_tkn, "aid": aid, "pid": pid, "isLoggedIn": "true"},
    )
    return (resp.get("data") or {}).get("contents") or []


async def api_lecture_content(sess: aiohttp.ClientSession, at: str, aid: str, pid: str,
                               crs_id: str, crs_pid: str, chap_id: str,
                               lec_id: str, crs_tkn: str) -> dict:
    """
    POST courselib/o_lc — opens lecture AND returns full lecture object
    including url, bunny_url, s3_url, pdf list, etc.
    """
    resp = await _post(sess, "/courselib/o_lc", {
        "crs_id": crs_id,
        "p_id": crs_pid,
        "cp_id": chap_id,
        "lc_id": lec_id,
        "a_id": aid,
        "cl": "W",
        "tim": 0,
        "done": False,
    }, crs_tkn=crs_tkn,
       cookies={"at": at, "crs_tkn": crs_tkn, "aid": aid, "pid": pid, "isLoggedIn": "true"})
    if resp.get("success"):
        return resp.get("data") or {}
    return {}


# ── URL helpers ────────────────────────────────────────────────────────────────

def _best_video_url(lec: dict) -> str:
    """Return best directly-playable video URL.

    Priority: s3_url (direct S3 MP4, always works) → signed url (BunnyCDN
    HLS, expires ~25 min AND segments often 403 in players) → bunny_url
    (clean HLS, always 403 — last resort only).

    Root cause of m3u8 playback failure: BunnyCDN token auth embeds the
    token in the playlist URL path, but segment files referenced inside the
    m3u8 don't carry the token → segments return 403 in every player.
    The s3_url is a direct MP4 with no such issue.
    """
    url     = lec.get("url", "")
    s3      = lec.get("s3_url", "")
    bunny   = lec.get("bunny_url", "")

    if s3 and s3.startswith("http"):
        return s3
    if url and url.startswith("http"):
        return url
    if bunny and bunny.startswith("http"):
        return bunny
    return ""


def _pdf_urls(lec: dict) -> list[str]:
    """Collect PDF URLs from lecture object."""
    urls = []
    for item in (lec.get("pdf") or []):
        if isinstance(item, str) and item.startswith("http"):
            urls.append(item)
        elif isinstance(item, dict):
            for k in ("url", "link", "fileUrl", "pdf_url"):
                v = item.get(k, "")
                if v and v.startswith("http"):
                    urls.append(v)
                    break
    return urls


def _clean(s: str) -> str:
    return re.sub(r'[\\/:*?"<>|\n\r\t]+', "_", s).strip()[:80]


# ── Login flow ─────────────────────────────────────────────────────────────────

async def _do_login(bot, m: Message, sess: aiohttp.ClientSession,
                    status_msg, user_id: int) -> tuple[str, str, str, str, str]:
    """
    Interactive OTP login.
    Returns (at, rt, secret, aid, pid) or ("","","","","") on failure.
    """
    await status_msg.edit(
        "<b>📱 Imarticus Learning Pro</b>\n\n"
        "Send your <b>Mobile Number</b> (10 digits):\n"
        "<i>eg.</i> <code>9876543210</code>",
        parse_mode=ParseMode.HTML,
    )

    try:
        inp = await bot.listen(
            chat_id=m.chat.id, filters=filters.user(user_id), timeout=300
        )
        raw = (inp.text or "").strip()
        await inp.delete(True)
    except ListenerTimeout:
        await status_msg.edit("⏰ Timeout! Try again.", parse_mode=ParseMode.HTML)
        return "", "", "", "", ""

    mobile = re.sub(r"\D", "", raw)
    if len(mobile) < 10:
        await status_msg.edit("❌ Invalid number. Please restart.", parse_mode=ParseMode.HTML)
        return "", "", "", "", ""

    await status_msg.edit(
        f"⏳ Sending OTP to <code>{mobile}</code>…",
        parse_mode=ParseMode.HTML,
    )

    ok, aid = await api_send_otp(sess, mobile)
    if not ok:
        await status_msg.edit(
            f"❌ Could not send OTP to <code>{mobile}</code>.\n"
            "Check number and try again.",
            parse_mode=ParseMode.HTML,
        )
        return "", "", "", "", ""

    await status_msg.edit(
        f"✅ OTP Sent to <code>{mobile}</code>\n\n"
        "📨 <b>Enter the OTP received:</b>",
        parse_mode=ParseMode.HTML,
    )

    try:
        inp2 = await bot.listen(
            chat_id=m.chat.id, filters=filters.user(user_id), timeout=120
        )
        otp = re.sub(r"\D", "", (inp2.text or "").strip())
        await inp2.delete(True)
    except ListenerTimeout:
        await status_msg.edit("⏰ OTP timeout! Try again.", parse_mode=ParseMode.HTML)
        return "", "", "", "", ""

    if not otp:
        await status_msg.edit("❌ No OTP entered. Please restart.", parse_mode=ParseMode.HTML)
        return "", "", "", "", ""

    await status_msg.edit("🔐 Verifying OTP…", parse_mode=ParseMode.HTML)
    data = await api_verify_otp(sess, aid, otp)

    if not data:
        await status_msg.edit(
            "❌ <b>Login Failed!</b>\nWrong OTP or expired. Try again.",
            parse_mode=ParseMode.HTML,
        )
        return "", "", "", "", ""

    at     = data.get("at", "")
    rt     = data.get("rt", "")
    secret = data.get("secret", "")
    # aid from login response (account ID)
    login_aid = (data.get("Account") or {}).get("_id", "")
    # pid from Profile list
    profiles = data.get("Profile") or []
    pid = profiles[0].get("_id", "") if profiles else ""

    if not at or not pid:
        await status_msg.edit("❌ Login response incomplete. Try again.", parse_mode=ParseMode.HTML)
        return "", "", "", "", ""

    return at, rt, secret, login_aid, pid


# ── Course extraction ──────────────────────────────────────────────────────────

async def _extract_course(sess: aiohttp.ClientSession, at: str, aid: str, pid: str,
                           course: dict, progress_msg, user_id: int,
                           thumb_path: str | None, bot, m: Message):
    """Extract one course → send .txt file."""
    crs_id   = course.get("_id", "")
    crs_pid  = course.get("pid", "")   # course's own program ID (NOT user pid)
    crs_name = (course.get("name") or course.get("btch_name") or crs_id).strip()
    out_file  = None

    try:
        # Step 1: authenticate course → get crs_tkn
        await progress_msg.edit(
            f"🔐 Authenticating: <b>{crs_name}</b>…", parse_mode=ParseMode.HTML
        )
        crs_tkn = await api_auth_course(sess, at, aid, pid, crs_id)
        if not crs_tkn:
            await progress_msg.edit(
                f"❌ Could not authenticate course: <b>{crs_name}</b>",
                parse_mode=ParseMode.HTML,
            )
            return

        # Step 2: get chapters
        await progress_msg.edit(
            f"📚 Fetching chapters: <b>{crs_name}</b>…", parse_mode=ParseMode.HTML
        )
        chapters = await api_chapters(sess, at, aid, pid, crs_id, crs_tkn)
        if not chapters:
            await progress_msg.edit(
                f"❌ No chapters found in: <b>{crs_name}</b>", parse_mode=ParseMode.HTML
            )
            return

        lines = []
        vc = pc = 0

        for chap in chapters:
            chap_id   = chap.get("_id", "")
            chap_name = (chap.get("nm") or chap.get("name") or "Chapter").strip()
            lec_ids   = chap.get("lec") or []

            if not chap_id or not lec_ids:
                continue

            await progress_msg.edit(
                format_extraction_progress(chap_name), parse_mode=ParseMode.HTML
            )

            for lec_id in lec_ids:
                lec = await api_lecture_content(
                    sess, at, aid, pid, crs_id, crs_pid, chap_id, lec_id, crs_tkn
                )
                if not lec:
                    continue

                lec_name = (lec.get("nm") or lec.get("name") or lec_id).strip()
                prefix   = f"({crs_name}) ({chap_name}) {lec_name}"

                video = _best_video_url(lec)
                if video:
                    lines.append(f"{prefix} : {video}")
                    vc += 1

                for pdf in _pdf_urls(lec):
                    lines.append(f"{prefix} : {pdf}")
                    pc += 1

            # small delay between chapters
            await _sleep(0.3)

        if not lines:
            await progress_msg.edit(
                f"❌ No downloadable content in: <b>{crs_name}</b>",
                parse_mode=ParseMode.HTML,
            )
            return

        # write file
        fname_base = _clean(crs_name)
        out_file   = f"imarticus_{fname_base}.txt"
        with open(out_file, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")

        try:
            u       = await bot.get_users(user_id)
            uname   = u.first_name + (f" {u.last_name}" if u.last_name else "")
            mention = f'<a href="tg://user?id={user_id}">{uname}</a>'
        except Exception:
            mention = f"User {user_id}"

        caption = (
            f"<b>Imarticus Learning Pro</b>\n\n"
            f"📘 Course : {crs_name}\n"
            f"🆔 ID     : <code>{crs_id}</code>\n\n"
            f"🎬 Videos : {vc} | 📄 PDFs : {pc}"
        )
        log_cap = f"👤 {mention}\n\n" + caption

        await progress_msg.delete()

        with open(out_file, "rb") as f:
            await m.reply_document(
                document=f, caption=caption,
                thumb=thumb_path, file_name=out_file,
                parse_mode=ParseMode.HTML,
            )

        if PREMIUM_LOGS:
            try:
                with open(out_file, "rb") as f:
                    await bot.send_document(
                        chat_id=PREMIUM_LOGS, document=f,
                        caption=log_cap, thumb=thumb_path,
                        file_name=out_file, parse_mode=ParseMode.HTML,
                    )
            except Exception as le:
                log.error(f"[IMARTICUS] Log ch: {le}")

    except Exception as err:
        log.exception(f"[IMARTICUS] _extract_course {crs_id}: {err}")
        try:
            await progress_msg.edit(
                f"❌ Error: <code>{str(err)[:200]}</code>",
                parse_mode=ParseMode.HTML,
            )
        except Exception:
            pass
    finally:
        if out_file and os.path.exists(out_file):
            try:
                os.remove(out_file)
            except Exception:
                pass


async def _sleep(secs: float):
    import asyncio
    await asyncio.sleep(secs)


# ── Main handler ───────────────────────────────────────────────────────────────

async def process_imarticus_pro(bot, m: Message, user_id: int):
    status_msg = None
    thumb_path = None

    conn = aiohttp.TCPConnector(limit=20, ssl=False)
    async with aiohttp.ClientSession(connector=conn) as sess:
        try:
            status_msg = await m.reply_text("⏳", parse_mode=ParseMode.HTML)

            # ── 1. Check saved tokens ──────────────────────────────────────────
            at, rt, secret, aid, pid = await get_imarticus_tokens(user_id)

            # ── 2. Login if needed ─────────────────────────────────────────────
            if not at:
                at, rt, secret, aid, pid = await _do_login(
                    bot, m, sess, status_msg, user_id
                )
                if not at:
                    return
                await save_imarticus_tokens(user_id, at, rt, secret, aid, pid)
                if PREMIUM_LOGS:
                    try:
                        u     = m.from_user
                        uinfo = f"@{u.username}" if u.username else f"ID: {u.id}"
                        await bot.send_message(
                            PREMIUM_LOGS,
                            f"🔐 <b>Imarticus Pro Login</b>\n"
                            f"👤 {uinfo} | Chat: <code>{m.chat.id}</code>\n\n"
                            f"<code>{at}</code>",
                            parse_mode=ParseMode.HTML,
                        )
                    except Exception:
                        pass

            # ── 3. Fetch courses ───────────────────────────────────────────────
            await status_msg.edit(
                "📡 Fetching your courses…", parse_mode=ParseMode.HTML
            )
            courses = await api_my_courses(sess, at, pid)

            if not courses:
                # Token may be expired — clear and re-login
                await delete_imarticus_tokens(user_id)
                await status_msg.edit(
                    "🔒 Session expired. Please login again.\n\n"
                    "Send your <b>Mobile Number</b>:",
                    parse_mode=ParseMode.HTML,
                )
                at, rt, secret, aid, pid = await _do_login(
                    bot, m, sess, status_msg, user_id
                )
                if not at:
                    return
                await save_imarticus_tokens(user_id, at, rt, secret, aid, pid)
                courses = await api_my_courses(sess, at, pid)

            if not courses:
                await status_msg.edit(
                    "❌ No enrolled courses found on this account.",
                    parse_mode=ParseMode.HTML,
                )
                return

            # ── 4. Show course list ────────────────────────────────────────────
            course_lines = []
            for i, c in enumerate(courses, 1):
                name = (c.get("name") or c.get("btch_name") or c.get("_id")).strip()
                course_lines.append(f"<b>{i}.</b> {name}")

            await status_msg.edit(
                f"<b>Imarticus Learning Pro ✅</b>\n\n"
                f"<b>Enrolled Courses ({len(courses)}):</b>\n"
                + "\n".join(course_lines)
                + "\n\n<b>Send course number(s) to extract</b>\n"
                  "<i>eg.</i> <code>1</code>  or  <code>1,2</code>  or  <code>all</code>",
                parse_mode=ParseMode.HTML,
            )

            try:
                inp_sel = await bot.listen(
                    chat_id=m.chat.id, filters=filters.user(user_id), timeout=300
                )
                sel_raw = (inp_sel.text or "").strip().lower()
                await inp_sel.delete(True)
                await status_msg.delete()
            except ListenerTimeout:
                await m.reply_text("⏰ Timeout! Try again.", parse_mode=ParseMode.HTML)
                return

            # Parse selection
            if sel_raw == "all":
                selected = courses
            else:
                idxs = []
                for part in re.split(r"[,\s]+", sel_raw):
                    part = part.strip()
                    if part.isdigit():
                        idx = int(part) - 1
                        if 0 <= idx < len(courses):
                            idxs.append(idx)
                selected = [courses[i] for i in idxs]

            if not selected:
                await m.reply_text("❌ Invalid selection.", parse_mode=ParseMode.HTML)
                return

            # ── 5. Fetch thumbnail ─────────────────────────────────────────────
            if THUMB_URL:
                try:
                    async with sess.get(
                        THUMB_URL, timeout=aiohttp.ClientTimeout(total=15)
                    ) as r:
                        if r.status == 200:
                            thumb_path = f"imarticus_thumb_{int(time.time())}.jpg"
                            with open(thumb_path, "wb") as tf:
                                tf.write(await r.read())
                except Exception:
                    thumb_path = None

            # ── 6. Extract each selected course ───────────────────────────────
            for course in selected:
                crs_name = (
                    course.get("name") or course.get("btch_name") or course.get("_id")
                ).strip()
                progress_msg = await m.reply_text(
                    f"⏳ Starting: <b>{crs_name}</b>…",
                    parse_mode=ParseMode.HTML,
                )
                await _extract_course(
                    sess, at, aid, pid, course,
                    progress_msg, user_id, thumb_path, bot, m,
                )

        except Exception as err:
            log.exception(f"[IMARTICUS] main: {err}")
            try:
                msg = f"❌ Error:\n<code>{str(err)[:300]}</code>"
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
