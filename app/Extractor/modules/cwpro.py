"""
CW Pro (CareerWill v10) — Phone+Password Login Extractor
=========================================================
Backend : https://elearn.crwilladmin.com/api/v10/

Key discoveries:
  • Auth header `cwkey` is a per-request AES-128-CBC token built from the
    CURRENT IST (Asia/Kolkata) timestamp — NOT server/container local time.
    plaintext = "<yyyy-MM-dd HH:mm:ss (IST)>||careerwillapp||<same timestamp>"
    key=E12K7l97Z7wCo3Gu  iv=mOk15J2m12qZ2tKI  PKCS7-pad  base64-encode.
  • Login  : POST login-other {phone, password, deviceType, deviceToken,
             deviceIMEI, deviceVersion, deviceModel} → data.token (JWT)
  • Batches: GET  my-batch → data.batchList[] {id, batchName, imageUrl, batchTag}
  • Subjects: GET batch-subject/{batchId}?type=&tab= → data.subjectList[]
             {id, name, chapter_count, cls_count, notes_count}
  • Chapters: GET batch-chapter/{batchId}?type=&subjectId= → data.chapterList[]
             (id=0 "All Class" entry is a shortcut aggregate — skipped here
             because we need the real per-chapter name for grouping)
  • Classes : GET class-list/{batchId}?subjectId=&chapterId=&pToken=
             → data.classList[] (newest first — reversed for L-01..L-N order)
             Subjects with chapter_count==0 use chapterId="" directly.
  • Video URL (not present in class-list — must resolve per class):
             GET class-detail/{classId}?batchId= → data.classDetail.lessonExt
             + data.clsToken.meta[0].link.file_url  (for lessonExt=vdocrypt)
             - "youtube": https://www.youtube.com/embed/{classDetail.lessonUrl}
             - "vdocrypt" DRM (channel_vod_drm_hls/*.m3u8) → transformed to the
               equivalent channel_vod_drm_dash/*_Dash.mpd URL (DASH manifest).
               NOTE: this is genuine Widevine DRM — the .mpd alone will NOT
               decrypt/play without the per-video content key, which this
               module deliberately does NOT attempt to obtain.
             - "vdocrypt" non-DRM (channel_vod_non_drm_hls/*.m3u8) → used as-is,
               directly playable.
  • Notes/PDFs: GET batch-notes/{batchId}?type=&subjectId=&chapterId=
             → data.notesList[] {docTitle, docUrl}  (chapterId="" = subject total)
"""

import asyncio
import base64
import datetime
import logging
import os
import re
import zoneinfo

import aiohttp
import cloudscraper
from Crypto.Cipher import AES
from Crypto.Util.Padding import pad
from pyrogram import filters
from pyrogram.enums import ParseMode
from pyrogram.types import Message
from Extractor.modules.progress import format_extraction_progress

from config import PREMIUM_LOGS, THUMB_URL
from Extractor.core.mongo.proxydb import get_proxy

# elearn.crwilladmin.com sits behind Cloudflare, which blanket-blocks known
# datacenter/hosting IP ranges (e.g. Heroku) regardless of how the request is
# made. cloudscraper alone can't get past that IP-reputation block, so
# requests are routed through a proxy: either set at runtime via /setproxy
# (owner only, stored in Mongo) or the CW_PROXY_URL env var as a fallback.
_scraper = cloudscraper.create_scraper()
_CW_PROXY_URL_ENV = os.environ.get("CW_PROXY_URL", "").strip()


async def _proxies() -> dict | None:
    try:
        url = (await get_proxy("CW")) or _CW_PROXY_URL_ENV
    except Exception as e:
        log.error(f"[CWPro] proxy lookup failed, falling back to env: {e}")
        url = _CW_PROXY_URL_ENV
    url = (url or "").strip()
    return {"http": url, "https": url} if url else None

try:
    from pyromod.exceptions import ListenerTimeout
except ImportError:
    try:
        from pyromod.listen import ListenerTimeout
    except ImportError:
        class ListenerTimeout(Exception):
            pass

log = logging.getLogger(__name__)

BASE = "https://elearn.crwilladmin.com/api/v10/"
TIMEOUT = aiohttp.ClientTimeout(total=30)
IST = zoneinfo.ZoneInfo("Asia/Kolkata")

_CWKEY_KEY = b"E12K7l97Z7wCo3Gu"
_CWKEY_IV  = b"mOk15J2m12qZ2tKI"

# ─── Videocrypt DRM constants ─────────────────────────────────────────────────
# Keys sent as base64-encoded strings (NOT decoded) — verified from APK decompile.
_VC_ACCESS_KEY  = "SDlSWlFMMlZQRkpYR1RTQktNQTY="
_VC_SECRET_KEY  = "UVl6cElxR1hDdWZiM2FXMmlPRTRGUjc1OGNnUHlKdmtzbm1Ub3R4ag=="
_VC_ACCOUNT_ID  = "10003747"
_VC_DRM_URL     = "https://api.videocrypt.com/getVideoDetailsDrm"
_VC_LIC_URL     = "https://license.videocrypt.com/validateLicense"
_VC_DEVICE_ID   = "d57adbd8a7b8u9i9"
_VC_DEVICE_NAME = "Xiaomi M2007J20CI"


def _vc_get_drm(lesson_url: str, vc_uid: str) -> tuple[str, str]:
    """
    POST to Videocrypt DRM API with the video's lessonUrl as the 'name' field.
    Returns (mpd_url, pallycon_token) or ("", "") on failure.
    """
    import requests as _req
    headers = {
        "accessKey":    _VC_ACCESS_KEY,
        "secretKey":    _VC_SECRET_KEY,
        "user-id":      str(vc_uid),
        "device-type":  "1",
        "device-id":    _VC_DEVICE_ID,
        "version":      "2",
        "device-name":  _VC_DEVICE_NAME,
        "account-id":   _VC_ACCOUNT_ID,
        "Content-Type": "application/json",
        "Accept":       "application/json",
        "User-Agent":   "okhttp/5.0.0-alpha.2",
    }
    try:
        r    = _req.post(_VC_DRM_URL, json={"name": lesson_url, "flag": "1"},
                         headers=headers, timeout=20)
        data = r.json()
        if not data.get("status"):
            return "", ""
        link = (data.get("data") or {}).get("link") or {}
        return (link.get("file_url") or "").strip(), (link.get("token") or "").strip()
    except Exception:
        return "", ""


def _parse_mpd_info(mpd_url: str) -> tuple[str, str, str]:
    """
    Fetch the MPD once and extract:
      - cenc:default_KID   → 32-char lowercase hex (no dashes)
      - startNumber        → string like "142850"  (the *number* field in output)
      - Widevine PSSH b64  → base64 string for CDM challenge
    Returns (kid_hex, start_number, pssh_b64).  Any may be "" on failure.
    """
    import requests as _req
    try:
        r    = _req.get(mpd_url, timeout=15)
        text = r.text
        km   = re.search(r'default_KID="([0-9A-Fa-f\-]{32,36})"', text)
        sm   = re.search(r'startNumber="(\d+)"', text)
        pm   = re.search(r'<cenc:pssh[^>]*>([A-Za-z0-9+/=\s]+)</cenc:pssh>', text)
        kid  = km.group(1).replace("-", "").lower() if km else ""
        snum = sm.group(1) if sm else ""
        pssh = pm.group(1).strip() if pm else ""
        return kid, snum, pssh
    except Exception:
        pass
    return "", "", ""


def _get_widevine_key(pssh_b64: str, pallycon_token: str) -> tuple[str, str]:
    """
    Use pywidevine + CDM file (path from env CW_CDM_PATH) to obtain the Widevine
    content key for the given PSSH.
    Returns (kid_hex, key_hex) or ("", "") when CDM is unavailable or fails.
    The PSSH base64 comes from _parse_mpd_info so the MPD is not re-fetched.
    """
    cdm_path = os.environ.get("CW_CDM_PATH", "").strip()
    if not cdm_path or not os.path.exists(cdm_path) or not pssh_b64:
        return "", ""
    try:
        import requests as _req
        from pywidevine.cdm import Cdm
        from pywidevine.device import Device
        from pywidevine.pssh import PSSH

        device     = Device.load(cdm_path)
        cdm        = Cdm.from_device(device)
        session_id = cdm.open()
        try:
            pssh      = PSSH(pssh_b64)
            challenge = cdm.get_license_challenge(session_id, pssh)
            resp      = _req.post(
                _VC_LIC_URL,
                data=challenge,
                headers={"pallycon-customdata-v2": pallycon_token},
                timeout=20,
            )
            cdm.parse_license(session_id, resp.content)
            for key in cdm.get_keys(session_id):
                if key.type == "CONTENT":
                    kid_hex = key.kid.hex  # UUID.hex — lowercase, no dashes
                    key_hex = key.key.hex()
                    return kid_hex, key_hex
        finally:
            cdm.close(session_id)
    except Exception as e:
        log.debug(f"[CWPro] Widevine key extraction failed: {e}")
    return "", ""


# ─── cwkey (dynamic, IST-based) ─────────────────────────────────────────────

def _cwkey() -> str:
    now = datetime.datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S")
    plain = f"{now}||careerwillapp||{now}"
    cipher = AES.new(_CWKEY_KEY, AES.MODE_CBC, _CWKEY_IV)
    enc = cipher.encrypt(pad(plain.encode(), 16))
    return base64.b64encode(enc).decode()


def _hdr(token: str = "") -> dict:
    return {
        "token": token,
        "userType": "",
        "appver": "137",
        "apptype": "android",
        "cwkey": _cwkey(),
        "content-type": "application/json; charset=UTF-8",
        "accept-encoding": "gzip",
        "user-agent": "okhttp/5.0.0-alpha.2",
    }


def _build_error_message(status: int | None = None, body: str | None = None) -> str:
    text = (body or "").strip()
    lower = text.lower()

    if status == 403 or "just a moment" in lower or "cloudflare" in lower or "challenge" in lower:
        return (
            "CW Pro server is currently blocking the login request with a Cloudflare/anti-bot challenge. "
            "Try again after a few minutes or use a network that can reach the site normally."
        )

    if status == 404:
        return "CW Pro endpoint returned 404. The API path may have changed."

    if not text:
        return "Server returned an empty response during login."

    if len(text) > 220:
        text = text[:220] + "..."
    return f"Server returned an unexpected response: {text}"


# ─── HTTP helpers ────────────────────────────────────────────────────────────

def _sync_get(path: str, token: str, params: dict, proxies: dict | None) -> dict:
    r = _scraper.get(BASE + path, headers=_hdr(token), params=params, timeout=30,
                      proxies=proxies)
    try:
        return r.json()
    except Exception:
        return {"_exc": _build_error_message(r.status_code, r.text)}


def _sync_post(path: str, body: dict, token: str, proxies: dict | None) -> dict:
    r = _scraper.post(BASE + path, json=body, headers=_hdr(token), timeout=30,
                       proxies=proxies)
    try:
        resp = r.json()
    except Exception:
        return {"_exc": _build_error_message(r.status_code, r.text)}
    if r.status_code != 200 and not resp:
        return {"_exc": _build_error_message(r.status_code, "")}
    return resp


async def _get(sess: aiohttp.ClientSession, path: str, token: str = "",
                params: dict | None = None) -> dict:
    try:
        proxies = await _proxies()
        return await asyncio.to_thread(_sync_get, path, token, params or {}, proxies)
    except Exception as e:
        log.error(f"[CWPro] GET {path}: {e}")
        return {"_exc": f"{type(e).__name__}: {e}"}


async def _post(sess: aiohttp.ClientSession, path: str, body: dict,
                 token: str = "") -> dict:
    try:
        proxies = await _proxies()
        return await asyncio.to_thread(_sync_post, path, body, token, proxies)
    except Exception as e:
        log.error(f"[CWPro] POST {path}: {e}")
        return {"_exc": f"{type(e).__name__}: {e}"}


# ─── Auth ────────────────────────────────────────────────────────────────────

async def _login(sess: aiohttp.ClientSession, phone: str, password: str) -> tuple[str, str, str]:
    """Returns (token, vc_user_id, err_msg).  vc_user_id used for Videocrypt API calls."""
    body = {
        "phone": phone,
        "password": password,
        "deviceType": "android",
        "deviceToken": "fake_device_token",
        "deviceIMEI": "d57adbd8a7b8u9i9",
        "deviceVersion": "Q(Android 10.0)",
        "deviceModel": "Xiaomi M2007J20CI",
    }
    last_err = ""
    for attempt in range(2):
        resp     = await _post(sess, "login-other", body)
        data     = resp.get("data") or {}
        token    = data.get("token", "")
        vc_uid   = str(data.get("user_id") or "")
        if resp.get("_exc"):
            last_err = str(resp["_exc"])
            if attempt == 0 and ("Cloudflare" in last_err or "challenge" in last_err.lower()):
                await asyncio.sleep(2)
                continue
            return "", "", last_err
        err_msg = resp.get("message") or resp.get("msg") or ""
        if not resp:
            err_msg = "Empty/unparseable response from login endpoint."
        return token, vc_uid, err_msg
    return "", "", last_err


# ─── Batches ─────────────────────────────────────────────────────────────────

async def _my_batches(sess: aiohttp.ClientSession, token: str) -> list[dict]:
    resp = await _get(sess, "my-batch", token=token)
    return (resp.get("data") or {}).get("batchList") or []


# ─── Subjects / chapters / classes ──────────────────────────────────────────

async def _subjects(sess: aiohttp.ClientSession, token: str, batch_id: str) -> tuple[dict, list]:
    resp = await _get(sess, f"batch-subject/{batch_id}", token=token,
                       params={"type": "", "tab": ""})
    data = resp.get("data") or {}
    return data, (data.get("subjectList") or [])


async def _chapters(sess: aiohttp.ClientSession, token: str, batch_id: str,
                     subject_id) -> list:
    resp = await _get(sess, f"batch-chapter/{batch_id}", token=token,
                       params={"type": "", "subjectId": subject_id})
    chapters = (resp.get("data") or {}).get("chapterList") or []
    return [c for c in chapters if c.get("id") not in (0, "0")]


async def _classes(sess: aiohttp.ClientSession, token: str, batch_id: str,
                    subject_id, chapter_id) -> list:
    resp = await _get(sess, f"class-list/{batch_id}", token=token,
                       params={"subjectId": subject_id, "chapterId": chapter_id, "pToken": ""})
    classes = (resp.get("data") or {}).get("classList") or []
    return list(reversed(classes))


async def _notes(sess: aiohttp.ClientSession, token: str, batch_id: str,
                  subject_id, chapter_id) -> list:
    resp = await _get(sess, f"batch-notes/{batch_id}", token=token,
                       params={"type": "", "subjectId": subject_id, "chapterId": chapter_id})
    return (resp.get("data") or {}).get("notesList") or []


async def _class_detail(sess: aiohttp.ClientSession, token: str, batch_id: str,
                         class_id) -> dict:
    resp = await _get(sess, f"class-detail/{class_id}", token=token,
                       params={"batchId": batch_id})
    return resp.get("data") or {}


# ─── Video URL resolver ──────────────────────────────────────────────────────

async def _resolve_video(detail: dict, class_id=None,
                         vc_uid: str = "") -> tuple[str, str]:
    """
    Returns (url, kind) where kind ∈ {"video", "youtube", ""}.

    For vdocrypt DRM content the URL is formatted as:
        mpd_url*{class_id}:{KID_hex}:{KEY_hex}
    matching the expected N_m3u8DL-RE key format.
    If no CDM is configured (CW_CDM_PATH env var), only the bare MPD URL
    is returned so the content is at least listed.
    """
    cd  = detail.get("classDetail") or {}
    ext = (cd.get("lessonExt") or "").strip().lower()

    if ext == "youtube":
        yt_id = (cd.get("lessonUrl") or "").strip()
        return (f"https://www.youtube.com/embed/{yt_id}", "youtube") if yt_id else ("", "")

    if ext == "vdocrypt":
        lesson_url = (cd.get("lessonUrl") or "").strip()
        if not lesson_url:
            return "", ""

        # Call Videocrypt DRM API → signed MPD URL + PallyCon token
        mpd_url, pallycon_token = await asyncio.to_thread(
            _vc_get_drm, lesson_url, vc_uid
        )
        if not mpd_url:
            return "", ""

        # Non-DRM content — return as-is
        if "non_drm" in mpd_url:
            return mpd_url, "video"

        # DRM content — fetch MPD once for KID + startNumber + PSSH
        kid, start_num, pssh_b64 = await asyncio.to_thread(_parse_mpd_info, mpd_url)
        w_kid, w_key = await asyncio.to_thread(_get_widevine_key, pssh_b64, pallycon_token)

        num = start_num or class_id or ""
        if w_kid and w_key:
            # Full key available: mpd_url*startNumber:KID:KEY
            return f"{mpd_url}*{num}:{w_kid}:{w_key}", "video"
        elif kid:
            # KID only (no CDM) — output with startNumber:KID, empty KEY field
            return f"{mpd_url}*{num}:{kid}:", "video"
        else:
            # Fallback: bare MPD URL
            return mpd_url, "video"

    # Any other ext with a direct http lessonUrl
    lu = (cd.get("lessonUrl") or "").strip()
    return (lu, "video") if lu.startswith("http") else ("", "")


# ─── Extraction ──────────────────────────────────────────────────────────────

def _clean(s: str) -> str:
    return re.sub(r'[\\/:*?"<>|\n\r\t]+', "_", s or "").strip()[:80]


async def _extract_batch(bot, m: Message, sess: aiohttp.ClientSession,
                          token: str, batch: dict, user_id: int, thumb_path,
                          vc_uid: str = ""):
    batch_id = str(batch.get("id"))
    prog = await m.reply_text(
        format_extraction_progress(batch.get("batchName", batch_id)),
        parse_mode=ParseMode.HTML,
    )
    out_file = None
    try:
        meta, subjects = await _subjects(sess, token, batch_id)
        if not subjects:
            await prog.edit_text("❌ Could not fetch subjects for this batch.", parse_mode=ParseMode.HTML)
            return

        batch_name = meta.get("batchName") or batch.get("batchName", batch_id)
        thumb_url = meta.get("imageUrl") or batch.get("imageUrl", "")

        lines = []
        vc = pc = 0

        for subj in subjects:
            sid = subj.get("id")
            sname = (subj.get("name") or "Subject").strip()

            try:
                await prog.edit_text(
                    format_extraction_progress(batch_name, sname),
                    parse_mode=ParseMode.HTML,
                )
            except Exception:
                pass

            # ── Chapters ────────────────────────────────────────────────────
            # chapter_count from API can be inaccurate — always try fetching.
            # If none survive id=0 filter or chapter_count=0, fall back to
            # chapterId="" which fetches all classes at the subject level.
            groups = []
            if subj.get("chapter_count", 0) > 0:
                chapters = await _chapters(sess, token, batch_id, sid)
                for ch in chapters:
                    groups.append((ch.get("name") or "", ch.get("id")))
            if not groups:
                groups = [("", "")]

            # ── Classes ─────────────────────────────────────────────────────
            for cname, cid in groups:
                classes = await _classes(sess, token, batch_id, sid, cid)
                for cls in classes:
                    class_id = cls.get("id")
                    lesson_name = (cls.get("lessonName") or "Lesson").strip()
                    detail = await _class_detail(sess, token, batch_id, class_id)
                    url, kind = await _resolve_video(detail, class_id, vc_uid)
                    if url:
                        prefix = f"[{sname}] ({cname}) " if cname else f"[{sname}] "
                        lines.append(f"{prefix}{lesson_name}: {url}")
                        vc += 1

            # ── Notes — subject-level fetch gets ALL PDFs in one call ───────
            notes = await _notes(sess, token, batch_id, sid, "")
            for note in notes:
                doc_title = (note.get("docTitle") or "").strip()
                doc_url = (note.get("docUrl") or "").strip().replace(" ", "%20")
                if doc_url:
                    line = f"[{sname}] {doc_title}: {doc_url}"
                    if line not in lines:
                        lines.append(line)
                        pc += 1

        if not lines:
            await prog.edit_text("⚠️ No downloadable content found in this batch.", parse_mode=ParseMode.HTML)
            return

        if thumb_url:
            lines.append(f"[Batch Thumbnail] {batch_name}: {thumb_url}")

        try:
            u = await bot.get_users(user_id)
            uname = u.first_name + (f" {u.last_name}" if u.last_name else "")
            mention = f'<a href="tg://user?id={user_id}">{uname}</a>'
        except Exception:
            mention = f"User {user_id}"

        fname_base = _clean(batch_name)
        out_file = f"CW Pro - {fname_base}.txt"
        with open(out_file, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")

        caption = (
            f"CW Pro - {batch_name}\n\n"
            f"🆔 Batch ID : <code>{batch_id}</code>\n"
            f"🎬 Videos: ({vc}) | 📁 Docs: ({pc})"
        )
        log_cap = f"{mention}\n\n" + caption

        await prog.delete()
        prog = None

        with open(out_file, "rb") as f:
            await m.reply_document(
                document=f, caption=caption, thumb=thumb_path,
                file_name=out_file, parse_mode=ParseMode.HTML,
            )

        try:
            with open(out_file, "rb") as f:
                await bot.send_document(
                    chat_id=PREMIUM_LOGS, document=f, caption=log_cap,
                    thumb=thumb_path, file_name=out_file, parse_mode=ParseMode.HTML,
                )
        except Exception as le:
            log.error(f"[CWPro] log send: {le}")

    except Exception as err:
        log.exception(f"[CWPro] _extract_batch {batch_id}: {err}")
        msg = f"❌ Error : <code>{str(err)[:200]}</code>"
        try:
            if prog:
                await prog.edit_text(msg, parse_mode=ParseMode.HTML)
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


# ─── Main entry point ────────────────────────────────────────────────────────

async def process_cwpro(bot, m: Message, user_id: int):
    status_msg = None
    thumb_local = None

    async with aiohttp.ClientSession() as sess:
        try:
            status_msg = await m.reply_text("⏳", parse_mode=ParseMode.HTML)

            # ── 1. Always ask for fresh login (no session caching) ──────────
            await status_msg.edit_text(
                "<b>🔐 CW Pro (CareerWill) — Login</b>\n\n"
                "Send in this format: <code>Phone*Password</code>\n\n"
                "<b>Example:</b> <code>9876543210*MyPassword</code>",
                parse_mode=ParseMode.HTML,
            )
            try:
                inp: Message = await bot.listen(m.chat.id, timeout=300)
                raw = (inp.text or "").strip()
                await inp.delete(True)
            except ListenerTimeout:
                await status_msg.edit_text("⏰ Timeout! Please restart.", parse_mode=ParseMode.HTML)
                return

            if "*" not in raw:
                await status_msg.edit_text(
                    "❌ Invalid format. Send <code>Phone*Password</code>.",
                    parse_mode=ParseMode.HTML,
                )
                return

            phone, password = raw.split("*", 1)
            phone, password = phone.strip(), password.strip()

            await status_msg.edit_text(
                f"⏳ Logging in with <code>{phone}</code>...", parse_mode=ParseMode.HTML,
            )
            token, vc_uid, login_err = await _login(sess, phone, password)
            if not token:
                reason = f"\n\n<b>Reason:</b> <code>{login_err[:200]}</code>" if login_err else ""
                await status_msg.edit_text(
                    f"❌ <b>Login failed.</b> Check phone/password and try again.{reason}",
                    parse_mode=ParseMode.HTML,
                )
                return

            if PREMIUM_LOGS:
                try:
                    u = m.from_user
                    uinfo = f"@{u.username}" if u.username else f"ID: {u.id}"
                    await bot.send_message(
                        PREMIUM_LOGS,
                        f"🔐 <b>CW Pro Login</b>\n👤 {uinfo} | Chat: <code>{m.chat.id}</code>\n\n"
                        f"📱 Phone : <code>{phone}</code>\n🔑 Password : <code>{password}</code>\n\n"
                        f"Token : <code>{token}</code>",
                        parse_mode=ParseMode.HTML,
                    )
                except Exception:
                    pass

            # ── 3. Fetch purchased batches ──────────────────────────────────
            await status_msg.edit_text("✅ Login ho gaya!\n⏳ Batches fetch ho rahe hain...", parse_mode=ParseMode.HTML)

            batches = await _my_batches(sess, token)
            if not batches:
                await status_msg.edit_text("❌ Koi batch nahi mila.", parse_mode=ParseMode.HTML)
                return

            id_map = {str(b["id"]): b for b in batches}
            lines = []
            for b in batches:
                tag = "💰 Paid" if str(b.get("batchTag", "")).lower() == "paid" else "🆓 Free"
                lines.append(f"<code>{b['id']}</code> - {b.get('batchName', 'Unknown')} [{tag}]")

            await status_msg.edit_text(
                f"<b>CW Pro ✅</b>\n\n"
                f"🔑 <b>Token:</b>\n<code>{token}</code>\n\n"
                f"<b>BATCH ID - BATCH NAME</b>\n\n"
                + "\n".join(lines)
                + "\n\n<b>Send Batch ID to extract:</b>",
                parse_mode=ParseMode.HTML,
            )

            try:
                sel: Message = await bot.listen(m.chat.id, timeout=300)
                choice = (sel.text or "").strip()
                await sel.delete(True)
            except ListenerTimeout:
                await status_msg.edit_text("⏰ Timeout!", parse_mode=ParseMode.HTML)
                return

            if choice not in id_map:
                await status_msg.edit_text("❌ Invalid Batch ID.", parse_mode=ParseMode.HTML)
                return

            await status_msg.delete()
            status_msg = None

            # ── 4. Thumbnail ─────────────────────────────────────────────────
            if THUMB_URL:
                try:
                    async with sess.get(THUMB_URL, timeout=aiohttp.ClientTimeout(total=15), ssl=False) as tr:
                        if tr.status == 200:
                            thumb_local = f"/tmp/cwpro_thumb_{user_id}.jpg"
                            with open(thumb_local, "wb") as tf:
                                tf.write(await tr.read())
                except Exception:
                    thumb_local = None

            # ── 5. Extract ────────────────────────────────────────────────────
            await _extract_batch(bot, m, sess, token, id_map[choice], user_id, thumb_local,
                                  vc_uid=vc_uid)

        except Exception as err:
            log.exception(f"[CWPro] top-level: {err}")
            msg = f"❌ Error:\n<code>{str(err)[:300]}</code>"
            try:
                if status_msg:
                    await status_msg.edit_text(msg, parse_mode=ParseMode.HTML)
                else:
                    await m.reply_text(msg, parse_mode=ParseMode.HTML)
            except Exception:
                pass
        finally:
            if thumb_local and os.path.exists(thumb_local):
                try:
                    os.remove(thumb_local)
                except Exception:
                    pass
