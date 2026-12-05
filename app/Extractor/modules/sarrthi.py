"""
Sarrathi IAS Pro — OTP Login + Batch Extractor
===============================================
Backend : Physics Wallah API (api.penpencil.co)
Auth    : OTP login via PW API with subOrgId SUB-PWSI017
Data    : v1/batches/{batchId}/subjects (entry._id) →
          v2/batches/{batchId}/subject/{entry_id}/contents?contentType=videos|notes →
          v1/batches/{batchId}/subject/{entry_id}/schedule/{schedId}/schedule-details (for PDF URLs)

KEY: Use entry _id (batch-subject document _id), NOT subjectId._id
     Video URL: item.url OR cloudfront.net/{videoDetails._id}/master.mpd
     Notes URL: schedule-details → homeworkIds[].attachmentIds[].baseUrl+key

Flow:
  1. Check MongoDB for saved token → refresh if found
  2. If no token → ask mobile → send OTP → verify → save token
  3. Ask for Batch ID (from sarrthiias.com URL)
  4. Fetch subjects → contents → build TXT → upload
"""

import asyncio
import base64
import json
import logging
import os
import re
import time

import aiohttp
from pyrogram.enums import ParseMode
from pyrogram.types import Message

from Extractor import app
from Extractor.modules.progress import ProgressReporter, format_extraction_progress
from config import PREMIUM_LOGS, THUMB_URL

try:
    from pyromod.exceptions import ListenerTimeout
except ImportError:
    try:
        from pyromod.listen import ListenerTimeout
    except ImportError:
        class ListenerTimeout(Exception):
            pass

log = logging.getLogger(__name__)

BASE_URL    = "https://api.penpencil.co"
ORG_ID      = "69257fd7f23cf1245c04b33b"
SUB_ORG_ID  = "SUB-PWSI017"
CLIENT_ID   = "system-admin"
CLIENT_SECRET = "KjPXuAVfC5xbmgreETNMaL7z"

TIMEOUT = aiohttp.ClientTimeout(total=30)

_HDR = {
    "Content-Type": "application/json",
    "Accept":       "application/json",
    "client-id":    CLIENT_ID,
    "client-version": "100",
    "client-type":  "WEB",
    "sub-org-id":   SUB_ORG_ID,
    "User-Agent":   (
        "Mozilla/5.0 (Linux; Android 12; Pixel 6) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Mobile Safari/537.36"
    ),
}


# ─── Auth helpers ──────────────────────────────────────────────────────────────

async def _send_otp(sess: aiohttp.ClientSession, mobile: str) -> bool:
    try:
        async with sess.post(
            f"{BASE_URL}/v3/users/get-otp",
            json={"username": mobile, "countryCode": "+91",
                  "organizationId": ORG_ID, "smsType": 1},
            headers=_HDR, timeout=TIMEOUT, ssl=False,
        ) as r:
            d = await r.json(content_type=None)
            return d.get("success", False)
    except Exception as e:
        log.error(f"[SARRTHI] send_otp error: {e}")
        return False


async def _verify_otp(sess: aiohttp.ClientSession, mobile: str, otp: str):
    """Returns (access_token, refresh_token) or (None, None)."""
    try:
        async with sess.post(
            f"{BASE_URL}/v3/oauth/token",
            json={
                "username":       mobile,
                "otp":            otp,
                "organizationId": ORG_ID,
                "client_id":      CLIENT_ID,
                "client_secret":  CLIENT_SECRET,
                "grant_type":     "otp",
                "latitude":       0,
                "longitude":      0,
            },
            headers=_HDR, timeout=TIMEOUT, ssl=False,
        ) as r:
            d = await r.json(content_type=None)
            if d.get("success") and d.get("data"):
                return d["data"].get("access_token"), d["data"].get("refresh_token")
            err = d.get("message", "Unknown error")
            log.warning(f"[SARRTHI] verify_otp failed: {err}")
            return None, None
    except Exception as e:
        log.error(f"[SARRTHI] verify_otp error: {e}")
        return None, None


async def _refresh_token(sess: aiohttp.ClientSession, refresh_token: str):
    """Returns (new_access_token, new_refresh_token) or (None, None)."""
    try:
        async with sess.post(
            f"{BASE_URL}/v3/oauth/refresh-token",
            json={
                "refresh_token": refresh_token,
                "organizationId": ORG_ID,
                "client_id":     CLIENT_ID,
                "client_secret": CLIENT_SECRET,
                "grant_type":    "refresh_token",
            },
            headers=_HDR, timeout=TIMEOUT, ssl=False,
        ) as r:
            d = await r.json(content_type=None)
            if d.get("success") and d.get("data"):
                return d["data"].get("access_token"), d["data"].get("refresh_token")
            return None, None
    except Exception as e:
        log.error(f"[SARRTHI] refresh_token error: {e}")
        return None, None


# ─── API helpers ───────────────────────────────────────────────────────────────

def _auth_hdr(token: str) -> dict:
    h = dict(_HDR)
    h["Authorization"] = f"Bearer {token}"
    return h


async def _get_batch_name(sess, batch_id: str, token: str) -> str:
    try:
        async with sess.get(
            f"{BASE_URL}/v3/batches/{batch_id}/details",
            headers=_auth_hdr(token), timeout=TIMEOUT, ssl=False,
        ) as r:
            d = await r.json(content_type=None)
            b = d.get("data", {})
            return b.get("name", "Sarrathi IAS Batch").strip()
    except Exception as e:
        log.error(f"[SARRTHI] get_batch_name error: {e}")
        return "Sarrathi IAS Batch"


async def _get_subjects(sess, batch_id: str, token: str) -> list:
    """
    Returns list of {"id": entry_id, "name": subject_name}.
    IMPORTANT: use entry _id (batch-subject doc), NOT subjectId._id.
    entry _id is what v2/contents endpoint actually accepts.
    """
    subjects = []
    page = 1
    while True:
        try:
            async with sess.get(
                f"{BASE_URL}/v1/batches/{batch_id}/subjects?page={page}",
                headers=_auth_hdr(token), timeout=TIMEOUT, ssl=False,
            ) as r:
                d = await r.json(content_type=None)
        except Exception as e:
            log.error(f"[SARRTHI] get_subjects error: {e}")
            break

        data = d.get("data", [])
        if not data:
            break

        for s in data:
            # entry_id = batch-subject document _id (NOT subjectId._id)
            entry_id = s.get("_id", "")
            sid_obj  = s.get("subjectId") or {}
            name     = (sid_obj.get("name") or s.get("subject") or "Unknown") \
                       if isinstance(sid_obj, dict) else "Unknown"
            if entry_id:
                subjects.append({"id": entry_id, "name": name})

        if len(data) < 20:
            break
        page += 1

    return subjects


async def _get_schedule_details(sess, batch_id: str, entry_id: str, sched_id: str, token: str) -> dict:
    """Fetch full schedule-details for one schedule item (for PDF URLs)."""
    try:
        async with sess.get(
            f"{BASE_URL}/v1/batches/{batch_id}/subject/{entry_id}/schedule/{sched_id}/schedule-details",
            headers=_auth_hdr(token), timeout=TIMEOUT, ssl=False,
        ) as r:
            d = await r.json(content_type=None)
            return d.get("data", {})
    except Exception as e:
        log.error(f"[SARRTHI] schedule_details error: {e}")
        return {}


async def _get_real_video_url(sess, vid_id: str, token: str) -> str:
    """
    Call /v1/videos/{vid_id} to get the actual playable videoUrl (UUID-format cloudfront URL).
    Returns empty string on failure.
    """
    try:
        async with sess.get(
            f"{BASE_URL}/v1/videos/{vid_id}",
            headers=_auth_hdr(token), timeout=TIMEOUT, ssl=False,
        ) as r:
            d = await r.json(content_type=None)
            return (d.get("data") or {}).get("videoUrl", "").strip()
    except Exception as e:
        log.error(f"[SARRTHI] get_real_video_url({vid_id}) error: {e}")
        return ""


async def _fetch_page_with_retry(sess, url: str, token: str, sem, label: str) -> list:
    """
    Fetch one page of contents with 429 backoff + semaphore.
    Returns data list or None (signals stop pagination).
    Returns [] on empty page (also signals stop).
    """
    for attempt in range(4):
        try:
            async with sem:
                async with sess.get(
                    url, headers=_auth_hdr(token), timeout=TIMEOUT, ssl=False,
                ) as r:
                    status = r.status
                    d = await r.json(content_type=None)
        except Exception as e:
            log.error(f"[SARRTHI] {label} attempt {attempt+1}: {e}")
            await asyncio.sleep(2 ** attempt)
            continue

        if status == 429:
            wait = 2 * (attempt + 1)   # 2s, 4s, 6s, 8s — short and recoverable
            log.warning(f"[SARRTHI] 429 on {label}, waiting {wait}s")
            await asyncio.sleep(wait)
            continue

        data = d.get("data")
        if not isinstance(data, list):
            wait = 2 * (attempt + 1)
            log.warning(f"[SARRTHI] unexpected data on {label}, waiting {wait}s")
            await asyncio.sleep(wait)
            continue

        return data

    log.error(f"[SARRTHI] {label}: all retries failed")
    return None


async def _get_video_contents(sess, batch_id: str, entry_id: str,
                               token: str, sem) -> list:
    """
    Fetch all video content items for a subject.
    Collects all pages with 429-aware retry, sorts by date ascending,
    then resolves each video URL one-by-one (sequential) to avoid rate limiting.
    Returns list of {"name", "url", "sched_id"}.
    """
    raw_items = []
    for page in range(1, 50):
        url = (f"{BASE_URL}/v2/batches/{batch_id}/subject/{entry_id}/contents"
               f"?page={page}&contentType=videos")
        data = await _fetch_page_with_retry(sess, url, token, sem, f"videos p{page}")
        if data is None or not data:
            break
        raw_items.extend(data)

    raw_items.sort(key=lambda x: x.get("date", "") or "")

    items = []
    for item in raw_items:
        topic   = item.get("topic", "").strip() or "Video"
        raw_url = (item.get("url") or "").strip()
        vd      = item.get("videoDetails") or {}
        vid_id  = vd.get("id") or vd.get("_id", "")

        url = raw_url
        if not url and vid_id:
            url = await _get_real_video_url(sess, vid_id, token)

        items.append({
            "name":     topic,
            "url":      url,
            "sched_id": item.get("_id", ""),
        })

    return items


async def _fetch_content_pdfs(sess, batch_id: str, entry_id: str,
                               content_type: str, token: str, sem) -> list:
    """
    Fetch all PDF items from any contentType (notes / DppNotes / etc.).
    Collects all pages with 429-aware retry, sorts by date, then resolves
    each PDF URL sequentially via schedule-details.
    Returns list of {"name": str, "url": str}.
    """
    raw_items = []
    for page in range(1, 50):
        url = (f"{BASE_URL}/v2/batches/{batch_id}/subject/{entry_id}/contents"
               f"?page={page}&contentType={content_type}")
        data = await _fetch_page_with_retry(sess, url, token, sem,
                                            f"{content_type} p{page}")
        if data is None or not data:
            break
        raw_items.extend(data)

    raw_items.sort(key=lambda x: x.get("date", "") or "")

    pdfs = []
    for item in raw_items:
        sched_id  = item.get("_id", "")
        topic     = (item.get("topic") or "").strip() or content_type
        pdf_found = False

        for hw in item.get("homeworkIds", []):
            for att in hw.get("attachmentIds", []):
                base = att.get("baseUrl", "")
                key  = att.get("key", "")
                name = att.get("name", hw.get("topic", topic)).strip()
                if base and key:
                    pdfs.append({"name": name, "url": base + key})
                    pdf_found = True

        if not pdf_found and sched_id:
            details = await _get_schedule_details(sess, batch_id, entry_id, sched_id, token)
            for hw in details.get("homeworkIds", []):
                for att in hw.get("attachmentIds", []):
                    base = att.get("baseUrl", "")
                    key  = att.get("key", "")
                    name = att.get("name", hw.get("topic", topic)).strip()
                    if base and key:
                        pdfs.append({"name": name, "url": base + key})

    return pdfs


# ─── TXT builder ───────────────────────────────────────────────────────────────

async def _build_txt(sess, batch_id: str, token: str, on_subject=None):
    batch_name = await _get_batch_name(sess, batch_id, token)
    subjects   = await _get_subjects(sess, batch_id, token)

    lines       = []
    video_count = 0
    pdf_count   = 0
    seen_urls   = set()

    # Semaphore: max 3 concurrent API calls to avoid rate limiting
    sem = asyncio.Semaphore(3)

    def add(label, name, url, typ, child_id=None):
        nonlocal video_count, pdf_count
        if not url or url in seen_urls:
            return
        seen_urls.add(url)
        if '.mpd' in url and child_id and batch_id:
            lines.append(f"({label}) {name}:{url}?&childId={child_id}&parentId={batch_id}")
        else:
            lines.append(f"({label}) {name}:{url}")
        if typ == "video":
            video_count += 1
        else:
            pdf_count += 1

    for sub in subjects:
        entry_id = sub["id"]
        sub_name = sub["name"]

        if on_subject:
            try:
                await on_subject(sub_name)
            except Exception:
                pass

        # ── BLOCK 1: All lecture videos ───────────────────────────────────────
        videos = await _get_video_contents(sess, batch_id, entry_id, token, sem)
        for item in videos:
            add(sub_name, item["name"], item["url"], "video", item.get("sched_id"))

        await asyncio.sleep(0.5)

        # ── BLOCK 2: All class notes PDFs ─────────────────────────────────────
        notes = await _fetch_content_pdfs(sess, batch_id, entry_id, "notes", token, sem)
        for np in notes:
            add(sub_name, np["name"], np["url"], "pdf")

        await asyncio.sleep(0.5)

        # ── BLOCK 3: All DPP PDFs ──────────────────────────────────────────────
        dpp_pdfs = await _fetch_content_pdfs(sess, batch_id, entry_id, "DppNotes", token, sem)
        for dp in dpp_pdfs:
            add(sub_name, dp["name"], dp["url"], "pdf")

        await asyncio.sleep(0.5)

        # ── BLOCK 4: DPP video solutions ───────────────────────────────────────
        dpp_vids_raw = []
        for page in range(1, 30):
            url = (f"{BASE_URL}/v2/batches/{batch_id}/subject/{entry_id}/contents"
                   f"?page={page}&contentType=DppVideos")
            data = await _fetch_page_with_retry(sess, url, token, sem,
                                                f"DppVideos p{page}")
            if data is None or not data:
                break
            dpp_vids_raw.extend(data)

        dpp_vids_raw.sort(key=lambda x: x.get("date", "") or "")

        for item in dpp_vids_raw:
            topic  = (item.get("topic") or "DPP Video Solution").strip()
            vd     = item.get("videoDetails") or {}
            vid_id = vd.get("id") or vd.get("_id", "")
            url    = (item.get("url") or "").strip()
            if not url and vid_id:
                url = await _get_real_video_url(sess, vid_id, token)
            add(sub_name, topic, url, "video", item.get("_id", ""))

        # 1s between subjects
        await asyncio.sleep(1.0)

    return "\n".join(lines), batch_name, video_count, pdf_count


# ─── Token verifier ────────────────────────────────────────────────────────────

def _check_token_valid(token: str) -> bool:
    """
    Decode JWT payload locally and check expiry.
    sarrthiias does not expose a verify-token endpoint,
    so we validate by decoding the JWT (no API call needed).
    """
    try:
        payload_b64 = token.split(".")[1]
        payload_b64 += "=" * (4 - len(payload_b64) % 4)
        payload = json.loads(base64.urlsafe_b64decode(payload_b64))
        exp = float(payload.get("exp", 0))
        return exp > time.time()
    except Exception as e:
        log.error(f"[SARRTHI] check_token_valid error: {e}")
        return False


# ─── Login flow ────────────────────────────────────────────────────────────────

async def _ensure_token(sess, client, message, user_id: int):
    """
    Returns access_token or None.
    Always asks fresh — no saved token used.
    - 10-digit number → OTP flow.
    - Long JWT string → validate and return.
    """
    # ── Ask: Number or Token ────────────────────────────────────────────────
    ask = await message.reply_text(
        "Send Number/Token To Get Login."
    )
    try:
        inp: Message = await client.listen(message.chat.id, timeout=300)
    except ListenerTimeout:
        await ask.delete()
        await message.reply_text("⏰ Timeout. Dobara try karein.")
        return None

    raw = inp.text.strip() if inp.text else ""
    await inp.delete()
    await ask.delete()

    # ── Phone number path ────────────────────────────────────────────────────
    if re.match(r"^\d{10}$", raw):
        mobile = raw
        wait = await message.reply_text("📤 OTP bhej raha hoon...")
        ok = await _send_otp(sess, mobile)
        if not ok:
            await wait.edit_text("❌ OTP bhejne mein error. Dobara try karein.")
            return None

        await wait.edit_text(f"Enter OTP Sent To : {mobile}")
        try:
            otp_inp: Message = await client.listen(message.chat.id, timeout=300)
        except ListenerTimeout:
            await wait.delete()
            await message.reply_text("⏰ Timeout. Dobara try karein.")
            return None

        otp = otp_inp.text.strip() if otp_inp.text else ""
        await otp_inp.delete()
        await wait.delete()

        if not re.match(r"^\d{4,6}$", otp):
            await message.reply_text("❌ Invalid OTP.")
            return None

        proc = await message.reply_text("🔄 Verifying...")
        acc, ref = await _verify_otp(sess, mobile, otp)
        await proc.delete()
        if not acc:
            await message.reply_text("❌ OTP galat hai ya expire ho gaya.")
            return None

        return acc

    # ── Direct token path ────────────────────────────────────────────────────
    if len(raw) >= 50:
        if not _check_token_valid(raw):
            await message.reply_text("❌ Token expire ho gaya. Fresh token copy karein.")
            return None
        return raw

    await message.reply_text("❌ Invalid input. 10-digit number ya valid token bhejein.")
    return None


# ─── Main entry point ──────────────────────────────────────────────────────────

async def process_sarrthi_pro(client, message, user_id: int):
    async with aiohttp.ClientSession() as sess:
        # Step 1: Login / refresh
        token = await _ensure_token(sess, client, message, user_id)
        if not token:
            return

        if PREMIUM_LOGS:
            try:
                u = message.from_user
                uinfo = f"@{u.username}" if u.username else f"ID: {u.id}"
                await client.send_message(
                    PREMIUM_LOGS,
                    f"🔐 <b>Sarrthiias Login</b>\n👤 {uinfo} | Chat: <code>{message.chat.id}</code>\n\n<code>{token}</code>",
                    parse_mode=ParseMode.HTML,
                )
            except Exception:
                pass

        # Step 2: Ask Batch Link/ID
        ask2 = await message.reply_text(
            "<b>Send Batch Link/ID For Extracting.</b>\n\n"
            "Eg. https://sarrthiias.com/study-v2/batches/6a0d3c364d7c3199483fd8e0/batch-overview\n"
            "Eg. 6a0d3c364d7c3199483fd8e0",
            parse_mode=ParseMode.HTML,
        )
        try:
            bid_msg: Message = await client.listen(message.chat.id, timeout=300)
        except ListenerTimeout:
            await ask2.delete()
            await message.reply_text("⏰ Timeout. Dobara try karein.")
            return

        raw = bid_msg.text.strip() if bid_msg.text else ""
        await bid_msg.delete()
        await ask2.delete()

        # Extract batch ID from URL if full URL pasted
        m = re.search(r'/batches/([a-f0-9]{24})', raw)
        batch_id = m.group(1) if m else raw
        if not re.match(r'^[a-f0-9]{24}$', batch_id):
            await message.reply_text(
                "❌ Invalid Batch ID.\n"
                "sarrthiias.com ke URL se 24-character ID copy karein."
            )
            return

        # Step 3: Fetch batch name first, then show extracting message
        batch_name = await _get_batch_name(sess, batch_id, token)
        prog = await message.reply_text(
            format_extraction_progress(batch_name), parse_mode=ParseMode.HTML
        )
        progress_reporter = ProgressReporter(
            prog, logger=log, parse_mode=ParseMode.HTML
        )
        progress_reporter.start()

        async def update_subject(subject_name: str):
            await progress_reporter.update(
                format_extraction_progress(batch_name, subject_name)
            )

        try:
            txt, batch_name, video_count, pdf_count = await _build_txt(
                sess, batch_id, token, on_subject=update_subject
            )
        except Exception as e:
            await progress_reporter.close()
            log.error(f"[SARRTHI] build_txt error: {e}")
            await prog.edit_text(f"❌ Extract failed: `{e}`")
            return

        await progress_reporter.close()
        if video_count == 0 and pdf_count == 0:
            await prog.edit_text(
                f"⚠️ Batch mein koi content nahi mila.\n"
                "Batch empty ho sakta hai, ya aap enrolled nahi hain."
            )
            return

        await prog.delete()

        # Step 4: Save & send TXT
        safe_name = re.sub(r'[^\w\s\-]', '', batch_name).strip()[:80]
        fname = f"{safe_name}.txt"
        fpath = f"/tmp/{fname}"
        with open(fpath, "w", encoding="utf-8") as f:
            f.write(txt)

        caption = (
            f"Saarthi IAS Pro - {batch_name}\n\n"
            f"🆔 Batch ID : {batch_id}\n\n"
            f"🎬 Videos : {video_count} | 📁 PDFs : {pdf_count}"
        )

        # Thumbnail
        thumb_path = None
        if THUMB_URL:
            try:
                async with aiohttp.ClientSession() as ts:
                    async with ts.get(THUMB_URL, timeout=TIMEOUT, ssl=False) as r:
                        if r.status == 200:
                            thumb_path = "/tmp/sarrthi_thumb.jpg"
                            with open(thumb_path, "wb") as tf:
                                tf.write(await r.read())
            except Exception as e:
                log.warning(f"[SARRTHI] thumb error: {e}")
                thumb_path = None

        try:
            await client.send_document(
                message.chat.id,
                document=fpath,
                caption=caption,
                parse_mode=ParseMode.DISABLED,
                thumb=thumb_path,
                force_document=True,
            )
        except Exception as e:
            log.error(f"[SARRTHI] send_document error: {e}")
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
                    parse_mode=ParseMode.DISABLED,
                )
                os.remove(log_fpath)
            except Exception as e:
                log.warning(f"[SARRTHI] log channel error: {e}")
