"""
PW Login — Purchased Batch Extractor
======================================
Backend : Physics Wallah API (api.penpencil.co)
Auth    : OTP / Token login (same as PwPro)

Flow:
  1. Login via OTP or token
  2. Fetch all purchased batches (active + expired)
  3. User picks a batch from numbered list
  4. Extract full content (same engine as PwPro)
  5. TXT output same format as PwPro + last line: batch thumbnail URL
  6. Caption includes price & thumbnail count
"""

import asyncio
import base64
import html
import json
import logging
import os
import re
import time

import aiohttp
from pyrogram.enums import ParseMode
from pyrogram.types import Message

from Extractor import app
from config import PREMIUM_LOGS, THUMB_URL
from Extractor.modules.pw_link import resolve_pw_batch_id, fetch_batch_details
from Extractor.modules.pw_format import format_content_line
from Extractor.modules.pw_pdf import extract_pdf_links, merge_pdf_links
from Extractor.modules.progress import ProgressReporter, format_extraction_progress
from Extractor.modules.next_topper_pro import _fetch_document_thumbnail

try:
    from pyromod.exceptions import ListenerTimeout
except ImportError:
    try:
        from pyromod.listen import ListenerTimeout
    except ImportError:
        class ListenerTimeout(Exception):
            pass

log = logging.getLogger(__name__)

BASE_URL      = "https://api.penpencil.co"
ORG_ID        = "5eb393ee95fab7468a79d189"
CLIENT_ID     = "system-admin"
CLIENT_SECRET = "KjPXuAVfC5xbmgreETNMaL7z"

TIMEOUT = aiohttp.ClientTimeout(total=30)

_HDR = {
    "Content-Type":   "application/json",
    "Accept":         "application/json",
    "client-id":      CLIENT_ID,
    "client-version": "100",
    "client-type":    "WEB",
    "User-Agent": (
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
        log.error(f"[PWLOGIN] send_otp error: {e}")
        return False


async def _verify_otp(sess: aiohttp.ClientSession, mobile: str, otp: str):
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
            log.warning(f"[PWLOGIN] verify_otp failed: {err}")
            return None, None
    except Exception as e:
        log.error(f"[PWLOGIN] verify_otp error: {e}")
        return None, None


async def _refresh_token(sess: aiohttp.ClientSession, refresh_token: str):
    """Refresh an OTP-issued access token when the API rejects it."""
    try:
        async with sess.post(
            f"{BASE_URL}/v3/oauth/refresh-token",
            json={
                "refresh_token": refresh_token,
                "organizationId": ORG_ID,
                "client_id": CLIENT_ID,
                "client_secret": CLIENT_SECRET,
                "grant_type": "refresh_token",
            },
            headers=_HDR,
            timeout=TIMEOUT,
            ssl=False,
        ) as r:
            d = await r.json(content_type=None)
            if d.get("success") and d.get("data"):
                data = d["data"]
                return data.get("access_token"), data.get("refresh_token")
    except Exception as e:
        log.error(f"[PWLOGIN] refresh_token error: {e}")
    return None, None


def _check_token_valid(token: str) -> bool:
    try:
        payload_b64 = token.split(".")[1]
        payload_b64 += "=" * (4 - len(payload_b64) % 4)
        payload = json.loads(base64.urlsafe_b64decode(payload_b64))
        exp = float(payload.get("exp", 0))
        return exp > time.time()
    except Exception as e:
        log.error(f"[PWLOGIN] check_token_valid error: {e}")
        return False


def _auth_hdr(token: str) -> dict:
    h = dict(_HDR)
    h["Authorization"] = f"Bearer {token}"
    return h


# ─── Rate-limit-aware GET (same pattern as PwPro) ─────────────────────────────

RATE_LIMIT_WAIT    = 4.5   # pause on 429 before retrying
RATE_LIMIT_RETRIES = 30    # generous cap — waits out PW's rate-limit window

async def _api_get(sess, url: str, token: str, sem=None):
    """
    GET with automatic 429 handling: pauses ~4.5s and retries the SAME request,
    up to RATE_LIMIT_RETRIES times.  Caller never sees a 429; extraction just
    pauses briefly and continues from where it was.
    Returns (status, data_dict).
    """
    async def _do():
        headers = _auth_hdr(token)
        if sem:
            async with sem:
                async with sess.get(url, headers=headers, timeout=TIMEOUT, ssl=False) as r:
                    status = r.status
                    text   = await r.text()
        else:
            async with sess.get(url, headers=headers, timeout=TIMEOUT, ssl=False) as r:
                status = r.status
                text   = await r.text()
        try:
            parsed = json.loads(text)
            d = parsed if isinstance(parsed, dict) else {}
        except (json.JSONDecodeError, ValueError):
            d = {}
        return status, d

    status, d = 0, {}
    for _ in range(RATE_LIMIT_RETRIES):
        try:
            status, d = await _do()
        except Exception as e:
            log.error(f"[PWLOGIN] api_get error ({url}): {e}")
            await asyncio.sleep(RATE_LIMIT_WAIT)
            continue

        if status == 429:
            log.warning(f"[PWLOGIN] rate-limited, pausing {RATE_LIMIT_WAIT}s: {url}")
            await asyncio.sleep(RATE_LIMIT_WAIT)
            continue

        return status, d

    log.error(f"[PWLOGIN] api_get gave up after {RATE_LIMIT_RETRIES} retries: {url}")
    return status, d


# ─── Login flow ────────────────────────────────────────────────────────────────

async def _ensure_token(sess, client, message, user_id: int):
    """Return (access_token, refresh_token)."""
    ask = await message.reply_text("Send Number/Token To Get Login.")
    try:
        inp: Message = await client.listen(message.chat.id, timeout=300)
    except ListenerTimeout:
        await ask.delete()
        await message.reply_text("⏰ Timeout. Dobara try karein.")
        return None, None

    raw = inp.text.strip() if inp.text else ""
    await inp.delete()
    await ask.delete()

    if re.match(r"^\d{10}$", raw):
        mobile = raw
        wait = await message.reply_text("📤 OTP bhej raha hoon...")
        ok = await _send_otp(sess, mobile)
        if not ok:
            await wait.edit_text("❌ OTP bhejne mein error. Dobara try karein.")
            return None, None

        await wait.edit_text(f"Enter OTP Sent To : {mobile}")
        try:
            otp_inp: Message = await client.listen(message.chat.id, timeout=300)
        except ListenerTimeout:
            await wait.delete()
            await message.reply_text("⏰ Timeout. Dobara try karein.")
            return None, None

        otp = otp_inp.text.strip() if otp_inp.text else ""
        await otp_inp.delete()
        await wait.delete()

        if not re.match(r"^\d{4,6}$", otp):
            await message.reply_text("❌ Invalid OTP.")
            return None, None

        proc = await message.reply_text("🔄 Verifying...")
        acc, ref = await _verify_otp(sess, mobile, otp)
        await proc.delete()
        if not acc:
            await message.reply_text("❌ OTP galat hai ya expire ho gaya.")
            return None, None
        return acc, ref

    if len(raw) >= 50:
        if not _check_token_valid(raw):
            await message.reply_text("❌ Token expire ho gaya. Fresh token copy karein.")
            return None, None
        return raw, None

    await message.reply_text("❌ Invalid input. 10-digit number ya valid token bhejein.")
    return None, None


# ─── Purchased Batches fetcher ─────────────────────────────────────────────────

def _extract_batch_page(payload) -> list | None:
    """Accept the list locations used by different PW API deployments."""
    if not isinstance(payload, dict):
        return None

    candidates = [
        payload.get("data"),
        payload.get("results"),
        payload.get("batches"),
        payload.get("items"),
        payload.get("docs"),
    ]
    for candidate in candidates:
        if isinstance(candidate, list):
            return candidate
        if isinstance(candidate, dict):
            for key in ("data", "results", "batches", "items", "docs", "list"):
                nested = candidate.get(key)
                if isinstance(nested, list):
                    return nested
    return None


def _normalise_purchased_batch(batch: dict) -> dict | None:
    bid = batch.get("_id") or batch.get("id", "")
    if not bid:
        return None

    name = (batch.get("name") or "Unknown Batch").strip()

    fee = batch.get("fee") or {}
    price_raw = (
        fee.get("total") or fee.get("price") or
        batch.get("price") or batch.get("amount") or
        batch.get("batchPrice") or batch.get("discountedFee") or 0
    )
    try:
        price = int(float(str(price_raw)))
    except Exception:
        price = 0

    thumb = ""
    for img_field in ("previewImage", "image"):
        img = batch.get(img_field) or {}
        if isinstance(img, dict):
            base = img.get("baseUrl", "")
            key = img.get("key", "")
            if base and key:
                thumb = base + key
                break
    if not thumb:
        thumb = (
            batch.get("imageUrl") or batch.get("thumbnail") or
            batch.get("iosPreviewImageUrl") or ""
        )

    return {
        "id": bid,
        "name": name,
        "price": price,
        "thumbnail": thumb,
        "expired": bool(batch.get("isExpired", False) or batch.get("expired", False)),
        "is_mahapack": bool(
            batch.get("isMahapack") or batch.get("isMahaPack") or
            batch.get("mahapack") or batch.get("is_mahapack") or
            "mahapack" in name.lower() or "maha pack" in name.lower()
        ),
    }


async def _get_purchased_batches(
    sess: aiohttp.ClientSession,
    token: str,
    refresh_token: str | None = None,
) -> tuple[list, str, str | None, str]:
    """
    Fetch purchased batches with remote auth validation and transient retries.

    Returns (batches, current_access_token, current_refresh_token, state),
    where state is "ok", "empty", or "unauthorized".  A 200 response with
    an empty/malformed payload is retried instead of being treated as proof
    that the account has no purchases.
    """
    endpoints = [
        f"{BASE_URL}/batch-service/v1/batches/purchased-batches?page={{page}}&type=ALL",
        f"{BASE_URL}/batch-service/v1/batches/purchased-batches?page={{page}}&type=ALL&expired=true",
        f"{BASE_URL}/batch-service/v1/batches/purchased-batches?page={{page}}",
    ]
    retry_delays = (2.0, 5.0, 10.0)
    refreshed = False

    for attempt in range(len(retry_delays)):
        batches = []
        seen_ids = set()
        auth_failed = False

        for endpoint_tmpl in endpoints:
            page = 1
            while True:
                url = endpoint_tmpl.format(page=page)
                status, payload = await _api_get(sess, url, token)
                log.info(
                    "[PWLOGIN] purchased-batches attempt=%s HTTP=%s keys=%s url=%s",
                    attempt + 1,
                    status,
                    list(payload.keys()) if isinstance(payload, dict) else type(payload).__name__,
                    url,
                )

                if status in (401, 403):
                    auth_failed = True
                    break
                if status == 0 or status >= 500:
                    log.warning(
                        "[PWLOGIN] temporary purchased-batches response "
                        "HTTP %s at page %s",
                        status,
                        page,
                    )
                    break

                data = _extract_batch_page(payload)
                if data is None:
                    log.warning(
                        "[PWLOGIN] unrecognised purchased-batches payload at page %s",
                        page,
                    )
                    break
                if not data:
                    break

                for raw_batch in data:
                    if not isinstance(raw_batch, dict):
                        continue
                    batch = _normalise_purchased_batch(raw_batch)
                    if not batch or batch["id"] in seen_ids:
                        continue
                    seen_ids.add(batch["id"])
                    batches.append(batch)

                if len(data) < 10:
                    break
                page += 1

            if auth_failed:
                break

        if batches:
            log.info(
                "[PWLOGIN] total purchased batches found: %s (mahapacks: %s)",
                len(batches),
                sum(1 for b in batches if b.get("is_mahapack")),
            )

            # Enrich with real prices from batch details API (max 5 concurrent).
            sem = asyncio.Semaphore(5)

            async def _fetch_price(batch):
                async with sem:
                    try:
                        async with sess.get(
                            f"{BASE_URL}/v3/batches/{batch['id']}/details",
                            headers=_auth_hdr(token),
                            timeout=TIMEOUT,
                            ssl=False,
                        ) as r:
                            d = await r.json(content_type=None)
                        b = d.get("data") or {}
                        fee = b.get("fee") or {}
                        price_raw = (
                            fee.get("total") or fee.get("price") or
                            b.get("price") or 0
                        )
                        if price_raw:
                            batch["price"] = int(float(str(price_raw)))
                        if not batch["thumbnail"]:
                            img = b.get("previewImage") or {}
                            thumb = (img.get("baseUrl", "") + img.get("key", "")).strip()
                            batch["thumbnail"] = thumb or b.get("iosPreviewImageUrl", "")
                    except Exception as e:
                        log.warning(
                            f"[PWLOGIN] price fetch failed for {batch['id']}: {e}"
                        )

            await asyncio.gather(*[_fetch_price(b) for b in batches])
            return batches, token, refresh_token, "ok"

        if auth_failed:
            if refresh_token and not refreshed:
                log.warning("[PWLOGIN] purchased-batches rejected token; refreshing once")
                new_token, new_refresh = await _refresh_token(sess, refresh_token)
                refreshed = True
                if new_token:
                    token = new_token
                    refresh_token = new_refresh or refresh_token
                    await asyncio.sleep(1.0)
                    continue
            return [], token, refresh_token, "unauthorized"

        if attempt < len(retry_delays) - 1:
            delay = retry_delays[attempt]
            log.warning(
                "[PWLOGIN] no purchased batches in attempt %s; retrying in %.1fs",
                attempt + 1,
                delay,
            )
            await asyncio.sleep(delay)

    return [], token, refresh_token, "empty"


# ─── Mahapack sub-batch fetcher ────────────────────────────────────────────────

async def _get_mahapack_sub_batches(sess, mahapack_id: str, token: str) -> list:
    """
    Fetch all sub-batches inside a Mahapack via the mahapack-mapping endpoint.
    Returns list of dicts: {id, name, exam, display_order, is_live, icon,
                             subject_count, chapter_count, learning_hours, slug}
    Sorted by displayOrder.
    """
    batches = []
    page = 1
    while True:
        try:
            async with sess.get(
                f"{BASE_URL}/v3/batch-service/mahapack-mapping",
                params={"mahapackId": mahapack_id, "page": page},
                headers=_auth_hdr(token),
                timeout=TIMEOUT,
                ssl=False,
            ) as r:
                d = await r.json(content_type=None)
        except Exception as e:
            log.error(f"[PWLOGIN] mahapack_mapping error (page {page}): {e}")
            break

        data = d.get("data", [])
        if not data:
            break

        for item in data:
            bd  = item.get("batchDetail") or {}
            mf  = bd.get("metaFields") or {}
            bid = bd.get("_id") or item.get("batchId", "")
            name = bd.get("name", "").strip()
            if not bid:
                continue
            batches.append({
                "id":             bid,
                "name":           name,
                "exam":           item.get("exam", ""),
                "display_order":  item.get("displayOrder", 0),
                "is_live":        item.get("isLive", False),
                "icon":           item.get("icon", ""),
                "subject_count":  mf.get("subjectCount", 0),
                "chapter_count":  mf.get("chapterCount", 0),
                "learning_hours": mf.get("learningHours", ""),
                "slug":           bd.get("slug", ""),
            })

        if len(data) < 20:
            break
        page += 1

    batches.sort(key=lambda x: x["display_order"])
    log.info(f"[PWLOGIN] mahapack {mahapack_id}: {len(batches)} sub-batches found")
    return batches


# ─── API helpers (same as PwPro) ───────────────────────────────────────────────

async def _get_subjects(sess, batch_id: str, token: str, via_id: str = "") -> list:
    """Uses _api_get so 429 responses are transparently retried (paused ~4.5s)."""
    subjects = []
    page = 1
    while True:
        url = (f"{BASE_URL}/v1/batches/{batch_id}/subjects?page={page}"
               + (f"&via={via_id}" if via_id else ""))
        _, d = await _api_get(sess, url, token)

        data = d.get("data", [])
        if not data:
            break

        for s in data:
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


async def _get_topics(sess, batch_id: str, entry_id: str, token: str, via_id: str = "") -> list:
    """Uses _api_get so 429 responses are transparently retried (paused ~4.5s)."""
    topics = []
    page = 1
    while True:
        url = (f"{BASE_URL}/v2/batches/{batch_id}/subject/{entry_id}/topics?page={page}"
               + (f"&via={via_id}" if via_id else ""))
        _, d = await _api_get(sess, url, token)

        data = d.get("data", [])
        if not data:
            break

        for t in data:
            tid = t.get("_id", "")
            tname = t.get("name", "").strip()
            if tid:
                topics.append({"id": tid, "name": tname})

        if len(data) < 20:
            break
        page += 1

    return topics


async def _get_schedule_details(sess, batch_id: str, entry_id: str, sched_id: str,
                                token: str, via_id: str = "", sem=None) -> dict:
    try:
        url = (f"{BASE_URL}/v1/batches/{batch_id}/subject/{entry_id}"
               f"/schedule/{sched_id}/schedule-details"
               + (f"?via={via_id}" if via_id else ""))
        _, d = await _api_get(sess, url, token, sem=sem)
        return d.get("data", {})
    except Exception as e:
        log.error(f"[PWLOGIN] schedule_details error: {e}")
        return {}


async def _get_real_video_url(sess, vid_id: str, token: str, sem=None) -> str:
    """_api_get already absorbs 429s — only give up after RATE_LIMIT_RETRIES."""
    for attempt in range(RATE_LIMIT_RETRIES):
        try:
            _, d = await _api_get(
                sess, f"{BASE_URL}/v1/videos/{vid_id}", token, sem=sem)
            url = (d.get("data") or {}).get("videoUrl", "").strip()
            if url:
                return url
        except Exception as e:
            log.error(f"[PWLOGIN] get_real_video_url({vid_id}) attempt {attempt+1}: {e}")
        await asyncio.sleep(RATE_LIMIT_WAIT)
    return ""


async def _fetch_topic_list(sess, batch_id: str, entry_id: str,
                             topic_id: str, content_type: str, token: str,
                             sem=None, via_id: str = "") -> tuple:
    """
    Fetch all items for a chapter+contentType.
    _api_get absorbs 429s internally (pauses ~4.5s, retries same request), so
    this loop only needs to guard against genuinely bad/empty payloads.
    Returns (items, incomplete) — incomplete=True means retries exhausted.
    """
    raw = []
    incomplete = False
    for page in range(1, 50):
        for attempt in range(RATE_LIMIT_RETRIES):
            url = (f"{BASE_URL}/v2/batches/{batch_id}/subject/{entry_id}/contents"
                   f"?tag={topic_id}&contentType={content_type}&page={page}"
                   + (f"&via={via_id}" if via_id else ""))
            status, d = await _api_get(sess, url, token, sem=sem)

            if status == 0:
                await asyncio.sleep(RATE_LIMIT_WAIT)
                continue

            data = d.get("data")
            if not isinstance(data, list):
                await asyncio.sleep(RATE_LIMIT_WAIT)
                continue

            if not data:
                raw.reverse()
                return raw, incomplete

            raw.extend(data)
            break
        else:
            log.error(f"[PWLOGIN] fetch_topic_list({content_type}) p{page}: all retries failed")
            incomplete = True
            break

    raw.reverse()
    return raw, incomplete


async def _get_chapter_videos(sess, batch_id: str, entry_id: str,
                               topic_id: str, content_type: str, token: str,
                               sem=None, via_id: str = "") -> tuple:
    """Returns (items, incomplete)."""
    raw, incomplete = await _fetch_topic_list(
        sess, batch_id, entry_id, topic_id, content_type, token, sem=sem, via_id=via_id)

    out = []
    for item in raw:
        try:
            topic    = item.get("topic", "").strip() or content_type
            child_id = item.get("_id", "")
            raw_url  = (item.get("url") or "").strip()
            vd       = item.get("videoDetails") or {}
            vid_id   = vd.get("id") or vd.get("_id", "")
            vid_url_direct = (vd.get("videoUrl") or "").strip()

            url = raw_url or vid_url_direct
            if not url and vid_id:
                url = await _get_real_video_url(sess, vid_id, token, sem=sem)

            if url:
                out.append({"name": topic, "url": url, "child_id": child_id})
        except Exception as e:
            log.error(f"[PWLOGIN] resolve video error: {e}")
    return out, incomplete


async def _get_chapter_pdfs(sess, batch_id: str, entry_id: str,
                              topic_id: str, content_type: str, token: str,
                              sem=None, via_id: str = "") -> tuple:
    """Returns (items, incomplete)."""
    raw, incomplete = await _fetch_topic_list(
        sess, batch_id, entry_id, topic_id, content_type, token, sem=sem, via_id=via_id)

    result = []
    for item in raw:
        try:
            sched_id = item.get("_id", "")
            topic    = (item.get("topic") or "").strip()
            pdfs = extract_pdf_links(item.get("homeworkIds"), topic)
            if sched_id:
                details = await _get_schedule_details(
                    sess, batch_id, entry_id, sched_id, token,
                    via_id=via_id, sem=sem)
                pdfs = merge_pdf_links(
                    pdfs, extract_pdf_links(details.get("homeworkIds"), topic))
            result.extend(pdfs)
        except Exception as e:
            log.error(f"[PWLOGIN] resolve pdf error: {e}")
    return result, incomplete


async def _get_video_contents(sess, batch_id: str, entry_id: str,
                               token: str, sem=None, via_id: str = "") -> list:
    """No-topic fallback: fetch videos without tag filter. Uses _api_get for 429 safety."""
    raw_items = []
    for page in range(1, 50):
        url = (f"{BASE_URL}/v2/batches/{batch_id}/subject/{entry_id}/contents"
               f"?page={page}&contentType=videos"
               + (f"&via={via_id}" if via_id else ""))
        _, d = await _api_get(sess, url, token, sem=sem)
        data = d.get("data", [])
        if not data:
            break
        raw_items.extend(data)

    out = []
    for item in raw_items:
        try:
            topic    = item.get("topic", "").strip() or "Video"
            child_id = item.get("_id", "")
            raw_url  = (item.get("url") or "").strip()
            vd       = item.get("videoDetails") or {}
            vid_id   = vd.get("id") or vd.get("_id", "")
            vid_url  = (vd.get("videoUrl") or "").strip()
            url = raw_url or vid_url
            if not url and vid_id:
                url = await _get_real_video_url(sess, vid_id, token, sem=sem)
            if url:
                out.append({"name": topic, "url": url, "child_id": child_id})
        except Exception as e:
            log.error(f"[PWLOGIN] resolve fallback video error: {e}")
    return out


async def _fetch_content_pdfs(sess, batch_id: str, entry_id: str,
                               content_type: str, token: str, sem=None, via_id: str = "") -> list:
    """No-topic fallback: fetch PDFs without tag filter. Uses _api_get for 429 safety."""
    raw_items = []
    for page in range(1, 50):
        url = (f"{BASE_URL}/v2/batches/{batch_id}/subject/{entry_id}/contents"
               f"?page={page}&contentType={content_type}"
               + (f"&via={via_id}" if via_id else ""))
        _, d = await _api_get(sess, url, token, sem=sem)
        data = d.get("data", [])
        if not data:
            break
        raw_items.extend(data)

    result = []
    for item in raw_items:
        try:
            sched_id = item.get("_id", "")
            topic    = (item.get("topic") or "").strip()
            pdfs = extract_pdf_links(item.get("homeworkIds"), topic)
            if sched_id:
                details = await _get_schedule_details(
                    sess, batch_id, entry_id, sched_id, token,
                    via_id=via_id, sem=sem)
                pdfs = merge_pdf_links(
                    pdfs, extract_pdf_links(details.get("homeworkIds"), topic))
            result.extend(pdfs)
        except Exception as e:
            log.error(f"[PWLOGIN] resolve fallback pdf error: {e}")
    return result


# ─── TXT builder ───────────────────────────────────────────────────────────────

async def _build_txt(sess, batch_id: str, token: str, thumbnail_url: str = "",
                     on_subject=None, on_chapter=None, via_id: str = "",
                     batch_name: str = "", batch_price: str = "N/A"):
    """
    Build TXT content organized per subject/chapter — fully sequential with
    inter-topic and inter-subject delays to keep PW's rate-limiter happy.

    via_id: Mahapack ID — when set, appended as ?via= to all content API calls
            so PW's backend authorises the sub-batch using the Mahapack purchase.

    Any (topic, contentType) chunk whose retries were exhausted is added to a
    retry_queue and re-attempted in one extra pass after all subjects finish,
    recovering content that was only lost to transient rate-limiting.

    Returns (txt_content, video_count, pdf_count, img_count)
    """
    subjects    = await _get_subjects(sess, batch_id, token, via_id=via_id)
    lines = []
    if batch_price.strip() and batch_price.strip().casefold() != "n/a":
        lines.append(f"Batch_Price={batch_price}")
    lines.append(f"batch_name={batch_name}")
    video_count = 0
    pdf_count   = 0
    seen_urls   = set()
    retry_queue = []  # (entry_id, topic_id, content_type, kind, subject_name, chapter_name)

    # Conservative semaphore — 4 concurrent API calls max
    sem = asyncio.Semaphore(4)

    def add(subject_name: str, chapter_name: str, name: str, url: str,
            typ: str, child_id: str = ""):
        nonlocal video_count, pdf_count
        if not url:
            return
        final_url = url
        if ".mpd" in url and child_id and batch_id:
            final_url = f"{url}?&childId={child_id}&parentId={batch_id}"
        if final_url in seen_urls:
            return
        seen_urls.add(final_url)
        lines.append(format_content_line(subject_name, chapter_name, name, final_url))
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

        try:
            topics = await _get_topics(sess, batch_id, entry_id, token, via_id=via_id)

            if topics:
                for topic in topics:
                    tid = topic["id"]
                    chapter_name = topic["name"]
                    if on_chapter:
                        try:
                            await on_chapter(sub_name, chapter_name)
                        except Exception as e:
                            log.warning(
                                f"[PWLOGIN] chapter progress update failed "
                                f"({sub_name}/{chapter_name}): {e}"
                            )
                    try:
                        # Section 1: Lecture Videos
                        vid_items, inc1 = await _get_chapter_videos(
                            sess, batch_id, entry_id, tid, "videos", token, sem=sem, via_id=via_id)
                        for item in vid_items:
                            add(sub_name, chapter_name, item["name"], item["url"], "video",
                                child_id=item.get("child_id", ""))
                        if inc1:
                            retry_queue.append((entry_id, tid, "videos", "video", sub_name, chapter_name))

                        # Section 2: Class Notes PDFs
                        note_pdfs, inc2 = await _get_chapter_pdfs(
                            sess, batch_id, entry_id, tid, "notes", token, sem=sem, via_id=via_id)
                        for p in note_pdfs:
                            add(sub_name, chapter_name, p["name"], p["url"], "pdf")
                        if inc2:
                            retry_queue.append((entry_id, tid, "notes", "pdf", sub_name, chapter_name))

                        # Section 3: DPP Notes PDFs
                        dpp_pdfs, inc3 = await _get_chapter_pdfs(
                            sess, batch_id, entry_id, tid, "DppNotes", token, sem=sem, via_id=via_id)
                        for p in dpp_pdfs:
                            add(sub_name, chapter_name, p["name"], p["url"], "pdf")
                        if inc3:
                            retry_queue.append((entry_id, tid, "DppNotes", "pdf", sub_name, chapter_name))

                        # Section 4: DPP Videos
                        dpp_vids, inc4 = await _get_chapter_videos(
                            sess, batch_id, entry_id, tid, "DppVideos", token, sem=sem, via_id=via_id)
                        for item in dpp_vids:
                            add(sub_name, chapter_name, item["name"], item["url"], "video",
                                child_id=item.get("child_id", ""))
                        if inc4:
                            retry_queue.append((entry_id, tid, "DppVideos", "video", sub_name, chapter_name))

                    except Exception as e:
                        log.error(f"[PWLOGIN] topic {tid} ({sub_name}): {e}")

                    # 1s pause between chapters
                    await asyncio.sleep(1.0)

            else:
                # No topics → flat subject (no tag filter)
                videos = await _get_video_contents(
                    sess, batch_id, entry_id, token, sem=sem, via_id=via_id)
                for item in videos:
                    add(sub_name, "", item["name"], item["url"], "video",
                        child_id=item.get("child_id", ""))

                notes = await _fetch_content_pdfs(
                    sess, batch_id, entry_id, "notes", token, sem=sem, via_id=via_id)
                for np in notes:
                    add(sub_name, "", np["name"], np["url"], "pdf")

                dpp_pdfs = await _fetch_content_pdfs(
                    sess, batch_id, entry_id, "DppNotes", token, sem=sem, via_id=via_id)
                for dp in dpp_pdfs:
                    add(sub_name, "", dp["name"], dp["url"], "pdf")

                dpp_vids_raw = []
                for page in range(1, 30):
                    dpp_url = (f"{BASE_URL}/v2/batches/{batch_id}/subject/{entry_id}/contents"
                               f"?page={page}&contentType=DppVideos"
                               + (f"&via={via_id}" if via_id else ""))
                    _, d = await _api_get(sess, dpp_url, token, sem=sem)
                    data = d.get("data", [])
                    if not data:
                        break
                    dpp_vids_raw.extend(data)

                for item in dpp_vids_raw:
                    topic    = (item.get("topic") or "DPP Video Solution").strip()
                    child_id = item.get("_id", "")
                    vd       = item.get("videoDetails") or {}
                    vid_id   = vd.get("id") or vd.get("_id", "")
                    url      = (item.get("url") or "").strip() or (vd.get("videoUrl") or "").strip()
                    if not url and vid_id:
                        url = await _get_real_video_url(sess, vid_id, token, sem=sem)
                    add(sub_name, "", topic, url, "video", child_id=child_id)

        except Exception as e:
            log.error(f"[PWLOGIN] subject {sub_name} ({entry_id}) failed: {e}")
            continue

        # 2s pause between subjects
        await asyncio.sleep(2.0)

    # ── Extra recovery pass for incomplete chunks ──────────────────────────────
    if retry_queue:
        log.warning(f"[PWLOGIN] retry pass for {len(retry_queue)} incomplete chunk(s)")
        await asyncio.sleep(3.0)
        for entry_id, tid, content_type, kind, sub_name, chapter_name in retry_queue:
            try:
                if kind == "video":
                    items, _ = await _get_chapter_videos(
                        sess, batch_id, entry_id, tid, content_type, token, sem=sem, via_id=via_id)
                    for item in items:
                        add(sub_name, chapter_name, item["name"], item["url"], "video",
                            child_id=item.get("child_id", ""))
                else:
                    items, _ = await _get_chapter_pdfs(
                        sess, batch_id, entry_id, tid, content_type, token, sem=sem, via_id=via_id)
                    for p in items:
                        add(sub_name, chapter_name, p["name"], p["url"], "pdf")
            except Exception as e:
                log.error(f"[PWLOGIN] retry pass failed ({content_type}, {tid}): {e}")
            await asyncio.sleep(1.5)

    # Add thumbnail as last line
    img_count = 0
    if thumbnail_url:
        lines.append(f"batch thumbnail: {thumbnail_url}")
        img_count = 1

    return "\n".join(lines), video_count, pdf_count, img_count


# ─── Send one extracted batch ──────────────────────────────────────────────────

async def _extract_and_send(client, message, sess, token: str, batch: dict,
                            index: int, total: int, via_id: str = ""):
    """Extract a single batch and send the TXT file. Returns True on success.

    via_id: Mahapack ID — when set, ?via= is appended to every content API call
            so PW authorises sub-batch access through the Mahapack purchase.
    """
    batch_id    = batch["id"]
    batch_name  = batch["name"]
    batch_thumb = str(batch.get("thumbnail") or "").strip()

    # Fallback: fetch thumbnail from batch details if not available from purchased list
    if not batch_thumb:
        try:
            async with sess.get(
                f"{BASE_URL}/v3/batches/{batch_id}/details",
                headers=_auth_hdr(token), timeout=TIMEOUT, ssl=False,
            ) as _r:
                _d = await _r.json(content_type=None)
                _b = (_d.get("data") or {})
                _img = _b.get("previewImage") or {}
                batch_thumb = (_img.get("baseUrl", "") + _img.get("key", "")).strip()
                if not batch_thumb:
                    batch_thumb = _b.get("iosPreviewImageUrl", "")
        except Exception as e:
            log.warning(f"[PWLOGIN] thumb fallback error: {e}")

    prog = await message.reply_text(
        format_extraction_progress(batch_name),
        parse_mode=ParseMode.HTML,
    )
    progress_reporter = ProgressReporter(
        prog, logger=log, parse_mode=ParseMode.HTML
    )
    progress_reporter.start()

    def _progress_text(subject_name: str = "", chapter_name: str = ""):
        parts = [batch_name]
        if subject_name:
            parts.append(subject_name)
        if chapter_name:
            parts.append(chapter_name)
        return format_extraction_progress(*parts)

    async def _upd(subject_name: str):
        await progress_reporter.update(
            _progress_text(subject_name)
        )

    async def _upd_chapter(subject_name: str, chapter_name: str):
        await progress_reporter.update(
            _progress_text(subject_name, chapter_name)
        )

    try:
        async with sess.get(
            f"{BASE_URL}/v3/batches/{batch_id}/details",
            headers=_auth_hdr(token), timeout=TIMEOUT, ssl=False,
        ) as _r:
            _d = await _r.json(content_type=None)
            _fee = (_d.get("data") or {}).get("fee") or {}
            _total = _fee.get("total") or _fee.get("price") or 0
            price_str = f"₹{int(_total)}" if _total else "Free"
    except Exception as error:
        log.warning(f"[PWLOGIN] price fetch failed for {batch_id}: {error}")
        price_str = "N/A"

    try:
        txt, video_count, pdf_count, img_count = await _build_txt(
            sess, batch_id, token,
            thumbnail_url=batch_thumb,
            on_subject=_upd,
            on_chapter=_upd_chapter,
            via_id=via_id,
            batch_name=batch_name,
            batch_price=price_str,
        )
    except Exception as e:
        await progress_reporter.close()
        log.error(f"[PWLOGIN] build_txt({batch_id}) error: {e}")
        await prog.edit_text(f"❌ [{index}/{total}] Extract failed: {batch_name}")
        return False

    await progress_reporter.close()
    if video_count == 0 and pdf_count == 0:
        await prog.edit_text(
            f"⚠️ [{index}/{total}] No content found: {batch_name}"
        )
        return False

    await prog.delete()

    # Only strip characters that are actually illegal in filenames
    # (/, \, :, *, ?, ", <, >, |). Dots, brackets, parentheses etc. in
    # the real batch name are kept as-is.
    safe_name = re.sub(r'[\\/:*?"<>|]', '', batch_name).strip()[:80]
    fpath = f"/tmp/{safe_name}.txt"
    with open(fpath, "w", encoding="utf-8") as f:
        f.write(txt)

    caption = (
        f"<code>PW - {batch_name}</code>\n\n"
        f"🆔 Batch ID : <code>{batch_id}</code>\n\n"
        f"💸 Price : <code>{price_str}</code>\n\n"
        f"🎬 Videos: {video_count} | 📁 Docs: {pdf_count}"
        + (" 🖼️" if img_count > 0 else "")
    )

    thumb_path = await _fetch_document_thumbnail(
        sess, asyncio.Semaphore(1), batch_thumb
    ) if batch_thumb.startswith(("http://", "https://")) else None
    if thumb_path is None and THUMB_URL:
        try:
            async with aiohttp.ClientSession() as ts:
                async with ts.get(THUMB_URL, timeout=TIMEOUT, ssl=False) as r:
                    if r.status == 200:
                        thumb_path = f"/tmp/pwlogin_thumb_{batch_id}.jpg"
                        with open(thumb_path, "wb") as tf:
                            tf.write(await r.read())
        except Exception as e:
            log.warning(f"[PWLOGIN] thumb error: {e}")
            thumb_path = None

    try:
        await client.send_document(
            message.chat.id,
            document=fpath,
            caption=caption,
            parse_mode=ParseMode.HTML,
            thumb=thumb_path,
            force_document=True,
        )
    except Exception as e:
        log.error(f"[PWLOGIN] send_document error: {e}")
        await message.reply_text(f"❌ File bhejne mein error: {e}")

    if PREMIUM_LOGS:
        try:
            if hasattr(thumb_path, "seek"):
                thumb_path.seek(0)
            await client.send_document(
                PREMIUM_LOGS,
                document=fpath,
                caption=caption,
                parse_mode=ParseMode.HTML,
                thumb=thumb_path,
                force_document=True,
            )
        except Exception:
            pass

    for p in [fpath, thumb_path]:
        if p:
            try:
                os.remove(p)
            except Exception:
                pass

    return True


# ─── Helper: build + send Mahapack sub-batch list TXT ─────────────────────────

async def _send_mahapack_batch_list(client, message, sess, token: str,
                                    mahapack_id: str, mahapack_name: str) -> list:
    """
    Fetch sub-batches for a Mahapack, build a TXT list, send it, and return
    the list of sub-batch dicts for the caller to use.
    Returns empty list if fetch failed.
    """
    fetching = await message.reply_text(
        f"📦 <b>{mahapack_name}</b> ke sub-batches fetch ho rahe hain...",
        parse_mode=ParseMode.HTML,
    )
    sub_batches = await _get_mahapack_sub_batches(sess, mahapack_id, token)
    await fetching.delete()

    if not sub_batches:
        await message.reply_text(
            "❌ Is Mahapack mein koi sub-batch nahi mili.\n"
            "Mahapack ID sahi hai?"
        )
        return []

    # Build TXT content
    rows_txt = []
    for sb in sub_batches:
        live_tag  = " 🟢" if sb["is_live"] else " 🔴"
        exam_tag  = f" [{sb['exam']}]" if sb["exam"] else ""
        meta      = []
        if sb["subject_count"]:
            meta.append(f"{sb['subject_count']} subjects")
        if sb["chapter_count"]:
            meta.append(f"{sb['chapter_count']} chapters")
        if sb["learning_hours"]:
            meta.append(f"{sb['learning_hours']} hrs")
        meta_str  = f" | {', '.join(meta)}" if meta else ""
        rows_txt.append(
            f"{sb['id']} — {sb['name']}{exam_tag}{live_tag}{meta_str}"
        )

    all_sub_ids = ",".join(sb["id"] for sb in sub_batches)
    txt_content = (
        f"Mahapack: {mahapack_name} ({mahapack_id})\n"
        f"Sub-batches: {len(sub_batches)}\n\n"
        + "\n".join(rows_txt)
        + f"\n\nAll IDs:\n{all_sub_ids}"
    )

    safe_mp_name = re.sub(r'[\\/:*?"<>|]', '', mahapack_name).strip()[:60]
    fpath = f"/tmp/MahaPack_{safe_mp_name}.txt"
    with open(fpath, "w", encoding="utf-8") as f:
        f.write(txt_content)

    caption = (
        f"📦 <b>Mahapack Sub-Batches</b>\n\n"
        f"🆔 Mahapack ID : <code>{mahapack_id}</code>\n"
        f"📛 Name        : <code>{mahapack_name}</code>\n"
        f"🔢 Sub-batches : {len(sub_batches)}\n\n"
        f"➡️ Ab extract karna ho to Batch ID(s) bhejo\n"
        f"   (comma-separated for multiple)"
    )

    thumb_path = None
    if THUMB_URL:
        try:
            async with aiohttp.ClientSession() as ts:
                async with ts.get(THUMB_URL, timeout=TIMEOUT, ssl=False) as r:
                    if r.status == 200:
                        thumb_path = f"/tmp/pwlogin_mp_thumb.jpg"
                        with open(thumb_path, "wb") as tf:
                            tf.write(await r.read())
        except Exception:
            pass

    try:
        await client.send_document(
            message.chat.id,
            document=fpath,
            caption=caption,
            parse_mode=ParseMode.HTML,
            thumb=thumb_path,
            force_document=True,
        )
    except Exception as e:
        log.error(f"[PWLOGIN] send mahapack list error: {e}")
        await message.reply_text(f"❌ File bhejne mein error: {e}")

    for p in filter(None, [fpath, thumb_path]):
        try:
            os.remove(p)
        except Exception:
            pass

    return sub_batches


# ─── Main entry point ──────────────────────────────────────────────────────────

async def process_pwlogin(client, message, user_id: int):
    async with aiohttp.ClientSession() as sess:

        # ── Step 1: Login ──────────────────────────────────────────────────────
        token, refresh_token = await _ensure_token(sess, client, message, user_id)
        if not token:
            return

        # Step 2: Show token
        await message.reply_text(
            f"PW Login Successful ✅\n\n`{token}`",
            parse_mode=ParseMode.MARKDOWN,
        )

        # Log login to PREMIUM_LOGS
        if PREMIUM_LOGS:
            try:
                u = message.from_user
                uinfo = f"@{u.username}" if u.username else f"ID: {u.id}"
                await client.send_message(
                    PREMIUM_LOGS,
                    f"🔐 <b>PW Login</b>\n👤 {uinfo} | Chat: <code>{message.chat.id}</code>\n\n<code>{token}</code>",
                    parse_mode=ParseMode.HTML,
                )
            except Exception:
                pass

        # ── Step 3: Fetch purchased batches ───────────────────────────────────
        batches, token, refresh_token, fetch_state = await _get_purchased_batches(
            sess, token, refresh_token
        )

        if not batches:
            if fetch_state == "unauthorized":
                await message.reply_text(
                    "❌ Token server ne accept nahi kiya.\n\n"
                    "Token expire/revoke ho sakta hai. Fresh PW token ya OTP login use karo."
                )
            else:
                await message.reply_text(
                    "⚠️ Purchased batches ka response temporarily empty mila.\n"
                    "3 attempts ke baad bhi batch list nahi aayi. Dobara try karo; "
                    "token ko abhi invalid nahi maana gaya."
                )
            return

        # ── Filter: remove free (price = 0) batches ───────────────────────────
        paid_batches = [b for b in batches if b.get("price", 0) > 0]
        if not paid_batches:
            await message.reply_text(
                "❌ Koi paid batch nahi mili (sabka price ₹0 hai).\n"
                "Make sure account mein paid batches hain."
            )
            return
        batches = paid_batches

        # ── Step 4: Build + send batch list (split into parts if too long) ────
        regular_rows   = []
        mahapack_rows  = []
        for b in batches:
            price_str   = f"₹{b['price']}"
            expired_tag = " [Expired]" if b['expired'] else ""
            line = f"{b['id']} - {b['name']}{expired_tag} ✳️ {price_str}"
            if b.get("is_mahapack"):
                mahapack_rows.append(line)
            else:
                regular_rows.append(line)

        all_ids = ",".join(b["id"] for b in batches)

        hint = ""
        if mahapack_rows:
            hint = (
                "\n\n💡 <i>Mahapack ID bhejo → sub-batch list milegi\n"
                "Regular Batch ID bhejo → direct extract hoga</i>"
            )

        # Build full list text — Mahapacks in a separate section if any found
        sections = []
        if mahapack_rows:
            sections.append(
                "<b>📦 MAHAPACK IDs ➤ NAME</b>\n\n"
                + "\n\n".join(mahapack_rows)
            )
        if regular_rows:
            sections.append(
                "<b>BATCH ID ➤ BATCH NAME</b>\n\n"
                + "\n\n".join(regular_rows)
            )
        list_body = "\n\n".join(sections)
        footer    = f"\n\n<code>{all_ids}</code>" + hint

        # Split into Telegram-safe chunks (max 4000 chars per message)
        MAX_LEN   = 4000
        list_msg  = None
        if len(list_body) + len(footer) <= MAX_LEN:
            list_msg = await message.reply_text(
                list_body + footer, parse_mode=ParseMode.HTML)
        else:
            # Split rows across messages; send footer with last chunk
            all_rows = []
            if mahapack_rows:
                all_rows.append("<b>📦 MAHAPACK IDs ➤ NAME</b>")
                all_rows.extend(mahapack_rows)
            if regular_rows:
                all_rows.append("<b>BATCH ID ➤ BATCH NAME</b>")
                all_rows.extend(regular_rows)

            chunk      = ""
            part_num   = 1
            total_parts = 0
            chunks     = []

            for row in all_rows:
                line_str = row + "\n\n"
                if len(chunk) + len(line_str) > MAX_LEN:
                    chunks.append(chunk.strip())
                    chunk = line_str
                else:
                    chunk += line_str
            if chunk.strip():
                chunks.append(chunk.strip())

            total_parts = len(chunks)
            for i, ch in enumerate(chunks):
                is_last = (i == total_parts - 1)
                text = f"<b>Part {i+1}/{total_parts}</b>\n\n" + ch
                if is_last:
                    text += footer
                sent = await message.reply_text(text, parse_mode=ParseMode.HTML)
                if is_last:
                    list_msg = sent

        # ── Step 5: Wait for first ID input ───────────────────────────────────
        try:
            sel_msg: Message = await client.listen(message.chat.id, timeout=300)
        except ListenerTimeout:
            await list_msg.delete()
            await message.reply_text("⏰ Timeout. Dobara try karein.")
            return

        raw_sel = sel_msg.text.strip() if sel_msg.text else ""
        await sel_msg.delete()

        # ── Step 6: Detect Mahapack vs regular batch ───────────────────────────
        batch_map    = {b["id"]: b for b in batches}
        raw_inputs   = [p.strip() for p in raw_sel.split(",") if p.strip()]
        first_input  = raw_inputs[0] if raw_inputs else ""

        # Try to resolve the first input to check if it's a Mahapack
        via_id       = ""   # filled if user chose a Mahapack path
        sub_batch_map: dict = {}

        # Check: is first_input a known Mahapack ID?
        first_batch = batch_map.get(first_input)
        if first_batch and first_batch.get("is_mahapack") and len(raw_inputs) == 1:
            # ── Mahapack flow ──────────────────────────────────────────────────
            mahapack_id   = first_input
            mahapack_name = first_batch["name"]
            sub_batches   = await _send_mahapack_batch_list(
                client, message, sess, token, mahapack_id, mahapack_name)
            if not sub_batches:
                return

            # Remember sub-batch map for later validation
            sub_batch_map = {sb["id"]: sb for sb in sub_batches}
            via_id        = mahapack_id

            # Ask user for sub-batch ID(s) to extract
            ask_sub = await message.reply_text(
                "📥 <b>Konse batch(es) extract karne hain?</b>\n\n"
                "Ek ya zyada Batch ID(s) bhejo (comma-separated).\n"
                "Example: <code>id1,id2,id3</code>",
                parse_mode=ParseMode.HTML,
            )
            try:
                sub_sel_msg: Message = await client.listen(message.chat.id, timeout=300)
            except ListenerTimeout:
                await ask_sub.delete()
                await message.reply_text("⏰ Timeout. Dobara try karein.")
                return

            raw_sel = sub_sel_msg.text.strip() if sub_sel_msg.text else ""
            await sub_sel_msg.delete()
            await ask_sub.delete()
            raw_inputs = [p.strip() for p in raw_sel.split(",") if p.strip()]

        # ── Step 7: Resolve IDs → batch dicts ─────────────────────────────────
        # Merge lookup: sub-batch map (Mahapack path) + purchased map (regular path)
        combined_map = {**batch_map, **sub_batch_map}

        resolving_msg = await message.reply_text("🔗 Links resolve ho rahe hain...")
        selected_batches = []
        not_found        = []
        failed           = []

        for raw_item in raw_inputs:
            # Try direct lookup first (no HTTP call needed)
            if raw_item in combined_map:
                selected_batches.append(combined_map[raw_item])
                continue
            # Resolve link → batch ID
            try:
                bid = await resolve_pw_batch_id(sess, raw_item, token)
            except ValueError:
                failed.append(raw_item[:60])
                continue

            if bid in combined_map:
                selected_batches.append(combined_map[bid])
            elif bid:
                # ID resolved but not in any map — treat as anonymous batch
                selected_batches.append({
                    "id":          bid,
                    "name":        bid,
                    "thumbnail":   "",
                    "is_mahapack": False,
                })
            else:
                not_found.append(raw_item[:60])

        await resolving_msg.delete()

        if failed:
            await message.reply_text(
                "⚠️ Ye inputs resolve nahi hue (skip):\n"
                + "\n".join(f"• {f}" for f in failed)
            )

        if not_found:
            await message.reply_text(
                "⚠️ Ye IDs resolve nahi hue (skip):\n"
                + "\n".join(f"• {i}" for i in not_found)
            )

        if not selected_batches:
            await message.reply_text("❌ Koi valid batch nahi mili.")
            return

        # ── Step 8: Extract each batch sequentially ────────────────────────────
        total = len(selected_batches)

        for idx, batch in enumerate(selected_batches, 1):
            await _extract_and_send(
                client, message, sess, token, batch, idx, total, via_id=via_id
            )
            # 30s gap between batches — lets PW API fully recover
            if idx < total:
                await asyncio.sleep(30)
