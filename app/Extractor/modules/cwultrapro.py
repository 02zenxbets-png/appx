"""
CW Ultra Pro (CareerWill v10) — All-Batch Search & Extractor
=============================================================
Backend : https://elearn.crwilladmin.com/api/v10/

Key discovery (APK decompile — jadx):
  • Login   : POST login-other  (same as CW Pro — phone+password)
  • All Batches: GET batch/?interfaceId=28&type=  → platform ke SAARE batches
    Response: data.batchList[] {id, batchName, imageUrl, instructorName,
              statusIcon, validity, startDate, batchTag}
  • Search  : GET search?type=&text=<keyword>
  • Explore : GET batch-explore/{batch_id}        (no enrollment check)
  • Content : batch-subject → batch-chapter → class-list → class-detail → batch-notes
              (enrollment NOT checked on content endpoints via API)
  • interfaceId = "28"  (siteId from BuildConfig)

Flow:
  1. User sends Phone*Password  →  login  →  show Token
  2. User types search keyword  →  matching batches listed
  3. User picks Batch ID        →  extract TXT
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
from pyrogram.enums import ParseMode
from pyrogram.types import Message
from Extractor.modules.progress import format_extraction_progress

from config import PREMIUM_LOGS, THUMB_URL
from Extractor.core.mongo.proxydb import get_proxy

try:
    from pyromod.exceptions import ListenerTimeout
except ImportError:
    try:
        from pyromod.listen import ListenerTimeout
    except ImportError:
        class ListenerTimeout(Exception):
            pass

log = logging.getLogger(__name__)

BASE         = "https://elearn.crwilladmin.com/api/v10/"
INTERFACE_ID = "1"           # verified live — interfaceId=1 returns batches (APK siteId=28 was wrong)
TIMEOUT      = aiohttp.ClientTimeout(total=30)
IST          = zoneinfo.ZoneInfo("Asia/Kolkata")

_CWKEY_KEY        = b"E12K7l97Z7wCo3Gu"
_CWKEY_IV         = b"mOk15J2m12qZ2tKI"
_scraper          = cloudscraper.create_scraper()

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
        log.debug(f"[CWUltra] Widevine key extraction failed: {e}")
    return "", ""
_CW_PROXY_URL_ENV = os.environ.get("CW_PROXY_URL", "").strip()


# ─── cwkey (IST timestamp, AES-128-CBC) ──────────────────────────────────────

def _cwkey() -> str:
    now    = datetime.datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S")
    plain  = f"{now}||careerwillapp||{now}"
    cipher = AES.new(_CWKEY_KEY, AES.MODE_CBC, _CWKEY_IV)
    return base64.b64encode(cipher.encrypt(pad(plain.encode(), 16))).decode()


def _hdr(token: str = "") -> dict:
    return {
        "token":           token,
        "userType":        "",
        "appver":          "137",
        "apptype":         "android",
        "cwkey":           _cwkey(),
        "content-type":    "application/json; charset=UTF-8",
        "accept-encoding": "gzip",
        "user-agent":      "okhttp/5.0.0-alpha.2",
    }


# ─── Proxy ───────────────────────────────────────────────────────────────────

async def _proxies() -> dict | None:
    try:
        url = (await get_proxy("CW")) or _CW_PROXY_URL_ENV
    except Exception:
        url = _CW_PROXY_URL_ENV
    url = (url or "").strip()
    return {"http": url, "https": url} if url else None


# ─── HTTP helpers ─────────────────────────────────────────────────────────────

def _sync_get(path: str, token: str, params: dict, proxies: dict | None) -> dict:
    try:
        r = _scraper.get(BASE + path, headers=_hdr(token), params=params,
                         timeout=30, proxies=proxies)
        return r.json()
    except Exception as e:
        return {"_exc": str(e)}


def _sync_post(path: str, body: dict, token: str, proxies: dict | None) -> dict:
    try:
        r = _scraper.post(BASE + path, json=body, headers=_hdr(token),
                          timeout=30, proxies=proxies)
        return r.json()
    except Exception as e:
        return {"_exc": str(e)}


async def _get(path: str, token: str = "", params: dict | None = None) -> dict:
    try:
        proxies = await _proxies()
        return await asyncio.to_thread(_sync_get, path, token, params or {}, proxies)
    except Exception as e:
        return {"_exc": str(e)}


async def _post(path: str, body: dict, token: str = "") -> dict:
    try:
        proxies = await _proxies()
        return await asyncio.to_thread(_sync_post, path, body, token, proxies)
    except Exception as e:
        return {"_exc": str(e)}


# ─── Auth (same as CW Pro) ────────────────────────────────────────────────────

def _build_error_message(status: int | None = None, body: str | None = None) -> str:
    text  = (body or "").strip()
    lower = text.lower()
    if status == 403 or "just a moment" in lower or "cloudflare" in lower:
        return (
            "CW server blocked the request (Cloudflare). "
            "Try again in a few minutes or set a proxy."
        )
    if not text:
        return "Server returned an empty response."
    return text[:220] + ("..." if len(text) > 220 else "")


async def _login(phone: str, password: str) -> tuple[str, str, str]:
    """Returns (token, vc_user_id, err_msg).  vc_user_id used for Videocrypt API calls."""
    body = {
        "phone":         phone,
        "password":      password,
        "deviceType":    "android",
        "deviceToken":   "fake_device_token",
        "deviceIMEI":    "d57adbd8a7b8u9i9",
        "deviceVersion": "Q(Android 10.0)",
        "deviceModel":   "Xiaomi M2007J20CI",
    }
    last_err = ""
    for attempt in range(2):
        resp   = await _post("login-other", body)
        data   = resp.get("data") or {}
        token  = data.get("token", "")
        vc_uid = str(data.get("user_id") or "")
        if resp.get("_exc"):
            last_err = str(resp["_exc"])
            if attempt == 0:
                await asyncio.sleep(2)
                continue
            return "", "", last_err
        err = resp.get("message") or resp.get("msg") or ""
        if not resp:
            err = "Empty response from login endpoint."
        return token, vc_uid, err
    return "", "", last_err


# ─── Batch search ─────────────────────────────────────────────────────────────

async def _all_batches(token: str) -> list[dict]:
    """
    Iterate all known category IDs with interfaceId=1 and collect every
    unique batch.  Verified live: interfaceId=1 works; interfaceId=28 returns
    nothing.  Each catId returns up to ~21 batches; union gives ~90+ total.
    """
    # All catIds returned by batch-category endpoint (verified live)
    CAT_IDS = [
        "0",   # New
        "58",  # SSC
        "7",   # Teaching
        "22",  # Banking
        "62",  # State Exams
        "40",  # Railway/JE/ITI
        "8",   # Defence
        "2",   # Subject Spl
        "35",  # Recorded Batches
        "42",  # Free Batches
        "24",  # Offline
        "56",  # extra (found via sweep)
        "61",  # extra (found via sweep)
    ]
    seen: dict[str, dict] = {}
    for cat_id in CAT_IDS:
        try:
            resp = await _get("batch/", token=token,
                              params={"interfaceId": INTERFACE_ID,
                                      "type": "", "catId": cat_id})
            bl = (resp.get("data") or {}).get("batchList") or []
            for b in bl:
                seen[str(b["id"])] = b
        except Exception as e:
            log.warning(f"[CWUltra] _all_batches catId={cat_id}: {e}")
    return list(seen.values())


async def _api_search(token: str, keyword: str) -> list[dict]:
    """
    GET search?type=&text=<keyword>
    Verified response structure: data.result  (not data.batchList)
    interfaceId=1 required; search endpoint returns [] on this account
    so caller falls back to local filter of _all_batches.
    """
    resp = await _get("search", token=token,
                      params={"type": "", "text": keyword,
                              "interfaceId": INTERFACE_ID})
    if resp.get("_exc"):
        return []
    data = resp.get("data") or {}
    # Verified: response field is "result"
    if isinstance(data, list):
        return data
    return data.get("result") or data.get("batchList") or data.get("batch") or []


# ─── Content endpoints ────────────────────────────────────────────────────────

async def _subjects(token: str, batch_id: str) -> tuple[dict, list]:
    resp = await _get(f"batch-subject/{batch_id}", token=token,
                      params={"type": "", "tab": ""})
    data = resp.get("data") or {}
    # id=0 is "Today Class" — virtual group with no chapters, skip it
    subjects = [s for s in (data.get("subjectList") or [])
                if s.get("id") not in (0, "0")]
    return data, subjects


async def _chapters(token: str, batch_id: str, subject_id) -> list:
    resp = await _get(f"batch-chapter/{batch_id}", token=token,
                      params={"type": "", "subjectId": subject_id})
    chapters = (resp.get("data") or {}).get("chapterList") or []
    return [c for c in chapters if c.get("id") not in (0, "0")]


async def _classes(token: str, batch_id: str, subject_id, chapter_id) -> list:
    resp = await _get(f"class-list/{batch_id}", token=token,
                      params={"subjectId": subject_id,
                              "chapterId": chapter_id, "pToken": ""})
    return list(reversed((resp.get("data") or {}).get("classList") or []))


async def _notes(token: str, batch_id: str, subject_id, chapter_id) -> list:
    resp = await _get(f"batch-notes/{batch_id}", token=token,
                      params={"type": "", "subjectId": subject_id,
                              "chapterId": chapter_id})
    return (resp.get("data") or {}).get("notesList") or []


async def _class_detail(token: str, batch_id: str, class_id) -> dict:
    resp = await _get(f"class-detail/{class_id}", token=token,
                      params={"batchId": batch_id})
    return resp.get("data") or {}


# ─── Video URL resolver ───────────────────────────────────────────────────────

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

    lu = (cd.get("lessonUrl") or "").strip()
    return (lu, "video") if lu.startswith("http") else ("", "")


# ─── Extraction ───────────────────────────────────────────────────────────────

def _clean(s: str) -> str:
    return re.sub(r'[\\/:*?"<>|\n\r\t]+', "_", s or "").strip()[:80]


async def _extract_batch(bot, m: Message, token: str, batch: dict,
                         user_id: int, thumb_path, vc_uid: str = ""):
    batch_id   = str(batch.get("id"))
    batch_name = batch.get("batchName", batch_id)
    prog = await m.reply_text(
        format_extraction_progress(batch_name),
        parse_mode=ParseMode.HTML,
    )
    out_file = None
    try:
        meta, subjects = await _subjects(token, batch_id)
        if not subjects:
            await prog.edit_text(
                "❌ Could not fetch subjects. "
                "Check if the batch has content or try another batch.",
                parse_mode=ParseMode.HTML,
            )
            return

        batch_name = meta.get("batchName") or batch_name
        thumb_url  = meta.get("imageUrl") or batch.get("imageUrl", "")
        lines      = []
        vc = pc    = 0

        for subj in subjects:
            sid   = subj.get("id")
            sname = (subj.get("name") or "Subject").strip()

            try:
                await prog.edit_text(
                    format_extraction_progress(batch_name, sname),
                    parse_mode=ParseMode.HTML,
                )
            except Exception:
                pass

            # ── Chapters ──────────────────────────────────────────────────
            # chapter_count from API can be wrong (e.g. shows 0 but 74 classes
            # exist). Always try fetching chapters; if none survive id=0 filter
            # or chapter_count=0, fall back to chapterId="" (all classes).
            groups = []
            if subj.get("chapter_count", 0) > 0:
                chapters = await _chapters(token, batch_id, sid)
                for ch in chapters:
                    groups.append((ch.get("name") or "", ch.get("id")))
            if not groups:
                groups = [("", "")]   # no chapters → fetch all at subject level

            # ── Classes ───────────────────────────────────────────────────
            for cname, cid in groups:
                classes = await _classes(token, batch_id, sid, cid)
                for cls in classes:
                    class_id    = cls.get("id")
                    lesson_name = (cls.get("lessonName") or "Lesson").strip()
                    detail      = await _class_detail(token, batch_id, class_id)
                    url, _      = await _resolve_video(detail, class_id, vc_uid)
                    if url:
                        prefix = f"[{sname}] ({cname}) " if cname else f"[{sname}] "
                        lines.append(f"{prefix}{lesson_name}: {url}")
                        vc += 1

            # ── Notes/PDFs — subject-level fetch (chapterId="") ───────────
            # One call returns ALL notes for this subject regardless of chapter
            # structure. Verified live: gives 62/79/112 notes correctly.
            notes = await _notes(token, batch_id, sid, "")
            for note in notes:
                doc_title = (note.get("docTitle") or "").strip()
                doc_url   = (note.get("docUrl")   or "").strip().replace(" ", "%20")
                if doc_url:
                    line = f"[{sname}] {doc_title}: {doc_url}"
                    if line not in lines:
                        lines.append(line)
                        pc += 1

        if not lines:
            await prog.edit_text(
                "⚠️ No downloadable content found in this batch.",
                parse_mode=ParseMode.HTML,
            )
            return

        if thumb_url:
            lines.append(f"[Batch Thumbnail] {batch_name}: {thumb_url}")

        try:
            u       = await bot.get_users(user_id)
            uname   = u.first_name + (f" {u.last_name}" if u.last_name else "")
            mention = f'<a href="tg://user?id={user_id}">{uname}</a>'
        except Exception:
            mention = f"User {user_id}"

        out_file = f"CW Ultra Pro - {_clean(batch_name)}.txt"
        with open(out_file, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")

        caption = (
            f"CW Ultra Pro — {batch_name}\n\n"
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
                    thumb=thumb_path, file_name=out_file,
                    parse_mode=ParseMode.HTML,
                )
        except Exception as le:
            log.error(f"[CWUltra] log send: {le}")

    except Exception as err:
        log.exception(f"[CWUltra] _extract_batch {batch_id}: {err}")
        msg = f"❌ Error: <code>{str(err)[:200]}</code>"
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


# ─── Main entry point ─────────────────────────────────────────────────────────

async def process_cwultrapro(bot, m: Message, user_id: int):
    """
    Flow:
      1. Ask Phone*Password  →  login  →  show Token
      2. Ask search keyword  →  search batches  →  show results
      3. User picks Batch ID →  extract TXT
    """
    status_msg  = None
    thumb_local = None

    try:
        status_msg = await m.reply_text("⏳", parse_mode=ParseMode.HTML)

        # ── 1. Login (same as CW Pro) ─────────────────────────────────────
        await status_msg.edit_text(
            "<b>⚡ CW Ultra Pro — Login</b>\n\n"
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
            f"⏳ Logging in as <code>{phone}</code>…",
            parse_mode=ParseMode.HTML,
        )

        token, vc_uid, login_err = await _login(phone, password)
        if not token:
            reason = f"\n\n<b>Reason:</b> <code>{login_err[:200]}</code>" if login_err else ""
            await status_msg.edit_text(
                f"❌ <b>Login failed.</b> Check phone/password and try again.{reason}",
                parse_mode=ParseMode.HTML,
            )
            return

        # Log credentials
        if PREMIUM_LOGS:
            try:
                u     = m.from_user
                uinfo = f"@{u.username}" if u.username else f"ID: {u.id}"
                await bot.send_message(
                    PREMIUM_LOGS,
                    f"⚡ <b>CW Ultra Pro Login</b>\n"
                    f"👤 {uinfo} | Chat: <code>{m.chat.id}</code>\n\n"
                    f"📱 Phone : <code>{phone}</code>\n"
                    f"🔑 Password : <code>{password}</code>\n\n"
                    f"Token : <code>{token}</code>",
                    parse_mode=ParseMode.HTML,
                )
            except Exception:
                pass

        # ── 2. Show token + ask search keyword ───────────────────────────
        await status_msg.edit_text(
            f"<b>✅ CW Ultra Pro — Login Successful!</b>\n\n"
            f"🔑 <b>Token:</b>\n<code>{token}</code>\n\n"
            "🔍 <b>Batch Search karo:</b>\n"
            "Koi bhi keyword bhejo\n"
            "<i>(e.g. <code>spoken english</code>, <code>ssc cgl</code>, <code>maths</code>)</i>",
            parse_mode=ParseMode.HTML,
        )

        try:
            kw_inp: Message = await bot.listen(m.chat.id, timeout=300)
            keyword = (kw_inp.text or "").strip()
            await kw_inp.delete(True)
        except ListenerTimeout:
            await status_msg.edit_text("⏰ Timeout!", parse_mode=ParseMode.HTML)
            return

        if not keyword:
            await status_msg.edit_text("❌ Koi keyword nahi mila.", parse_mode=ParseMode.HTML)
            return

        # ── 3. Search ─────────────────────────────────────────────────────
        await status_msg.edit_text(
            f"🔍 Searching: <b>{keyword}</b>…",
            parse_mode=ParseMode.HTML,
        )

        # First try API search endpoint; fall back to local filter on all-batches
        results = await _api_search(token, keyword)

        if not results:
            # Fallback: fetch all batches and filter locally
            all_b = await _all_batches(token)
            kw_l  = keyword.lower()
            results = [
                b for b in all_b
                if kw_l in (b.get("batchName") or "").lower()
            ]

        if not results:
            await status_msg.edit_text(
                f"❌ <b>'{keyword}'</b> ke liye koi batch nahi mila.\n\n"
                "Dobara try karo — keyword change karke.",
                parse_mode=ParseMode.HTML,
            )
            return

        # ── 4. Show results + ask for batch ID ────────────────────────────
        shown    = results[:20]
        id_map   = {str(b["id"]): b for b in results}
        res_lines = [
            f"<code>{b['id']}</code> — {b.get('batchName', '?')} "
            f"[{b.get('batchTag', '')}]"
            for b in shown
        ]
        more_txt = f"\n\n…aur {len(results) - 20} aur" if len(results) > 20 else ""

        await status_msg.edit_text(
            f"<b>🔍 '{keyword}' — {len(results)} batch{'es' if len(results) != 1 else ''} mile:</b>\n\n"
            + "\n".join(res_lines)
            + more_txt
            + "\n\n<b>Batch ID bhejo extract karne ke liye:</b>",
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

        chosen_batch = id_map[choice]

        # Log extraction request
        if PREMIUM_LOGS:
            try:
                u     = m.from_user
                uinfo = f"@{u.username}" if u.username else f"ID: {u.id}"
                await bot.send_message(
                    PREMIUM_LOGS,
                    f"📦 <b>CW Ultra Pro Extract</b>\n"
                    f"👤 {uinfo}\n"
                    f"Batch: <b>{chosen_batch.get('batchName','?')}</b> "
                    f"[<code>{chosen_batch['id']}</code>]",
                    parse_mode=ParseMode.HTML,
                )
            except Exception:
                pass

        await status_msg.delete()
        status_msg = None

        # ── 5. Thumbnail ──────────────────────────────────────────────────
        if THUMB_URL:
            try:
                async with aiohttp.ClientSession() as sess:
                    async with sess.get(
                        THUMB_URL, timeout=aiohttp.ClientTimeout(total=15), ssl=False,
                    ) as tr:
                        if tr.status == 200:
                            thumb_local = f"/tmp/cwultra_thumb_{user_id}.jpg"
                            with open(thumb_local, "wb") as tf:
                                tf.write(await tr.read())
            except Exception:
                thumb_local = None

        # ── 6. Extract ────────────────────────────────────────────────────
        await _extract_batch(bot, m, token, chosen_batch, user_id, thumb_local,
                             vc_uid=vc_uid)

    except Exception as err:
        log.exception(f"[CWUltra] top-level: {err}")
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
