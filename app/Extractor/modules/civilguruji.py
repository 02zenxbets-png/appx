"""
Civil Guruji Pro — Email Login + All Batches Extractor
=======================================================
Backend : https://civilguruji.com/api

Key discoveries:
  • Auth header  : x-access-token: <jwt>   (NOT Authorization: Bearer)
  • Login        : POST /user/verify/google {email} → JWT  (no OTP / no Google needed)
  • Public list  : GET  /course/all                        (349 courses, no auth)
  • Content      : GET  /course/course-details/{courseId}  (x-access-token required)
  • Structure    : courseDetail.courseContents[].courseContentName
                   courseDetail.courseContents[].courseSubContents[].videoUrl   (iframe)
                   courseDetail.courseContents[].courseSubContents[].attachments[].data
  • Video CDN    : iframe.mediadelivery.net/embed/{lib}/{vid}
                   → fetch embed page → extract https://vz-*.b-cdn.net/{vid}/playlist.m3u8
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
from Extractor.core.mongo.civilguruji_db import (
    save_cg_token, get_cg_token, delete_cg_token,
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

BASE_URL = "https://civilguruji.com/api"
TIMEOUT  = aiohttp.ClientTimeout(total=30)
MAX_SHOW = 50

_BASE_HDR = {
    "Content-Type": "application/json",
    "Accept":       "application/json",
    "Origin":       "https://civilguruji.com",
    "Referer":      "https://civilguruji.com/",
    "User-Agent":   (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
}


# ── HTTP helpers ──────────────────────────────────────────────────────────────

def _auth_hdr(token: str = "") -> dict:
    h = dict(_BASE_HDR)
    if token:
        h["x-access-token"] = token
    return h


async def _post(sess: aiohttp.ClientSession, path: str, body: dict,
                token: str = "") -> dict:
    try:
        async with sess.post(
            BASE_URL + path, json=body,
            headers=_auth_hdr(token), timeout=TIMEOUT, ssl=False
        ) as r:
            return await r.json(content_type=None)
    except Exception as e:
        log.error(f"[CG] POST {path}: {e}")
        return {}


async def _get(sess: aiohttp.ClientSession, path: str, token: str = "",
               base: str = BASE_URL) -> dict | list:
    try:
        async with sess.get(
            base + path, headers=_auth_hdr(token),
            timeout=TIMEOUT, ssl=False
        ) as r:
            return await r.json(content_type=None)
    except Exception as e:
        log.error(f"[CG] GET {path}: {e}")
        return {}


# ── Auth API ──────────────────────────────────────────────────────────────────

async def api_google_login(sess: aiohttp.ClientSession, email: str) -> tuple[str, str]:
    """
    POST /user/verify/google {email}
    Returns (jwt_token, user_id) or ("", "")
    — No real Google OAuth needed, just the email address.
    """
    resp = await _post(sess, "/user/verify/google", {"email": email})
    users = resp.get("userData") or []
    if not users:
        return "", ""
    user = users[0] if isinstance(users, list) else users
    # Active login token
    tokens = user.get("loginTokens") or []
    jwt = ""
    for lt in reversed(tokens):                # last one is usually active
        if lt.get("isActive") or lt.get("token"):
            jwt = lt.get("token", "")
            break
    if not jwt and tokens:
        jwt = tokens[-1].get("token", "")
    uid = user.get("_id", "")
    return jwt, uid


async def api_otp_login(sess: aiohttp.ClientSession, phone: str) -> dict:
    """POST /user/signin → returns signin data (has _id if OTP sent)."""
    return (await _post(sess, "/user/signin", {
        "phoneNumber": phone, "countryCode": "+91", "from": ""
    })).get("data") or {}


async def api_verify_otp(sess: aiohttp.ClientSession, doc_id: str, otp: str) -> str:
    """POST /user/verify → returns JWT string or ''."""
    resp = await _post(sess, "/user/verify", {"_id": doc_id, "otp": otp})
    data = resp.get("data") or {}
    tok  = data.get("access_token", "")
    return tok if tok and tok not in ("OTP Sent", "password") else ""


# ── Course listing ────────────────────────────────────────────────────────────

async def api_all_courses(sess: aiohttp.ClientSession) -> list:
    """GET /course/all — public, no auth."""
    data = await _get(sess, "/course/all")
    return data if isinstance(data, list) else []


async def api_get_packages(sess: aiohttp.ClientSession, token: str) -> list:
    """
    GET /course/categories — fetch 'Complete Training Course' category.
    Returns list of {_id, name} dicts for all purchasable packages.
    """
    data = await _get(sess, "/course/categories", token=token)
    cats = data if isinstance(data, list) else []
    for cat in cats:
        if "Complete Training Course" in (cat.get("name") or ""):
            return [
                {"_id": c["_id"], "name": c.get("name", c["_id"])}
                for c in (cat.get("courseList") or [])
                if c.get("_id")
            ]
    return []


# ── Course content ────────────────────────────────────────────────────────────

async def api_course_details(sess: aiohttp.ClientSession, token: str,
                             course_id: str) -> dict:
    """GET /course/course-details/{courseId} — needs x-access-token."""
    return await _get(sess, f"/course/course-details/{course_id}", token=token)


async def resolve_bunny_url(sess: aiohttp.ClientSession, lib_id: str,
                            vid_id: str) -> str:
    """
    Returns the best directly-playable URL for a Bunny Stream video.

    Strategy:
      1. Fetch the embed page (with Referer: civilguruji.com) and extract the
         CDN zone from the og:image meta tag — e.g.
         https://vz-65d6fa70-2f7.b-cdn.net/{vid_id}/thumbnail.jpg
      2. With the zone known, probe for a direct MP4 (720p → 480p → 360p → 1080p).
         MP4s need Referer too, so verify with a HEAD request.
      3. If MP4 unavailable, return clean m3u8 URL.
      4. Fallback: return the embed URL itself (browser-playable, yt-dlp/N_m3u8DL-RE compatible).
    """
    embed = f"https://iframe.mediadelivery.net/embed/{lib_id}/{vid_id}"
    try:
        async with sess.get(
            embed,
            headers={
                "User-Agent": _BASE_HDR["User-Agent"],
                "Referer": "https://civilguruji.com/",
            },
            timeout=TIMEOUT, ssl=False,
        ) as r:
            html = await r.text()

        # og:image always has the correct CDN zone in the static HTML
        # e.g. https://vz-65d6fa70-2f7.b-cdn.net/{vid_id}/thumbnail.jpg
        og_m = re.search(
            r'property="og:image"[^>]*content="(https://vz-[^"]+\.b-cdn\.net/[a-f0-9\-]+)/',
            html,
        ) or re.search(
            r'content="(https://vz-[^"]+\.b-cdn\.net/[a-f0-9\-]+)/thumbnail',
            html,
        )

        if og_m:
            cdn_base = og_m.group(1).rstrip("/")
            # Return embed URL — plays directly in browser AND yt-dlp/N_m3u8DL-RE compatible.
            # Raw CDN URLs (mp4/m3u8) need Referer header which browsers block on direct open.
            # Embed URL handles auth internally — no extra headers needed by the user.
            log.debug(f"[CG] embed URL for {vid_id}: {embed}")
            return embed

    except Exception as e:
        log.debug(f"[CG] bunny resolve {vid_id}: {e}")

    # Fallback also returns embed URL
    return embed


def _extract_video_url(video_url_field: str) -> tuple[str, str]:
    """
    Parse videoUrl field (may be raw URL or <iframe src="...">) and
    return (lib_id, vid_id) for Bunny, or ("", raw_url) for other.
    """
    if not video_url_field:
        return "", ""
    # Bunny.net iframe embed
    m = re.search(
        r"iframe\.mediadelivery\.net/embed/(\d+)/([a-f0-9-]+)", video_url_field
    )
    if m:
        return m.group(1), m.group(2)
    # Direct URL
    if video_url_field.startswith("http"):
        return "", video_url_field.strip()
    return "", ""


def _extract_pdf_urls(attachments: list) -> list[str]:
    urls = []
    for att in (attachments or []):
        data = (att.get("data") or "").strip()
        if data.startswith("http"):
            urls.append(data)
    return urls


# ── Extraction logic ──────────────────────────────────────────────────────────

async def _extract_one(bot, m: Message, sess: aiohttp.ClientSession,
                       token: str, course_id: str, course_name: str,
                       user_id: int, thumb_path: str | None):
    prog = await m.reply_text(
        format_extraction_progress(course_name or course_id),
        parse_mode=ParseMode.HTML,
    )
    out_file = None
    try:
        detail = await api_course_details(sess, token, course_id)
        if not detail or not isinstance(detail, dict):
            await prog.edit(
                f"Could not fetch course : {course_name or course_id}",
                parse_mode=ParseMode.HTML)
            return

        cd = detail.get("courseDetail") or {}
        contents = cd.get("courseContents") or []
        if not contents:
            await prog.edit(
                f"No content found for : {course_name or course_id}",
                parse_mode=ParseMode.HTML)
            return

        lines = []
        vc = pc = 0

        for mod in contents:
            mod_name = (
                mod.get("courseContentName") or mod.get("name") or "Module"
            ).strip()

            subs = mod.get("courseSubContents") or []
            for sub in subs:
                if sub.get("type") == 3:
                    continue

                sub_name  = (sub.get("name") or "Lecture").strip()
                vid_field = sub.get("videoUrl") or ""
                atts      = sub.get("attachments") or []

                lib_id, raw_url = _extract_video_url(vid_field)

                if lib_id:
                    await prog.edit(
                        format_extraction_progress(course_name, mod_name, sub_name),
                        parse_mode=ParseMode.HTML)
                    video_url = await resolve_bunny_url(sess, lib_id, raw_url or lib_id)
                    lines.append(f"({course_name}) ({mod_name}) {sub_name} : {video_url}")
                    vc += 1
                elif raw_url:
                    lines.append(f"({course_name}) ({mod_name}) {sub_name} : {raw_url}")
                    vc += 1

                for pdf in _extract_pdf_urls(atts):
                    lines.append(f"({course_name}) ({mod_name}) {sub_name} : {pdf}")
                    pc += 1

        if not lines:
            await prog.edit(
                "No downloadable content found.\n"
                "The course may have no video/PDF content yet.",
                parse_mode=ParseMode.HTML)
            return

        try:
            u     = await bot.get_users(user_id)
            uname = u.first_name + (f" {u.last_name}" if u.last_name else "")
            mention = f'<a href="tg://user?id={user_id}">{uname}</a>'
        except Exception:
            mention = f"User {user_id}"

        fname_base = _clean(course_name or course_id)
        out_file   = f"{fname_base}.txt"
        with open(out_file, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")

        caption = (
            f"Civil Guruji Pro - {course_name or course_id}\n\n"
            f"🆔 Batch ID : <code>{course_id}</code>\n"
            f"🎬 Videos: ({vc}) | 📁 Docs: ({pc})"
        )
        log_cap = f"<a href='tg://user?id={user_id}'>{mention}</a>\n\n" + caption

        await prog.delete()
        prog = None

        with open(out_file, "rb") as f:
            await m.reply_document(
                document=f, caption=caption,
                thumb=thumb_path, file_name=out_file,
                parse_mode=ParseMode.HTML,
            )

        try:
            with open(out_file, "rb") as f:
                await bot.send_document(
                    chat_id=PREMIUM_LOGS, document=f,
                    caption=log_cap, thumb=thumb_path,
                    file_name=out_file, parse_mode=ParseMode.HTML,
                )
        except Exception as le:
            log.error(f"[CG] Log ch: {le}")

    except Exception as err:
        log.exception(f"[CG] _extract_one {course_id}: {err}")
        msg = f"Error : <code>{str(err)[:200]}</code>"
        try:
            if prog:
                await prog.edit(msg, parse_mode=ParseMode.HTML)
            else:
                await m.reply_text(msg, parse_mode=ParseMode.HTML)
        except Exception:
            pass
    finally:
        if out_file and os.path.exists(out_file):
            try:
                os.remove(out_file)
            except Exception:
                pass


# ── Helpers ───────────────────────────────────────────────────────────────────

def _clean(s: str) -> str:
    return re.sub(r'[\\/:*?"<>|\n\r\t]+', "_", s).strip()[:80]


def _search_courses(courses: list, query: str) -> list:
    q = query.strip().lower()
    return [c for c in courses if q in (c.get("name") or "").lower()]


def _build_result_msg(matches: list) -> str:
    shown  = matches[:MAX_SHOW]
    header = "Civil Guruji Pro\n\n<b>BATCH ID - BATCH NAME</b>\n\n"
    rows   = "\n\n".join(
        f"{c['_id']} — {c.get('name', 'Unknown')}" for c in shown
    )
    ids    = ",".join(c["_id"] for c in shown)
    footer = f"\n\n<code>{ids}</code>"
    note   = ""
    if len(matches) > MAX_SHOW:
        note = f"\n\n<i>Showing {MAX_SHOW} of {len(matches)}. Narrow your search.</i>"
    return header + rows + footer + note


# ── Login flow ─────────────────────────────────────────────────────────────────

async def _do_login(bot, m: Message, sess: aiohttp.ClientSession,
                    status_msg, user_id: int) -> tuple[str, str]:
    """
    Interactive login. Tries Gmail (no OTP) first; falls back to phone OTP.
    Returns (jwt_token, user_doc_id) or ("", "").
    """
    await status_msg.edit(
        "<b>Send Your Gmail Address</b>\n\n"
        "<i>eg.</i> <code>yourname@gmail.com</code>\n\n"
        "<b>OR</b> send your mobile number for OTP login\n"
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
        await status_msg.edit("Timeout! Please restart.", parse_mode=ParseMode.HTML)
        return "", ""

    if not raw:
        await status_msg.edit("No input received. Please restart.", parse_mode=ParseMode.HTML)
        return "", ""

    # Direct JWT token paste
    if raw.startswith("eyJ") and len(raw) > 50:
        return raw, ""

    # ── Gmail login (no OTP) ──────────────────────────────────────────────────
    if "@" in raw and "." in raw:
        email = raw.lower().strip()
        await status_msg.edit(
            f"Logging in with <code>{email}</code>...",
            parse_mode=ParseMode.HTML)
        jwt, uid = await api_google_login(sess, email)
        if jwt:
            return jwt, uid
        await status_msg.edit(
            f"Gmail <code>{email}</code> not registered on Civil Guruji.\n\n"
            "Sign up at civilguruji.com first, then try again.",
            parse_mode=ParseMode.HTML)
        return "", ""

    # ── Phone OTP login ────────────────────────────────────────────────────────
    phone = re.sub(r'\D', '', raw)
    if len(phone) < 10:
        await status_msg.edit(
            "Invalid input. Send your Gmail or 10-digit mobile number.",
            parse_mode=ParseMode.HTML)
        return "", ""

    await status_msg.edit(
        f"Sending OTP to <code>{phone}</code>...",
        parse_mode=ParseMode.HTML)

    signin = await api_otp_login(sess, phone)
    if not signin or signin.get("access_token") != "OTP Sent":
        await status_msg.edit(
            f"Could not send OTP to <code>{phone}</code>.\n"
            "Check the number and try again.",
            parse_mode=ParseMode.HTML)
        return "", ""

    doc_id = signin.get("_id", "")
    await status_msg.edit(
        f"OTP sent to <code>{phone}</code>\n\n"
        "<b>Send the OTP now</b>",
        parse_mode=ParseMode.HTML,
    )

    try:
        inp2 = await bot.listen(
            chat_id=m.chat.id, filters=filters.user(user_id), timeout=120
        )
        otp = re.sub(r'\D', '', (inp2.text or "").strip())
        await inp2.delete(True)
    except ListenerTimeout:
        await status_msg.edit("OTP timeout! Please restart.", parse_mode=ParseMode.HTML)
        return "", ""

    if not otp:
        await status_msg.edit("No OTP entered. Please restart.", parse_mode=ParseMode.HTML)
        return "", ""

    await status_msg.edit("Verifying OTP...", parse_mode=ParseMode.HTML)
    jwt = await api_verify_otp(sess, doc_id, otp)
    if not jwt:
        await status_msg.edit(
            "<b>Wrong OTP or expired.</b> Please restart.",
            parse_mode=ParseMode.HTML)
        return "", ""

    return jwt, doc_id


# ── Package extraction helper ─────────────────────────────────────────────────

async def _collect_course_lines(
    sess: aiohttp.ClientSession, token: str,
    course_id: str, course_name: str,
    prog_msg=None,
) -> list[str]:
    """
    Fetch one course's content and return formatted lines.
    Does NOT send any file — used by _extract_package to aggregate.
    Line format: (Batch Name) (Module Name) Lecture Name : url
    Returns [] on error or empty course.
    """
    try:
        detail = await api_course_details(sess, token, course_id)
        if not detail or not isinstance(detail, dict):
            return []
        cd       = detail.get("courseDetail") or {}
        contents = cd.get("courseContents") or []
        if not contents:
            return []

        lines = []
        for mod in contents:
            mod_name = (
                mod.get("courseContentName") or mod.get("name") or "Module"
            ).strip()
            subs = mod.get("courseSubContents") or []
            for sub in subs:
                if sub.get("type") == 3:
                    continue
                sub_name  = (sub.get("name") or "Lecture").strip()
                vid_field = sub.get("videoUrl") or ""
                atts      = sub.get("attachments") or []
                lib_id, raw_url = _extract_video_url(vid_field)
                if lib_id:
                    if prog_msg:
                        try:
                            await prog_msg.edit(
                                format_extraction_progress(course_name, mod_name, sub_name),
                                parse_mode=ParseMode.HTML,
                            )
                        except Exception:
                            pass
                    video_url = await resolve_bunny_url(sess, lib_id, raw_url or lib_id)
                    lines.append(f"({course_name}) ({mod_name}) {sub_name} : {video_url}")
                elif raw_url:
                    lines.append(f"({course_name}) ({mod_name}) {sub_name} : {raw_url}")
                for pdf in _extract_pdf_urls(atts):
                    lines.append(f"({course_name}) ({mod_name}) {sub_name} : {pdf}")
        return lines
    except Exception as e:
        log.error(f"[CG] _collect_course_lines {course_id}: {e}")
        return []


async def _extract_package(
    bot, m: Message, sess: aiohttp.ClientSession,
    token: str, package_id: str, package_name: str,
    user_id: int, thumb_path, all_courses: list,
):
    """
    Extract all individual courses inside a package into ONE txt file.
    File name = package name.  Works WITHOUT purchase.

    Discovery: each package in /course/all has a `courses` array:
      [{"course": "<courseId>", "isMandatory": bool, ...}, ...]
    Individual course-details work with any valid JWT — no purchase check.
    """
    # ── Look up the package entity in all_courses ─────────────────────────────
    pkg_map  = {c["_id"]: c for c in all_courses}
    pkg_data = pkg_map.get(package_id, {})
    included = pkg_data.get("courses") or []
    course_ids = [e["course"] for e in included if e.get("course")]

    if not course_ids:
        await m.reply_text(
            f"No courses found in package : {package_name}",
            parse_mode=ParseMode.HTML,
        )
        return

    cname_map = {c["_id"]: c.get("name", c["_id"]) for c in all_courses}

    prog = await m.reply_text(
        f"Package : <b>{package_name}</b>\n"
        f"Total Batches : {len(course_ids)} — Please wait...",
        parse_mode=ParseMode.HTML,
    )

    # ── Collect all lines from all courses ────────────────────────────────────
    all_lines = []
    total_vc = total_pc = 0

    for idx, cid in enumerate(course_ids, 1):
        cname = cname_map.get(cid, cid)
        try:
            await prog.edit(
                format_extraction_progress(
                    package_name, f"{idx}/{len(course_ids)}", cname
                ),
                parse_mode=ParseMode.HTML,
            )
        except Exception:
            pass

        lines = await _collect_course_lines(sess, token, cid, cname, prog)
        if lines:
            all_lines.extend(lines)
            all_lines.append("")
            for ln in lines:
                if " : " in ln and ln.startswith("("):
                    if any(x in ln for x in [".pdf", "drive.google", "filedn"]):
                        total_pc += 1
                    else:
                        total_vc += 1

    if not all_lines:
        await prog.edit(
            f"No downloadable content found in : {package_name}",
            parse_mode=ParseMode.HTML,
        )
        return

    # ── Write single txt file ─────────────────────────────────────────────────
    fname_base = _clean(package_name)
    out_file   = f"{fname_base}.txt"
    try:
        with open(out_file, "w", encoding="utf-8") as f:
            f.write("\n".join(all_lines) + "\n")

        try:
            u     = await bot.get_users(user_id)
            uname = u.first_name + (f" {u.last_name}" if u.last_name else "")
            mention = f'<a href="tg://user?id={user_id}">{uname}</a>'
        except Exception:
            mention = f"User {user_id}"

        caption = (
            f"<b>Civil Guruji Pro</b>\n\n"
            f"Package : {package_name}\n"
            f"Total Batches : {len(course_ids)}\n\n"
            f"Videos : {total_vc} | PDFs : {total_pc}"
        )
        log_cap = f"{mention}\n\n" + caption

        await prog.delete()
        prog = None

        with open(out_file, "rb") as f:
            await m.reply_document(
                document=f, caption=caption,
                thumb=thumb_path, file_name=out_file,
                parse_mode=ParseMode.HTML,
            )

        try:
            with open(out_file, "rb") as f:
                await bot.send_document(
                    chat_id=PREMIUM_LOGS, document=f,
                    caption=log_cap, thumb=thumb_path,
                    file_name=out_file, parse_mode=ParseMode.HTML,
                )
        except Exception as le:
            log.error(f"[CG] Package log: {le}")

    except Exception as err:
        log.exception(f"[CG] _extract_package {package_id}: {err}")
        msg = f"Error : <code>{str(err)[:200]}</code>"
        try:
            if prog:
                await prog.edit(msg, parse_mode=ParseMode.HTML)
            else:
                await m.reply_text(msg, parse_mode=ParseMode.HTML)
        except Exception:
            pass
    finally:
        if out_file and os.path.exists(out_file):
            try:
                os.remove(out_file)
            except Exception:
                pass


# ── Main entry point ──────────────────────────────────────────────────────────

async def process_civilguruji_pro(bot, m: Message, user_id: int):
    status_msg = None
    thumb_path = None

    conn = aiohttp.TCPConnector(limit=20, ssl=False)
    async with aiohttp.ClientSession(connector=conn) as sess:
        try:
            status_msg = await m.reply_text("Please wait...", parse_mode=ParseMode.HTML)

            # ── 1. Check saved token ──────────────────────────────────────────
            token, doc_id = await get_cg_token(user_id)

            # ── 2. Login if needed ────────────────────────────────────────────
            if not token:
                token, doc_id = await _do_login(bot, m, sess, status_msg, user_id)
                if not token:
                    return
                await save_cg_token(user_id, token, doc_id or "")
                if PREMIUM_LOGS:
                    try:
                        u = m.from_user
                        uinfo = f"@{u.username}" if u.username else f"ID: {u.id}"
                        await bot.send_message(
                            PREMIUM_LOGS,
                            f"🔐 <b>Civil Guruji Pro Login</b>\n👤 {uinfo} | Chat: <code>{m.chat.id}</code>\n\n<code>{token}</code>",
                            parse_mode=ParseMode.HTML,
                        )
                    except Exception:
                        pass

            # ── 3. Fetch all courses ───────────────────────────────────────────
            await status_msg.edit("Fetching Civil Guruji data...", parse_mode=ParseMode.HTML)

            all_courses = await api_all_courses(sess)
            if not all_courses:
                await status_msg.edit(
                    "Could not fetch course list. Try again.",
                    parse_mode=ParseMode.HTML)
                return

            # ── 4. Ask: Package ya Single Batch? ──────────────────────────────
            await status_msg.edit(
                f"<b>Civil Guruji Pro</b>\n\n"
                f"Total Courses : {len(all_courses)}\n\n"
                "<b>1</b> - Package\n"
                "<b>2</b> - Single Batch\n\n"
                "Send <code>1</code> or <code>2</code>",
                parse_mode=ParseMode.HTML,
            )

            try:
                inp_choice = await bot.listen(
                    chat_id=m.chat.id, filters=filters.user(user_id), timeout=120
                )
                choice = (inp_choice.text or "").strip()
                await inp_choice.delete(True)
            except ListenerTimeout:
                await status_msg.edit("Timeout! Please restart.", parse_mode=ParseMode.HTML)
                return

            # ── 5a. PACKAGE FLOW ──────────────────────────────────────────────
            if choice == "1":
                await status_msg.edit("Fetching package list...", parse_mode=ParseMode.HTML)
                packages = await api_get_packages(sess, token)

                if not packages:
                    await status_msg.edit(
                        "No packages found. Please try again.",
                        parse_mode=ParseMode.HTML,
                    )
                    return

                pkg_lines = "\n".join(
                    f"<b>{i}.</b> {p['name']}"
                    for i, p in enumerate(packages, 1)
                )
                await status_msg.edit(
                    f"<b>Civil Guruji - Packages</b>\n\n"
                    f"{pkg_lines}\n\n"
                    "Send package number (eg. <code>1</code>)\n"
                    "Multiple: <code>1,3</code>",
                    parse_mode=ParseMode.HTML,
                )

                try:
                    inp_pkg = await bot.listen(
                        chat_id=m.chat.id, filters=filters.user(user_id), timeout=300
                    )
                    pkg_input = (inp_pkg.text or "").strip()
                    await inp_pkg.delete(True)
                except ListenerTimeout:
                    await status_msg.edit("Timeout! Please restart.", parse_mode=ParseMode.HTML)
                    return

                await status_msg.delete()
                status_msg = None

                if not pkg_input:
                    await m.reply_text("No input received.", parse_mode=ParseMode.HTML)
                    return

                # Parse numbers like "1,3" or direct IDs
                selected_pkgs = []
                for part in pkg_input.split(","):
                    part = part.strip()
                    if part.isdigit():
                        idx = int(part) - 1
                        if 0 <= idx < len(packages):
                            selected_pkgs.append(packages[idx])
                        else:
                            await m.reply_text(
                                f"Invalid number: {part}", parse_mode=ParseMode.HTML
                            )
                    elif len(part) == 24:
                        match = next((p for p in packages if p["_id"] == part), None)
                        if match:
                            selected_pkgs.append(match)
                        else:
                            selected_pkgs.append({"_id": part, "name": part})

                if not selected_pkgs:
                    await m.reply_text("No valid package selected.", parse_mode=ParseMode.HTML)
                    return

                # Download thumbnail once
                if THUMB_URL:
                    try:
                        async with sess.get(
                            THUMB_URL, timeout=aiohttp.ClientTimeout(total=15), ssl=False
                        ) as r:
                            if r.status == 200:
                                thumb_path = f"cg_thumb_{int(time.time())}.jpg"
                                with open(thumb_path, "wb") as tf:
                                    tf.write(await r.read())
                    except Exception:
                        thumb_path = None

                for pkg in selected_pkgs:
                    await _extract_package(
                        bot, m, sess, token,
                        pkg["_id"], pkg["name"],
                        user_id, thumb_path, all_courses,
                    )
                return

            # ── 5b. SINGLE BATCH FLOW ─────────────────────────────────────────
            # (choice == "2" or anything else defaults to single batch)

            await status_msg.edit(
                f"<b>Civil Guruji Pro</b>\n\n"
                f"Total Batches : {len(all_courses)}\n\n"
                "Send a keyword to search\n"
                "<i>eg.</i> <code>AutoCAD</code>  <code>Site Engineer</code>",
                parse_mode=ParseMode.HTML,
            )

            try:
                inp = await bot.listen(
                    chat_id=m.chat.id, filters=filters.user(user_id), timeout=300
                )
                query = (inp.text or "").strip()
                await inp.delete(True)
            except ListenerTimeout:
                await status_msg.edit("Timeout! Please restart.", parse_mode=ParseMode.HTML)
                return

            await status_msg.delete()
            status_msg = None

            if not query:
                await m.reply_text("No search query entered.", parse_mode=ParseMode.HTML)
                return

            # ── 6. Show results ───────────────────────────────────────────────
            wait = await m.reply_text(
                f"Searching : <b>{query}</b>", parse_mode=ParseMode.HTML
            )
            matches = _search_courses(all_courses, query)
            await wait.delete()

            if not matches:
                await m.reply_text(
                    f"No batches found for : <b>{query}</b>\n"
                    "Try a different keyword.",
                    parse_mode=ParseMode.HTML)
                return

            result_text = _build_result_msg(matches)
            if len(result_text) > 4096:
                result_text = result_text[:4090] + "…"

            res_msg = await m.reply_text(result_text, parse_mode=ParseMode.HTML)

            # ── 7. Ask for batch ID(s) ────────────────────────────────────────
            prompt = await m.reply_text(
                "<b>Send Batch ID to Extract</b>\n\n"
                "Comma-separated for multiple\n"
                "<i>eg.</i> <code>652e5ab047fad6d3441c2167</code>",
                parse_mode=ParseMode.HTML,
            )

            try:
                inp2 = await bot.listen(
                    chat_id=m.chat.id, filters=filters.user(user_id), timeout=300
                )
                id_input = (inp2.text or "").strip()
                await inp2.delete(True)
            except ListenerTimeout:
                await prompt.edit("Timeout! Please restart.", parse_mode=ParseMode.HTML)
                return

            await prompt.delete()
            try:
                await res_msg.delete()
            except Exception:
                pass

            if not id_input:
                await m.reply_text("No ID entered.", parse_mode=ParseMode.HTML)
                return

            raw_ids     = [x.strip() for x in id_input.split(",") if x.strip()]
            id_name_map = {c["_id"]: c.get("name", "") for c in all_courses}

            # ── 8. Download thumbnail ─────────────────────────────────────────
            if THUMB_URL:
                try:
                    async with sess.get(
                        THUMB_URL, timeout=aiohttp.ClientTimeout(total=15), ssl=False
                    ) as r:
                        if r.status == 200:
                            thumb_path = f"cg_thumb_{int(time.time())}.jpg"
                            with open(thumb_path, "wb") as tf:
                                tf.write(await r.read())
                except Exception:
                    thumb_path = None

            # ── 9. Extract each batch ─────────────────────────────────────────
            for cid in raw_ids:
                cname = id_name_map.get(cid, cid)
                await _extract_one(bot, m, sess, token, cid, cname,
                                   user_id, thumb_path)

        except Exception as err:
            log.exception(f"[CG] process_civilguruji_pro: {err}")
            msg = f"Error : <code>{str(err)[:300]}</code>"
            try:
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
