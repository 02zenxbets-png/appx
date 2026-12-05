"""
PW Pro — OTP Login + Batch Extractor
=====================================
Backend : Physics Wallah API (api.penpencil.co)
Auth    : OTP login via PW API with main PW org (pw.live)

Data flow per subject:
  PenPencil supplies batch subjects, chapters, and schedule IDs.
  PenPencil schedule details include video and PDF attachment metadata.
  Video IDs resolve via v1/videos/{vidId} to MPD URLs.

Output per chapter block:
  [Subject] (Chapter) Title: URL

KEY: Use entry _id (batch-subject document _id), NOT subjectId._id

RELIABILITY (token-refresh + retry-queue):
    - Concurrent extractions by one user share their access/refresh token pool.
        A 401 refreshes the token; a shared adaptive limiter handles 429s.
  - _fetch_topic_list reports whether it stopped early because retries were
    exhausted (rate-limit / transient errors). Those (topic, contentType)
    pairs are queued and re-attempted in one extra pass at the end of the
    run, after all subjects finish, so temporary failures don't just vanish.
"""

import asyncio
import base64
from email.utils import parsedate_to_datetime
from html import escape
import json
import logging
import math
import os
import re
import tempfile
import time

import aiohttp
from pyrogram.enums import ParseMode
from pyrogram.types import Message

from Extractor import app
from Extractor.modules.progress import format_extraction_progress
from config import PREMIUM_LOGS, THUMB_URL
from Extractor.modules.pw_link import resolve_pw_batch_id
from Extractor.modules.pw_format import format_content_line
from Extractor.modules.pw_pdf import extract_pdf_links, merge_pdf_links
from Extractor.modules.progress import ProgressReporter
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

API_START_RPS = 2.0
MAX_API_START_RPS = 4.0
MIN_API_START_RPS = 0.5
API_RAMP_SUCCESS_COUNT = 20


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


# ─── Token state (enables mid-extraction auto-refresh) ─────────────────────────

class _TokenCredentials:
    def __init__(self, access_token: str, refresh_token: str | None):
        self.access = access_token
        self.refresh = refresh_token
        self.lock = asyncio.Lock()


class TokenState:
    """
    Access/refresh credentials owned by one extraction request.
    """
    def __init__(
        self,
        access_token: str,
        refresh_token: str | None = None,
        *,
        credentials: _TokenCredentials | None = None,
    ):
        self._credentials = credentials or _TokenCredentials(
            access_token, refresh_token
        )
        self.api_sem = asyncio.Semaphore(PAGE_FETCH_CONCURRENCY)
        self.api_rate_lock = asyncio.Lock()
        self.api_next_request_at = 0.0
        self.api_cooldown_until = 0.0
        self.api_current_rps = API_START_RPS
        self.api_success_streak = 0
        self.api_rate_limit_streak = 0
        self.schedule_details_tasks = {}

    @property
    def access(self) -> str:
        return self._credentials.access

    @access.setter
    def access(self, value: str) -> None:
        self._credentials.access = value

    @property
    def refresh(self) -> str | None:
        return self._credentials.refresh

    @refresh.setter
    def refresh(self, value: str | None) -> None:
        self._credentials.refresh = value

    @property
    def lock(self) -> asyncio.Lock:
        return self._credentials.lock

    def for_batch(self) -> "TokenState":
        return TokenState(
            self.access,
            self.refresh,
            credentials=self._credentials,
        )

    @property
    def token(self) -> str:
        return self.access

    def current(self) -> tuple[int, str]:
        return 0, self.access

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
        log.error(f"[PWPRO] send_otp error: {e}")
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
            log.warning(f"[PWPRO] verify_otp failed: {err}")
            return None, None
    except Exception as e:
        log.error(f"[PWPRO] verify_otp error: {e}")
        return None, None


async def _refresh_token(sess: aiohttp.ClientSession, refresh_token: str):
    try:
        async with sess.post(
            f"{BASE_URL}/v3/oauth/refresh-token",
            json={
                "refresh_token":  refresh_token,
                "organizationId": ORG_ID,
                "client_id":      CLIENT_ID,
                "client_secret":  CLIENT_SECRET,
                "grant_type":     "refresh_token",
            },
            headers=_HDR, timeout=TIMEOUT, ssl=False,
        ) as r:
            d = await r.json(content_type=None)
            if d.get("success") and d.get("data"):
                return d["data"].get("access_token"), d["data"].get("refresh_token")
            return None, None
    except Exception as e:
        log.error(f"[PWPRO] refresh_token error: {e}")
        return None, None


async def _ensure_fresh_token(
    sess, token_state: TokenState, token_index: int | None = None,
    failed_access: str | None = None,
) -> bool:
    """
    Refresh the token that received a 401. Serialized via the lock so
    concurrent callers don't fire duplicate refresh requests.
    """
    async with token_state.lock:
        access, refresh = token_state.access, token_state.refresh
        if failed_access and access != failed_access:
            return True
        if not refresh:
            return False
        new_acc, new_ref = await _refresh_token(sess, refresh)
        if new_acc:
            token_state.access = new_acc
            if new_ref:
                token_state.refresh = new_ref
            log.warning("[PWPRO] access token refreshed after 401")
            return True
        return False


# ─── API helpers ───────────────────────────────────────────────────────────────

def _auth_hdr(token: str) -> dict:
    h = dict(_HDR)
    h["Authorization"] = f"Bearer {token}"
    return h


def _parse_retry_after(value) -> float:
    if value is None:
        return 0.0
    try:
        seconds = float(value)
        return max(0.0, seconds) if math.isfinite(seconds) else 0.0
    except (TypeError, ValueError):
        try:
            return max(0.0, parsedate_to_datetime(value).timestamp() - time.time())
        except (TypeError, ValueError, OverflowError):
            return 0.0


def _monotonic() -> float:
    return time.monotonic()


async def _wait_for_api_slot(token_state: TokenState) -> None:
    while True:
        async with token_state.api_rate_lock:
            now = _monotonic()
            ready_at = max(
                token_state.api_next_request_at,
                token_state.api_cooldown_until,
            )
            if now >= ready_at:
                interval = 1.0 / token_state.api_current_rps
                token_state.api_next_request_at = now + interval
                return
            wait_seconds = ready_at - now
        await asyncio.sleep(wait_seconds)


async def _record_api_response(
    token_state: TokenState, status: int, retry_after=0.0
) -> tuple[float, bool]:
    async with token_state.api_rate_lock:
        now = _monotonic()
        if status == 429:
            is_new_cooldown = token_state.api_cooldown_until <= now
            if is_new_cooldown:
                token_state.api_rate_limit_streak += 1
                token_state.api_success_streak = 0
                token_state.api_current_rps = max(
                    MIN_API_START_RPS,
                    token_state.api_current_rps / 2.0,
                )
            exponent = min(token_state.api_rate_limit_streak - 1, 10)
            backoff = min(
                RATE_LIMIT_BACKOFF_SECONDS * (2 ** exponent),
                MAX_RATE_LIMIT_BACKOFF_SECONDS,
            )
            cooldown_until = max(
                token_state.api_cooldown_until,
                now + backoff,
                now + _parse_retry_after(retry_after),
            )
            token_state.api_cooldown_until = cooldown_until
            token_state.api_next_request_at = max(
                token_state.api_next_request_at, cooldown_until
            )
            return cooldown_until - now, is_new_cooldown

        if 200 <= status < 300 and token_state.api_cooldown_until <= now:
            token_state.api_rate_limit_streak = 0
            token_state.api_success_streak += 1
            if token_state.api_success_streak >= API_RAMP_SUCCESS_COUNT:
                token_state.api_success_streak = 0
                token_state.api_current_rps = min(
                    MAX_API_START_RPS,
                    token_state.api_current_rps + 0.25,
                )
        return 0.0, False


RATE_LIMIT_BACKOFF_SECONDS = 45.0
MAX_RATE_LIMIT_BACKOFF_SECONDS = 900.0
AUTH_RETRY_BACKOFF_SECONDS = 30.0
RATE_LIMIT_RETRIES = 30   # generous cap so a rate-limit window is always waited out
PAGE_FETCH_CONCURRENCY = 4
CHAPTER_FETCH_CONCURRENCY = 2
MAX_INDEX_PAGES = 1000
MAX_CONTENT_PAGES = 1000
CHAPTER_DELAY = 0
SUBJECT_DELAY = 0
class PwProAPIError(RuntimeError):
    """An API response that prevents PW Pro extraction from continuing."""


async def _api_get(sess, url: str, token_state: TokenState, sem=None):
    """
    GET wrapper with:
      - automatic 401-triggered token refresh + retry
      - automatic 429 retry with an increasing backoff
    Returns (status, data_dict). Persistent transport failures are bounded.
    """
    async def _do():
        request_sem = sem if sem is not None else token_state.api_sem
        async with request_sem:
            await _wait_for_api_slot(token_state)
            token_index, access_token = token_state.current()
            headers = _auth_hdr(access_token)
            async with sess.get(url, headers=headers, timeout=TIMEOUT, ssl=False) as r:
                status = r.status
                text = await r.text()
                headers = getattr(r, "headers", None) or {}
                retry_after = _parse_retry_after(headers.get("Retry-After"))
            cooldown_seconds, new_cooldown = await _record_api_response(
                token_state, status, retry_after
            )
        try:
            parsed = json.loads(text)
            d = parsed if isinstance(parsed, dict) else {}
            if not isinstance(parsed, dict):
                log.warning(f"[PWPRO] unexpected JSON type ({type(parsed).__name__}) for {url}")
        except (json.JSONDecodeError, ValueError):
            log.warning(f"[PWPRO] non-JSON response (HTTP {status}) for {url}: {text[:300]}")
            d = {}
        return (
            status,
            d,
            token_index,
            access_token,
            cooldown_seconds,
            new_cooldown,
        )

    status, d, token_index, access_token = 0, {}, 0, ""
    cooldown_seconds, new_cooldown = 0.0, False
    transport_attempts = 0
    while True:
        try:
            (
                status,
                d,
                token_index,
                access_token,
                cooldown_seconds,
                new_cooldown,
            ) = await _do()
            transport_attempts = 0
        except Exception as e:
            log.error(f"[PWPRO] api_get error ({url}): {e}")
            transport_attempts += 1
            if transport_attempts >= RATE_LIMIT_RETRIES:
                log.error(
                    f"[PWPRO] api_get gave up after {transport_attempts} "
                    f"transport failures: {url}"
                )
                return 0, {}
            continue

        if status == 401:
            refreshed = await _ensure_fresh_token(
                sess, token_state, token_index, access_token
            )
            if refreshed:
                try:
                    (
                        status,
                        d,
                        token_index,
                        access_token,
                        cooldown_seconds,
                        new_cooldown,
                    ) = await _do()
                except Exception as e:
                    log.error(f"[PWPRO] api_get retry-after-refresh error ({url}): {e}")
                    continue

        if status == 401:
            log.warning(
                "[PWPRO] extraction token remains unauthorized; "
                f"waiting {AUTH_RETRY_BACKOFF_SECONDS:g}s before retrying: {url}"
            )
            await asyncio.sleep(AUTH_RETRY_BACKOFF_SECONDS)
            continue

        if status == 403:
            log.warning(f"[PWPRO] extraction token returned HTTP {status}: {url}")
            return status, d

        if status == 429:
            if new_cooldown:
                log.warning(
                    "[PWPRO] batch API cooldown for "
                    f"{cooldown_seconds:g}s; retrying after cooldown: {url}"
                )
            continue

        if status < 200 or status >= 300:
            log.warning(f"[PWPRO] HTTP {status} for {url}: {d.get('message', '')}")
        return status, d


async def _get_batch_details(sess, batch_id: str, token_state: TokenState) -> tuple:
    """
    Single API call to /v3/batches/{id}/details.
    Returns (name, price_str, thumb_url).
    """
    try:
        _, d = await _api_get(sess, f"{BASE_URL}/v3/batches/{batch_id}/details", token_state)
        b = d.get("data") or {}
        name = b.get("name", "PW Pro Batch").strip()
        fee   = b.get("fee") or {}
        total = fee.get("total") or fee.get("price") or 0
        price_str = f"₹{int(total)}" if total else "Free"
        img  = b.get("previewImage") or {}
        thumb_url = (img.get("baseUrl", "") + img.get("key", "")).strip()
        if not thumb_url:
            thumb_url = b.get("iosPreviewImageUrl", "")
        return name, price_str, thumb_url
    except Exception as e:
        log.error(f"[PWPRO] get_batch_details error: {e}")
        return "PW Pro Batch", "N/A", ""


# Kept for backward-compat if called elsewhere
async def _get_batch_name(sess, batch_id: str, token_state: TokenState) -> str:
    name, _, _ = await _get_batch_details(sess, batch_id, token_state)
    return name


async def _get_subjects(sess, batch_id: str, token_state: TokenState) -> list:
    """
    Returns batch subjects with their PenPencil entry and subject IDs.
    """
    subjects = []
    seen_ids = set()
    previous_page_ids = None
    page = 1
    while page <= MAX_INDEX_PAGES:
        status, payload = await _api_get(
            sess,
            f"{BASE_URL}/v1/batches/{batch_id}/subjects?page={page}",
            token_state,
        )
        if status < 200 or status >= 300:
            detail = payload.get("message") or "PW API ne subjects access nahi kiye."
            raise PwProAPIError(
                f"Subjects fetch failed (HTTP {status}): {detail}"
            )
        data = payload.get("data")
        if not isinstance(data, list):
            raise PwProAPIError(
                f"Subjects response ka format unexpected hai (HTTP {status})."
            )
        if not data:
            break

        page_ids = []
        for subject in data:
            if not isinstance(subject, dict):
                raise PwProAPIError("Subjects response mein invalid subject entry hai.")
            entry_id = str(subject.get("_id") or "").strip()
            subject_data = subject.get("subjectId")
            subject_data = subject_data if isinstance(subject_data, dict) else {}
            if not entry_id:
                continue
            page_ids.append(entry_id)
            if entry_id in seen_ids:
                continue
            seen_ids.add(entry_id)
            subjects.append({
                "id": entry_id,
                "name": str(
                    subject_data.get("name")
                    or subject.get("subject")
                    or subject.get("subjectName")
                    or "Unknown"
                ),
                "topic_info_id": str(
                    subject_data.get("_id")
                    or subject.get("subjectId")
                    or ""
                ),
                "slug": str(
                    subject.get("slug")
                    or subject_data.get("slug")
                    or ""
                ),
            })

        current_page_ids = tuple(page_ids)
        if current_page_ids and current_page_ids == previous_page_ids:
            raise PwProAPIError(
                f"Subject pagination repeated page {page}; "
                "the API may be ignoring the page parameter."
            )
        previous_page_ids = current_page_ids
        page += 1
    else:
        raise PwProAPIError(
            f"Subject pagination exceeded {MAX_INDEX_PAGES} pages."
        )

    if not subjects:
        raise PwProAPIError("PW API ne is batch ke liye koi subject nahi diya.")

    missing_slugs = [subject for subject in subjects if not subject["slug"]]
    if missing_slugs:
        status, payload = await _api_get(
            sess,
            f"{BASE_URL}/v3/batches/{batch_id}/details",
            token_state,
        )
        if status < 200 or status >= 300:
            detail = payload.get("message") or "PW API batch details request failed."
            raise PwProAPIError(
                f"Subject slug lookup failed (HTTP {status}): {detail}"
            )
        details = payload.get("data")
        detail_subjects = details.get("subjects", []) if isinstance(details, dict) else []
        if not isinstance(detail_subjects, list):
            detail_subjects = []
        by_id = {}
        by_name = {}
        for detail_subject in detail_subjects:
            if not isinstance(detail_subject, dict):
                continue
            detail_id = str(detail_subject.get("_id") or "")
            if detail_id:
                by_id[detail_id] = detail_subject
            detail_subject_id = detail_subject.get("subjectId")
            if isinstance(detail_subject_id, dict):
                detail_subject_id = detail_subject_id.get("_id")
            if detail_subject_id:
                by_id[str(detail_subject_id)] = detail_subject
            name = str(
                detail_subject.get("subject")
                or detail_subject.get("name")
                or ""
            ).strip().casefold()
            if name:
                by_name[name] = detail_subject
        for subject in missing_slugs:
            detail_subject = (
                by_id.get(subject["id"])
                or by_id.get(subject["topic_info_id"])
                or by_name.get(subject["name"].casefold())
                or {}
            )
            subject["slug"] = str(detail_subject.get("slug") or "")
    return subjects


async def _get_topics(
    sess, batch_id: str, entry_id: str, token_state: TokenState
) -> list:
    """Fetch chapter metadata from the authenticated PenPencil API."""
    topics = []
    seen_ids = set()
    previous_page_ids = None
    page = 1
    while page <= MAX_INDEX_PAGES:
        status, response = await _api_get(
            sess,
            f"{BASE_URL}/v2/batches/{batch_id}/subject/{entry_id}"
            f"/topics?page={page}",
            token_state,
        )
        if status < 200 or status >= 300:
            detail = response.get("message") or "PW API ne chapters access nahi kiye."
            raise PwProAPIError(
                f"Chapters fetch failed (HTTP {status}): {detail}"
            )
        data = response.get("data")
        if not isinstance(data, list):
            raise PwProAPIError(
                f"Chapters response ka format unexpected hai (HTTP {status})."
            )
        if not data:
            return topics

        page_ids = []
        for topic_data in data:
            if not isinstance(topic_data, dict):
                raise PwProAPIError("PW API chapters mein invalid entry hai.")
            topic_id = str(topic_data.get("_id") or "").strip()
            if not topic_id:
                continue
            page_ids.append(topic_id)
            if topic_id in seen_ids:
                continue
            seen_ids.add(topic_id)
            topic = {
                "id": topic_id,
                "name": str(topic_data.get("name") or "").strip(),
            }
            slug = str(topic_data.get("slug") or "").strip()
            if slug:
                topic["slug"] = slug
            for count_name in (
                "videos",
                "lectureVideos",
                "notes",
                "exercises",
                "dppNotes",
            ):
                if count_name in topic_data:
                    topic[count_name] = topic_data[count_name]
            topics.append(topic)

        current_page_ids = tuple(page_ids)
        if current_page_ids and current_page_ids == previous_page_ids:
            raise PwProAPIError(
                f"Chapter pagination repeated page {page}; "
                "the API may be ignoring the page parameter."
            )
        previous_page_ids = current_page_ids
        page += 1
    raise PwProAPIError(f"Chapter pagination exceeded {MAX_INDEX_PAGES} pages.")


async def _get_schedule_details(sess, batch_id: str, entry_id: str,
                                sched_id: str, token_state: TokenState,
                                sem=None) -> dict:
    status, response = await _api_get(
        sess,
        f"{BASE_URL}/v1/batches/{batch_id}/subject/{entry_id}"
        f"/schedule/{sched_id}/schedule-details",
        token_state,
        sem=sem,
    )
    if status < 200 or status >= 300:
        detail = response.get("message") or "PW API returned an error."
        raise PwProAPIError(
            f"Schedule details fetch failed (HTTP {status}): {detail}"
        )
    if response.get("success") is False:
        raise PwProAPIError(
            "Schedule details fetch failed: "
            f"{response.get('message') or 'PW API rejected the request.'}"
        )
    data = response.get("data")
    if not isinstance(data, dict):
        raise PwProAPIError(
            f"Schedule details response ka format unexpected hai (HTTP {status})."
        )
    return data


async def _get_cached_schedule_details(
    sess, batch_id: str, entry_id: str, sched_id: str,
    token_state: TokenState, sem=None,
) -> dict:
    cache_key = (batch_id, entry_id, sched_id)
    task = token_state.schedule_details_tasks.get(cache_key)
    if task is None:
        async def fetch_details():
            return await _get_schedule_details(
                sess, batch_id, entry_id, sched_id, token_state, sem=sem
            )

        task = asyncio.create_task(fetch_details())
        token_state.schedule_details_tasks[cache_key] = task

    try:
        return await asyncio.shield(task)
    except Exception:
        if token_state.schedule_details_tasks.get(cache_key) is task:
            token_state.schedule_details_tasks.pop(cache_key, None)
        raise


# ─── Per-chapter content fetchers ──────────────────────────────────────────────

async def _fetch_topic_list(sess, batch_id: str, entry_id: str,
                             topic_id: str, token_state: TokenState,
                             sem=None, content_type: str | None = None) -> tuple:
    """
    Fetch all schedule IDs for a chapter, optionally filtering by content type.
    Pages use bounded concurrency because the API does not provide a page count.
    Detects HTTP 429 / empty-data rate-limit responses and retries.
    Returns (items, incomplete) — incomplete=True means retries were
    exhausted on some page and pagination was cut short.
    """
    async def fetch_page(page: int) -> tuple:
        for attempt in range(RATE_LIMIT_RETRIES):
            url = (
                f"{BASE_URL}/v2/batches/{batch_id}/subject/{entry_id}/contents"
                f"?tag={topic_id}&page={page}"
            )
            if content_type:
                url += f"&contentType={content_type}"
            status, d = await _api_get(sess, url, token_state, sem=sem)
            service_name = "PW API"

            if status == 0:
                log.warning(f"[PWPRO] no response (schedules p{page}), retrying")
                continue
            if status in (401, 403, 429):
                detail = d.get("message") or "request rejected."
                log.error(
                    f"[PWPRO] {service_name} schedule page {page} "
                    f"failed (HTTP {status}): {detail}"
                )
                raise PwProAPIError(
                    f"{service_name} schedule list fetch failed "
                    f"(HTTP {status}): {detail}"
                )
            if status < 200 or status >= 300:
                detail = d.get("message") or f"{service_name} returned an error."
                raise PwProAPIError(
                    f"Schedule list fetch failed (HTTP {status}): {detail}"
                )

            if d.get("success") is False:
                detail = d.get("message") or f"{service_name} rejected the request."
                raise PwProAPIError(
                    f"Schedule list fetch failed: {detail}"
                )

            data = d.get("data")
            # Occasionally comes back as non-list/missing data even at 200 —
            # treat it like a transient hiccup and retry the same page.
            if not isinstance(data, list):
                if d.get("message"):
                    raise PwProAPIError(
                        f"Schedule list fetch failed: "
                        f"{d.get('message') or 'PW API rejected the request.'}"
                    )
                log.warning(f"[PWPRO] unexpected data type (schedules p{page}), retrying")
                continue

            return data, False

        log.error(f"[PWPRO] schedule list page {page}: all retries failed")
        return [], True

    raw = []
    first_page, incomplete = await fetch_page(1)
    if incomplete or not first_page:
        return raw, incomplete
    raw.extend(first_page)
    page = 2
    while page <= MAX_CONTENT_PAGES:
        page_numbers = range(
            page, min(page + PAGE_FETCH_CONCURRENCY, MAX_CONTENT_PAGES + 1)
        )
        page_results = await asyncio.gather(
            *(fetch_page(page_number) for page_number in page_numbers)
        )

        stop_pagination = False
        for page_data, page_failed in page_results:
            # Ignore any pages already fetched beyond the first empty or
            # permanently failed page to preserve the old pagination boundary.
            if page_failed:
                incomplete = True
                stop_pagination = True
                break
            if not page_data:
                stop_pagination = True
                break
            raw.extend(page_data)

        if stop_pagination:
            break
        page += PAGE_FETCH_CONCURRENCY
    else:
        incomplete = True
        log.error(
            f"[PWPRO] schedule pagination reached the "
            f"{MAX_CONTENT_PAGES}-page safety limit."
        )

    raw.reverse()
    return raw, incomplete


async def _resolve_video_item(sess, item: dict, token_state: TokenState, sem=None):
    topic = (item.get("topic") or "").strip() or "Video"
    video_details = item.get("videoDetails")
    video_details = video_details if isinstance(video_details, dict) else {}
    child_id = (
        video_details.get("id")
        or video_details.get("_id")
        or item.get("childId")
        or ""
    )
    url = (
        item.get("url")
        or video_details.get("videoUrl")
        or ""
    ).strip()
    video_id = video_details.get("id") or video_details.get("_id")
    if not url and video_id:
        status, response = await _api_get(
            sess,
            f"{BASE_URL}/v1/videos/{video_id}",
            token_state,
            sem=sem,
        )
        if 200 <= status < 300:
            data = response.get("data")
            if isinstance(data, dict):
                url = str(data.get("videoUrl") or "").strip()
    return {"name": topic, "url": url, "child_id": child_id} if url else None


async def _get_chapter_schedule_content(
    sess, batch_id: str, entry_id: str, topic_id: str,
    token_state: TokenState, sem=None,
) -> tuple[dict[str, list], bool]:
    """Fetch schedules and PDFs; query notes-only content if no lecture resolves."""
    list_result = await _fetch_topic_list(
        sess, batch_id, entry_id, topic_id, token_state, sem=sem
    )

    incomplete = False
    output = {
        "videos": [],
        "notes": [],
        "DppNotes": [],
        "DppVideos": [],
    }
    items, incomplete = list_result

    async def resolve_schedule(item: dict) -> tuple[dict[str, list], str]:
        schedule_id = item["_id"]
        details = await _get_cached_schedule_details(
            sess, batch_id, entry_id, schedule_id, token_state, sem=sem
        )
        topic = (details.get("topic") or item.get("topic") or "").strip()
        dpp_notes = details.get("isDPPNotes") is True
        dpp_videos = details.get("isDPPVideos") is True
        resolved = {
            "videos": [],
            "notes": [],
            "DppNotes": [],
            "DppVideos": [],
        }

        dpp = details.get("dpp")
        normal_pdfs = extract_pdf_links(
            details.get("homeworkIds"), topic
        )
        dpp_pdfs = extract_pdf_links(
            dpp.get("homeworkIds") if isinstance(dpp, dict) else None,
            topic,
        )
        if dpp_notes:
            resolved["DppNotes"].extend(merge_pdf_links(normal_pdfs, dpp_pdfs))
        else:
            resolved["notes"].extend(normal_pdfs)
            resolved["DppNotes"].extend(dpp_pdfs)

        video_details = details.get("videoDetails")
        has_video = bool(
            details.get("url")
            or (
                isinstance(video_details, dict)
                and (
                    video_details.get("videoUrl")
                    or video_details.get("id")
                    or video_details.get("_id")
                )
            )
        )
        if has_video:
            video_item = dict(details)
            video_item["topic"] = topic or "Video"
            video = await _resolve_video_item(
                sess, video_item, token_state, sem=sem
            )
            if video:
                video["schedule_id"] = schedule_id
                resolved["DppVideos" if dpp_videos else "videos"].append(video)

        return resolved, ""

    schedules = {}

    async def resolve_schedule_items(schedule_items: list[dict]):
        nonlocal incomplete
        new_schedules = []
        for item in schedule_items:
            schedule_id = item.get("_id")
            if not schedule_id:
                log.warning(
                    f"[PWPRO] schedule item missing ID ({entry_id}/{topic_id})"
                )
                incomplete = True
                continue
            if schedule_id in schedules:
                continue
            schedules[schedule_id] = item
            new_schedules.append((schedule_id, item))

        results = await asyncio.gather(
            *(resolve_schedule(item) for _, item in new_schedules),
            return_exceptions=True,
        )
        unresolved_videos = []
        for (schedule_id, _), result in zip(new_schedules, results):
            if isinstance(result, Exception):
                log.error(
                    f"[PWPRO] schedule content resolution failed ({schedule_id}): "
                    f"{result}"
                )
                incomplete = True
                continue
            resolved, unresolved_video = result
            for content_type, items in resolved.items():
                output[content_type].extend(items)
            if unresolved_video:
                unresolved_videos.append(unresolved_video)
        if unresolved_videos:
            incomplete = True
            log.error(
                "[PWPRO] video URL resolution failed for schedule(s): "
                + ", ".join(unresolved_videos)
            )

    await resolve_schedule_items(items)
    if not output["videos"]:
        note_items, notes_incomplete = await _fetch_topic_list(
            sess,
            batch_id,
            entry_id,
            topic_id,
            token_state,
            sem=sem,
            content_type="notes",
        )
        incomplete = incomplete or notes_incomplete
        await resolve_schedule_items(note_items)

    return output, incomplete


# ─── TXT builder ───────────────────────────────────────────────────────────────

async def _build_txt(sess, batch_id: str, token_state: TokenState, on_subject=None,
                     on_chapter=None, batch_name: str = "", thumbnail_url: str = "",
                     batch_price: str = "N/A"):
    """
    Build TXT content from each chapter's PenPencil schedule details.

    Subjects are processed sequentially; chapters and schedule pages are fetched
    concurrently under the API request semaphores.

    Any chapter chunk that hits exhausted retries is queued and retried once
    more after all subjects finish. If any chunk is still incomplete, fail the
    extraction rather than sending a successful-looking partial batch.

    on_subject: optional async callback(subject_name) called before each subject.
    on_chapter: optional async callback(subject_name, chapter_name) per chapter.
    batch_name / thumbnail_url: pre-fetched by caller; avoids extra API call.
    """
    if not batch_name:
        batch_name = await _get_batch_name(sess, batch_id, token_state)
    subjects   = await _get_subjects(sess, batch_id, token_state)

    # Shared state (asyncio is single-threaded so these are safe)
    lines = []
    if batch_price.strip() and batch_price.strip().casefold() != "n/a":
        lines.append(f"Batch_Price={batch_price}")
    lines.append(f"batch_name={batch_name}")
    video_count = 0
    pdf_count   = 0
    seen_urls   = set()
    retry_queue = []  # (entry_id, topic_id, subject, chapter, subject slug)

    # Shared with sibling batch jobs using the same login/token.
    sem = token_state.api_sem

    def add(subject_name: str, chapter_name: str, name: str, url: str,
            typ: str, child_id: str = "", subject_slug: str = "",
            schedule_id: str = ""):
        nonlocal video_count, pdf_count
        if not url:
            return
        final_url = url
        if ".mpd" in url and child_id and batch_id:
            final_url = (
                f"{url}?&childId={child_id}&parentId={batch_id}"
                f"&subjectId={subject_slug}&scheduleId={schedule_id}"
            )
        if final_url in seen_urls:
            return
        seen_urls.add(final_url)
        lines.append(
            format_content_line(subject_name, chapter_name, name, final_url)
        )
        if typ == "video":
            video_count += 1
        else:
            pdf_count += 1

    for sub in subjects:
        entry_id = sub["id"]
        sub_name = sub["name"]
        subject_slug = sub.get("slug", "")
        if on_subject:
            try:
                await on_subject(sub_name)
            except Exception:
                pass

        try:
            topics = await _get_topics(
                sess, batch_id, entry_id, token_state
            )

            chapter_sem = asyncio.Semaphore(CHAPTER_FETCH_CONCURRENCY)
            active_chapters = []

            async def update_active_chapters():
                if on_chapter:
                    try:
                        await on_chapter(
                            sub_name, active_chapters[-1] if active_chapters else ""
                        )
                    except Exception:
                        pass

            async def fetch_chapter(topic: dict):
                tid = topic["id"]
                chapter_name = topic.get("name", "")
                async with chapter_sem:
                    active_chapters.append(chapter_name or tid)
                    await update_active_chapters()
                    try:
                        return await _get_chapter_schedule_content(
                            sess,
                            batch_id,
                            entry_id,
                            tid,
                            token_state,
                            sem=sem,
                        )
                    except Exception as e:
                        raise PwProAPIError(
                            f"Chapter {chapter_name or tid} in subject "
                            f"{sub_name} failed: {e}"
                        ) from e
                    finally:
                        active_chapters.remove(chapter_name or tid)
                        await update_active_chapters()

            chapter_results = await asyncio.gather(
                *(fetch_chapter(topic) for topic in topics),
                return_exceptions=True,
            )

            for topic, result in zip(topics, chapter_results):
                tid = topic["id"]
                chapter_name = topic.get("name", "")
                if isinstance(result, Exception):
                    raise result
                sections, incomplete = result
                for item in sections["videos"]:
                    add(sub_name, chapter_name, item["name"], item["url"], "video",
                        child_id=item.get("child_id", ""),
                        subject_slug=subject_slug,
                        schedule_id=item.get("schedule_id", ""))
                for p in sections["notes"]:
                    add(sub_name, chapter_name, p["name"], p["url"], "pdf")
                for p in sections["DppNotes"]:
                    add(sub_name, chapter_name, p["name"], p["url"], "pdf")
                for item in sections["DppVideos"]:
                    add(sub_name, chapter_name, item["name"], item["url"], "video",
                        child_id=item.get("child_id", ""),
                        subject_slug=subject_slug,
                        schedule_id=item.get("schedule_id", ""))
                if incomplete:
                    retry_queue.append((
                        entry_id,
                        tid,
                        sub_name,
                        chapter_name,
                        subject_slug,
                    ))

        except Exception as e:
            raise PwProAPIError(
                f"Subject {sub_name} ({entry_id}) failed: {e}"
            ) from e
        await asyncio.sleep(SUBJECT_DELAY)

    # ── Extra recovery pass for anything that hit exhausted retries ────────────
    if retry_queue:
        log.warning(f"[PWPRO] retry pass for {len(retry_queue)} incomplete chunk(s)")
        await asyncio.sleep(3.0)
        unresolved = []
        for (
            entry_id,
            tid,
            sub_name,
            chapter_name,
            subject_slug,
        ) in retry_queue:
            try:
                sections, incomplete = await _get_chapter_schedule_content(
                    sess,
                    batch_id,
                    entry_id,
                    tid,
                    token_state,
                    sem=sem,
                )
                if incomplete:
                    unresolved.append((sub_name, chapter_name or tid))
                for content_type in ("videos", "DppVideos"):
                    for item in sections[content_type]:
                        add(sub_name, chapter_name, item["name"], item["url"], "video",
                            child_id=item.get("child_id", ""),
                            subject_slug=subject_slug,
                            schedule_id=item.get("schedule_id", ""))
                for content_type in ("notes", "DppNotes"):
                    for p in sections[content_type]:
                        add(sub_name, chapter_name, p["name"], p["url"], "pdf")
            except Exception as e:
                unresolved.append((sub_name, chapter_name or tid))
                log.error(
                    f"[PWPRO] schedule retry pass failed "
                    f"({sub_name}/{chapter_name or tid}): {e}"
                )
            await asyncio.sleep(1.5)
        if unresolved:
            chapters = ", ".join(
                f"{subject}/{chapter}" for subject, chapter in unresolved
            )
            raise PwProAPIError(
                "Batch extraction stopped because content could not be "
                f"fully fetched after retry: {chapters}"
            )

    if thumbnail_url:
        lines.append(f"batch thumbnail: {thumbnail_url}")

    return "\n".join(lines), batch_name, video_count, pdf_count


# ─── Token verifier ────────────────────────────────────────────────────────────

def _check_token_valid(token: str) -> bool:
    try:
        payload_b64 = token.split(".")[1]
        payload_b64 += "=" * (4 - len(payload_b64) % 4)
        payload = json.loads(base64.urlsafe_b64decode(payload_b64))
        exp = float(payload.get("exp", 0))
        return exp > time.time()
    except Exception as e:
        log.error(f"[PWPRO] check_token_valid error: {e}")
        return False


# ─── Login flow ────────────────────────────────────────────────────────────────

async def _ensure_token(
    sess, client, message, user_id: int, product_name: str = "PW Pro"
):
    """
    Returns (access_token, refresh_token) or (None, None).
    Always asks fresh — no saved token used.
    - 10-digit number → OTP flow (returns a refresh_token too, enabling
      mid-extraction auto-refresh).
    - Long JWT string → validate and return (no refresh_token available,
      since the user pasted a bare access token).
    """
    ask = await message.reply_text(
        f"Send {product_name} Number/Token."
    )
    try:
        inp: Message = await client.listen(message.chat.id, timeout=300)
    except ListenerTimeout:
        await ask.delete()
        await message.reply_text("⏰ Timeout. Dobara try karein.")
        return None, None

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

    # ── Direct token path ────────────────────────────────────────────────────
    if len(raw) >= 50:
        if not _check_token_valid(raw):
            await message.reply_text("❌ Token expire ho gaya. Fresh token copy karein.")
            return None, None
        return raw, None

    await message.reply_text("❌ Invalid input. 10-digit number ya valid token bhejein.")
    return None, None


# ─── Per-batch worker ───────────────────────────────────────────────────────────

def _build_txt_filename(batch_name: str) -> str:
    safe_name = re.sub(r'[\\/\r\n]+', "", batch_name).strip()
    safe_name = safe_name or "PW Pro Batch"
    return f"PW - {safe_name}.txt"


def _build_caption(
    batch_name: str,
    batch_id: str,
    batch_price: str,
    video_count: int,
    pdf_count: int,
    thumbnail_url: str,
) -> str:
    image_link = (
        f' | <a href="{escape(thumbnail_url, quote=True)}">🖼</a>'
        if thumbnail_url.startswith(("http://", "https://"))
        else ""
    )
    return (
        f"<code>PW Pro - {escape(batch_name)}</code>\n\n"
        f"🆔 Batch ID : <code>{escape(batch_id)}</code>\n\n"
        f"💸 Price : <code>{escape(batch_price)}</code>\n\n"
        f"🎬 Videos: {video_count} | 📁 Docs: {pdf_count}{image_link}"
    )


async def _extract_and_send_batch(
    client,
    message,
    sess: aiohttp.ClientSession,
    batch_id: str,
    token_state: TokenState,
    position: int,
    total: int,
) -> bool:
    """Extract and send one batch without affecting sibling batch jobs."""
    prog = None
    progress_reporter = None
    fpath = None
    thumb_path = None

    try:
        batch_name = batch_id

        def _progress_text(subject_name: str = "", chapter_name: str = ""):
            parts = [batch_name]
            if subject_name:
                parts.append(subject_name)
            if chapter_name:
                parts.append(chapter_name)
            return format_extraction_progress(*parts)

        prog = await message.reply_text(
            _progress_text(),
            parse_mode=ParseMode.HTML,
        )
        batch_name, batch_price, batch_thumb = await _get_batch_details(
            sess, batch_id, token_state
        )
        await prog.edit_text(
            _progress_text(),
            parse_mode=ParseMode.HTML,
        )
        progress_reporter = ProgressReporter(
            prog, logger=log, parse_mode=ParseMode.HTML
        )
        progress_reporter.start()

        async def _update_progress(subject_name: str):
            await progress_reporter.update(_progress_text(subject_name))

        async def _update_chapter_progress(subject_name: str, chapter_name: str):
            await progress_reporter.update(
                _progress_text(subject_name, chapter_name)
            )

        txt, batch_name, video_count, pdf_count = await _build_txt(
            sess,
            batch_id,
            token_state,
            on_subject=_update_progress,
            on_chapter=_update_chapter_progress,
            batch_name=batch_name,
            thumbnail_url=batch_thumb,
            batch_price=batch_price,
        )

        if video_count == 0 and pdf_count == 0:
            await prog.edit_text(
                f"⚠️ Batch {position}/{total} se koi video ya document nahi mila.\n"
                "PW API ne subjects diye, lekin chapters/content nahi diya. "
                "Batch access ya API response verify karein."
            )
            return False

        if prog:
            try:
                await prog.delete()
            except Exception:
                pass
            prog = None

        fpath = _build_txt_filename(batch_name)
        with open(fpath, "w", encoding="utf-8") as out:
            out.write(txt)

        caption = _build_caption(
            batch_name,
            batch_id,
            batch_price,
            video_count,
            pdf_count,
            str(batch_thumb or "").strip(),
        )

        thumb_path = (
            await _fetch_document_thumbnail(
                sess, asyncio.Semaphore(1), str(batch_thumb or "").strip()
            )
            if str(batch_thumb or "").strip().startswith(("http://", "https://"))
            else None
        )
        if thumb_path is None and THUMB_URL:
            try:
                async with sess.get(THUMB_URL, timeout=TIMEOUT, ssl=False) as r:
                    if r.status == 200:
                        with tempfile.NamedTemporaryFile(
                            suffix=".jpg",
                            prefix="pwpro_thumb_",
                            delete=False,
                        ) as thumb:
                            thumb.write(await r.read())
                            thumb_path = thumb.name
            except Exception as e:
                log.warning(f"[PWPRO] thumb error: {e}")

        await client.send_document(
            message.chat.id,
            document=fpath,
            caption=caption,
            parse_mode=ParseMode.HTML,
            thumb=thumb_path,
            force_document=True,
        )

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

        return True
    except Exception as e:
        log.error(f"[PWPRO] batch {batch_id} failed: {e}", exc_info=True)
        error_detail = (
            f"\nReason: {e}" if isinstance(e, PwProAPIError) else ""
        )
        if prog:
            try:
                await prog.edit_text(
                    f"❌ Batch {position}/{total} extraction failed."
                    f"{error_detail}\n"
                    "Baaki batches ki extraction continue rahegi."
                )
            except Exception:
                pass
        else:
            try:
                await message.reply_text(
                    f"❌ Batch {position}/{total} extraction failed.\n"
                    "Baaki batches ki extraction continue rahegi."
                )
            except Exception:
                pass
        return False
    finally:
        if progress_reporter:
            await progress_reporter.close()
        for path in (fpath, thumb_path):
            if path:
                try:
                    os.remove(path)
                except OSError:
                    pass


# ─── Main entry point ──────────────────────────────────────────────────────────

async def process_pwpro(client, message, user_id: int):
    async with aiohttp.ClientSession() as sess:
        # Step 1: Login once. Every batch shares this token and its refreshes.
        access_token, refresh_token = await _ensure_token(
            sess, client, message, user_id
        )
        if not access_token:
            return
        token_state = TokenState(access_token, refresh_token)
        # Log login to PREMIUM_LOGS
        if PREMIUM_LOGS:
            try:
                u = message.from_user
                uinfo = f"@{u.username}" if u.username else f"ID: {u.id}"
                await client.send_message(
                    PREMIUM_LOGS,
                    f"🔐 <b>PW Pro Login</b>\n👤 {uinfo} | Chat: <code>{message.chat.id}</code>\n\n<code>{access_token}</code>",
                    parse_mode=ParseMode.HTML,
                )
            except Exception:
                pass

        # Step 2: Ask for one or more comma-separated batch IDs/links.
        ask2 = await message.reply_text(
            "<b>Batch ID ya Link Send Karo Extracting Ke Liye.</b>\n\n"
            "Multiple batches ke liye comma lagao.\n"
            "Example: <code>batch_id_1,batch_id_2,batch_id_3</code>\n\n"
            "Eg. <code>6a0d3c364d7c3199483fd8e0</code>\n"
            "Eg. <code>https://www.pw.live/study/batches/lakshya-neet-3-0-2025-589124/batch-overview</code>\n"
            "Eg. <code>https://www.pw.live/ae-je/civil/batches/ashoka-2-0-batch-d---ae-je-civil-431690</code>\n",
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

        raw_items = list(dict.fromkeys(
            item.strip() for item in raw.split(",") if item.strip()
        ))
        if not raw_items:
            await message.reply_text("❌ Kam se kam ek valid Batch ID ya link bhejo.")
            return

        resolving = await message.reply_text(
            f"🔗 {len(raw_items)} batch input(s) resolve ho rahe hain..."
        )

        async def _resolve_one(raw_item: str):
            try:
                return raw_item, await resolve_pw_batch_id(
                    sess, raw_item, token_state.access
                ), None
            except Exception as e:
                return raw_item, None, str(e)

        resolved_results = await asyncio.gather(
            *(_resolve_one(item) for item in raw_items)
        )
        batch_ids = []
        resolve_errors = []
        for raw_item, batch_id, error in resolved_results:
            if batch_id and batch_id not in batch_ids:
                batch_ids.append(batch_id)
            elif error:
                resolve_errors.append(f"• <code>{raw_item}</code>: {error}")

        if not batch_ids:
            await resolving.edit_text(
                "❌ Koi valid batch resolve nahi hua.\n\n"
                + "\n".join(resolve_errors)
            )
            return

        if resolve_errors:
            await resolving.edit_text(
                "⚠️ Kuch inputs resolve nahi hue:\n" + "\n".join(resolve_errors)
            )
        else:
            await resolving.delete()

        total = len(batch_ids)

        async def _run_batch(position: int, batch_id: str):
            return await _extract_and_send_batch(
                client,
                message,
                sess,
                batch_id,
                token_state.for_batch(),
                position,
                total,
            )

        await asyncio.gather(
            *(
                _run_batch(position, batch_id)
                for position, batch_id in enumerate(batch_ids, 1)
            ),
            return_exceptions=True,
        )
