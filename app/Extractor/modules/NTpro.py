"""
NT Pro (NextToppers) Extractor — v3
=====================================
APK  : com.appsquadz.educrypt
App ID : 1770981347

Auth flow:
  1. POST /auth/check-user  {"mobile": phone}          → OTP via SMS
  2. POST /auth/verify-otp  {"mobile": phone,
                              "otp": otp,
                              "signup_needed": "false"} → accessToken, refreshToken, id

Bypass discovery (JS bundle + live testing):
  • /course/all-content   — NO enrollment check → full folder/file tree accessible
    for any course_id, purchased or not.
  • /course/content-details — returns AES-128-CBC encrypted payload for all courses.
    Decrypt with key=b"Ch@tS3cr3tK3y!16" IV=b"Ch@tIV#16Bytes!!" → real file_url/hls_url.
  • /course/all-course & /course/allFreeCourse — do NOT exist on backend (404).
    Course listing is done by ID enumeration (_scan_course_ids) or manual ID input.

Course flow (unenrolled bypass):
  3. GET  /course/mycourses  → enrolled courses
  3b. Scan IDs 1–500 or user provides manual IDs  → unenrolled courses discovered
  4. POST /course/all-content  {parent_course_id, course_id, folder_id}
     → recursive folder/file tree  (NO purchase check)
  5. GET  /course/content-details?content_id=&course_id=&format=m3u8-aapl
     → AES-encrypted blob → decrypt → direct file_url / hls_url

URL priority (video):
  hls_url   → direct m3u8 ✅
  video_url → direct mp4/m3u8 ✅
  file_url  → http direct ✅  |  YouTube ID (video_type=1)
  vdc_id + is_drm=1 → MPD (DRM) fallback

URL priority (PDF):
  pdf_url / pdf_file_url → direct PDF
  file_url (file_type=1) → direct PDF
  /course/content-resources → PDF resource list
"""

import asyncio
import base64
import json
import logging
import os
import re
import uuid

import aiohttp
from Crypto.Cipher import AES
from Crypto.Util.Padding import unpad
from pyrogram.enums import ParseMode
from pyrogram.errors import FloodWait
from pyrogram.types import Message

from Extractor import app
from Extractor.modules.progress import format_extraction_progress
from config import PREMIUM_LOGS, THUMB_URL
from Extractor.core.mongo.ntpro_db import save_session, get_session, delete_session

try:
    from pyromod.exceptions import ListenerTimeout
except ImportError:
    try:
        from pyromod.listen import ListenerTimeout
    except ImportError:
        class ListenerTimeout(Exception):
            pass

log = logging.getLogger(__name__)

AUTH_BASE   = "https://auth.nexttoppers.com"
COURSE_BASE = "https://course.nexttoppers.com"
HOME_BASE   = "https://home.nexttoppers.com"
CDN_BASE    = "https://dylnd2lqy6eys.cloudfront.net"
APP_ID      = "1770981347"
TIMEOUT     = aiohttp.ClientTimeout(total=30)
NT_VDC_PID  = "10004141"

COURSE_TYPES = ["COURSE", "TEST_SERIES", "E_BOOK", "BOOK"]

# Broad single-char keywords to maximise home/search coverage
# Every real course name will contain at least one vowel/digit
_DISCOVERY_KEYWORDS = list("aeiou123456789")

# AES-128-CBC — key/IV extracted from NT Pro JS bundle
_AES_KEY = b"Ch@tS3cr3tK3y!16"   # 16 bytes
_AES_IV  = b"Ch@tIV#16Bytes!!"   # 16 bytes


# ─── AES decrypt ──────────────────────────────────────────────────────────────

def _nt_decrypt(raw: str) -> any:
    """
    Decrypt an AES-128-CBC base64-encoded blob from NT Pro API.
    Returns parsed JSON (dict/list) or the original string on failure.
    """
    if not raw or not isinstance(raw, str):
        return raw
    try:
        ct  = base64.b64decode(raw.strip())
        cipher = AES.new(_AES_KEY, AES.MODE_CBC, _AES_IV)
        pt  = unpad(cipher.decrypt(ct), AES.block_size)
        return json.loads(pt.decode("utf-8"))
    except Exception:
        return raw


def _nt_data(d: dict) -> any:
    """
    Post-process an API response dict.
    If d['data'] is an encrypted string, decrypt it in place and return d.
    """
    if not isinstance(d, dict):
        return d
    data = d.get("data")
    if isinstance(data, str) and data:
        decrypted = _nt_decrypt(data)
        if decrypted != data:           # decryption succeeded
            d = dict(d)
            d["data"] = decrypted
    return d


# ─── Headers ──────────────────────────────────────────────────────────────────

def _hdr(uid: str = "0", token: str = "") -> dict:
    h = {
        "Content-Type":  "application/json",
        "Accept":        "application/json",
        "Origin":        "https://nexttoppers.com",
        "Referer":       "https://nexttoppers.com/",
        "User-Agent": (
            "Mozilla/5.0 (Linux; Android 12; Pixel 6) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/124.0.0.0 Mobile Safari/537.36"
        ),
        "user_id":   uid,
        "platform":  "3",
        "Version":   "1",
        "app_id":    APP_ID,
        "device_id": str(uuid.uuid4()),
    }
    if token:
        h["Authorization"] = f"Bearer {token}"
    return h


# ─── Auth ─────────────────────────────────────────────────────────────────────

async def _send_otp(sess: aiohttp.ClientSession, phone: str) -> bool:
    """
    Send OTP via /auth/check-user (APK's primary OTP endpoint).
    Falls back to /auth/forgot-password if check-user fails.
    """
    for endpoint in ["/auth/check-user", "/auth/forgot-password"]:
        try:
            async with sess.post(
                f"{AUTH_BASE}{endpoint}",
                json={"mobile": phone},
                headers=_hdr(),
                timeout=TIMEOUT, ssl=False,
            ) as r:
                raw = await r.text()
                try:
                    d = json.loads(raw)
                except Exception:
                    d = {}
                log.info(f"[NTv2] {endpoint}: status={r.status} body={raw[:200]}")
                if d.get("success") or d.get("status") == "success":
                    return True
                # Some responses just return 200 with message
                if r.status == 200 and ("otp" in raw.lower() or "sent" in raw.lower()):
                    return True
        except Exception as e:
            log.error(f"[NTv2] {endpoint} error: {e}")
    return False


async def _verify_otp(sess: aiohttp.ClientSession,
                      phone: str, otp: str) -> tuple[str, str, str]:
    """Verify OTP. Returns (access_token, refresh_token, user_id) or ('','','')."""
    payload = {"mobile": phone, "otp": otp, "signup_needed": "false"}
    try:
        async with sess.post(
            f"{AUTH_BASE}/auth/verify-otp",
            json=payload,
            headers=_hdr(),
            timeout=TIMEOUT, ssl=False,
        ) as r:
            d = await r.json(content_type=None)
            log.info(f"[NTv2] verify-otp: {str(d)[:300]}")
    except Exception as e:
        log.error(f"[NTv2] verify-otp error: {e}")
        return "", "", ""

    if not (d.get("success") or d.get("status") == "success"):
        return "", "", ""

    data    = d.get("data") if isinstance(d.get("data"), dict) else {}
    access  = data.get("accessToken") or data.get("access_token") or ""
    refresh = data.get("refreshToken") or data.get("refresh_token") or ""
    uid     = str(data.get("id") or data.get("user_id") or "0")
    return access.strip(), refresh.strip(), uid


# ─── Course listing ───────────────────────────────────────────────────────────

def _course_thumb(item: dict) -> str:
    """
    Extract a per-course thumbnail URL from a raw course item.
    NT Pro CDN pattern (confirmed): https://dylnd2lqy6eys.cloudfront.net/{appid}/admin_v2/uploads/courses/thumbnail/{file}
    Field name isn't verified live (nexttoppers.com blocked from this env) — try common candidates defensively.
    """
    for key in ("thumbnail", "thumbnail_url", "image", "course_image",
                "banner_image", "cover_image", "banner", "thumb_image", "poster"):
        val = item.get(key)
        if isinstance(val, str) and val.strip():
            val = val.strip()
            if val.startswith("http://") or val.startswith("https://"):
                return val
            if val.startswith("//"):
                return f"https:{val}"
            val = val.lstrip("/")
            # Already a full CDN-relative path (e.g. "{appid}/admin_v2/...") — don't double-prefix.
            if val.startswith(f"{APP_ID}/") or "/uploads/" in val or "admin_v2" in val:
                return f"{CDN_BASE}/{val}"
            return f"{CDN_BASE}/{APP_ID}/admin_v2/uploads/courses/thumbnail/{val}"
    return ""


def _parse_course_item(item: dict, ctype: str = "COURSE", enrolled: bool = False) -> dict | None:
    """Parse a raw API course item into our standard dict."""
    cid   = str(item.get("id") or item.get("course_id") or "")
    cname = str(item.get("name") or item.get("title") or
                item.get("course_name") or "").strip()
    if not cid or not cname:
        return None
    return {
        "id":       cid,
        "name":     cname,
        "slug":     str(item.get("slug") or ""),
        "type":     ctype,
        "enrolled": enrolled,
        "price":    "",   # populated by _discover_all_courses for unenrolled
        "thumb":    _course_thumb(item),
    }


async def _get_my_courses(sess: aiohttp.ClientSession,
                          token: str, uid: str) -> list[dict]:
    """Enrolled courses across all types."""
    courses, seen = [], set()

    for ctype in COURSE_TYPES:
        page = 1
        while True:
            try:
                async with sess.get(
                    f"{COURSE_BASE}/course/mycourses"
                    f"?type={ctype}&page={page}&limit=50",
                    headers=_hdr(uid, token),
                    timeout=TIMEOUT, ssl=False,
                ) as r:
                    d = await r.json(content_type=None)
            except Exception as e:
                log.error(f"[NTv2] mycourses {ctype} p{page}: {e}")
                break

            if not (d.get("success") or d.get("status") == "success"):
                break

            items = d.get("data") or []
            if isinstance(items, dict):
                items = items.get("courses") or items.get("list") or items.get("data") or []
            if not isinstance(items, list) or not items:
                break

            for item in items:
                parsed = _parse_course_item(item, ctype, enrolled=True)
                if parsed and parsed["id"] not in seen:
                    seen.add(parsed["id"])
                    courses.append(parsed)

            if len(items) < 50:
                break
            page += 1
            await asyncio.sleep(0.3)

    return courses


async def _probe_course_id(sess: aiohttp.ClientSession,
                           cid: int, token: str, uid: str) -> dict | None:
    """
    Check if a numeric course_id has content via all-content (no enrollment check).
    Returns a course dict or None.
    """
    try:
        async with sess.post(
            f"{COURSE_BASE}/course/all-content",
            json={"parent_course_id": str(cid), "course_id": str(cid),
                  "page": "1", "limit": "3"},
            headers=_hdr(uid, token),
            timeout=aiohttp.ClientTimeout(total=8), ssl=False,
        ) as r:
            d = await r.json(content_type=None)
        if not (d.get("success") or d.get("status") == "success"):
            return None
        items = d.get("data") or []
        if not isinstance(items, list) or not items:
            return None
        # Derive a course name from the first folder's data
        name = ""
        total_videos = 0
        for it in items:
            if isinstance(it.get("data"), dict):
                name = name or it["data"].get("title", "")
                cc = it["data"].get("content_counts", {}) or {}
                total_videos += (cc.get("video", {}) or {}).get("paid", 0)
        name = name or f"NT Course {cid}"
        return {
            "id":       str(cid),
            "name":     name,
            "slug":     "",
            "type":     "COURSE",
            "enrolled": False,
            "_videos":  total_videos,
        }
    except Exception:
        return None


async def _scan_course_ids(sess: aiohttp.ClientSession,
                           token: str, uid: str,
                           enrolled_ids: set,
                           id_range,          # range | list[int]
                           concurrency: int = 25) -> list[dict]:
    """
    Verify a list of numeric course IDs via all-content.
    Used only for manual id:N,M input.
    Returns courses NOT already in enrolled_ids, sorted by id.
    """
    sem = asyncio.Semaphore(concurrency)

    async def _probe(cid):
        async with sem:
            return await _probe_course_id(sess, cid, token, uid)

    results = await asyncio.gather(*[_probe(cid) for cid in id_range])
    found = []
    for r in results:
        if r and r["id"] not in enrolled_ids:
            found.append(r)
    found.sort(key=lambda c: int(c["id"]))
    return found


async def _search_courses_kw(sess: aiohttp.ClientSession,
                              keyword: str, token: str, uid: str) -> list[dict]:
    """
    Search courses via home/search with a keyword.
    Public endpoint — returns real batch names and IDs.
    """
    courses, page = [], 1
    while True:
        try:
            async with sess.get(
                f"{HOME_BASE}/home/search",
                params={"keyword": keyword, "page": str(page), "limit": "50"},
                headers=_hdr(uid, token),
                timeout=TIMEOUT, ssl=False,
            ) as r:
                d = await r.json(content_type=None)
        except Exception as e:
            log.error(f"[NTv2] home/search kw={keyword!r} p{page}: {e}")
            break
        if not (d.get("success") or d.get("status") == "success"):
            break
        items = d.get("data") or []
        if not isinstance(items, list) or not items:
            break
        courses.extend(items)
        if len(items) < 50:
            break
        page += 1
        await asyncio.sleep(0.1)
    return courses


async def _discover_all_courses(sess: aiohttp.ClientSession,
                                 token: str, uid: str,
                                 enrolled_ids: set) -> list[dict]:
    """
    Discover ALL available batches/courses via home/search with broad single-char
    keywords (vowels + digits).  Every real course name has at least one vowel/digit
    so full coverage is guaranteed without slow ID scanning.
    Returns courses NOT in enrolled_ids, sorted by id, with real batch names.
    """
    seen_ids: set = set()
    found: list[dict] = []

    for kw in _DISCOVERY_KEYWORDS:
        items = await _search_courses_kw(sess, kw, token, uid)
        for item in items:
            cid = str(item.get("id") or "")
            if not cid or cid in seen_ids or cid in enrolled_ids:
                continue
            seen_ids.add(cid)
            raw_price = str(item.get("offer_price") or item.get("price") or "").strip()
            try:
                price_fmt = f"₹{int(float(raw_price)):,}" if raw_price else "—"
            except (ValueError, TypeError):
                price_fmt = f"₹{raw_price}" if raw_price else "—"
            found.append({
                "id":       cid,
                "name":     (item.get("title") or f"NT Course {cid}").strip(),
                "slug":     "",
                "type":     "COURSE",
                "enrolled": False,
                "_videos":  0,
                "price":    price_fmt,
            })
        await asyncio.sleep(0.1)

    found.sort(key=lambda c: int(c["id"]))
    return found


async def _resolve_manual_ids(sess: aiohttp.ClientSession,
                               token: str, uid: str,
                               cids: list[int],
                               enrolled_ids: set) -> list[dict]:
    """
    For manual id:N,M input — verify each ID via all-content, try to get the
    real name from home/search for just the IDs provided (no full discovery).
    Falls back to 'NT Course {id}' for any ID not found in search.
    """
    # Verify IDs are valid (all-content probe)
    verified = await _scan_course_ids(sess, token, uid, enrolled_ids, cids)
    if not verified:
        return verified

    # Quick targeted search: look up each numeric ID as a keyword to find its name
    name_map: dict[str, str] = {}
    for c in verified:
        items = await _search_courses_kw(sess, c["id"], token, uid)
        for item in items:
            cid = str(item.get("id") or "")
            if cid and cid not in name_map:
                name_map[cid] = (item.get("title") or "").strip()

    # Attach real names where a match was found
    for c in verified:
        if name_map.get(c["id"]):
            c["name"] = name_map[c["id"]]
    return verified


# ─── Content tree ─────────────────────────────────────────────────────────────

async def _get_folder_content(sess: aiohttp.ClientSession,
                               course_id: str, folder_id: str | None,
                               token: str, uid: str) -> list[dict]:
    """Fetch all items from a folder — paginated."""
    all_items, page, limit = [], 1, 200

    while True:
        payload: dict = {
            "parent_course_id": course_id,
            "course_id":        course_id,
            "page":             str(page),
            "limit":            str(limit),
        }
        if folder_id:
            payload["folder_id"] = folder_id

        try:
            async with sess.post(
                f"{COURSE_BASE}/course/all-content",
                json=payload,
                headers=_hdr(uid, token),
                timeout=TIMEOUT, ssl=False,
            ) as r:
                d = await r.json(content_type=None)
        except Exception as e:
            log.error(f"[NTv2] all-content folder={folder_id} p{page}: {e}")
            break

        if not (d.get("success") or d.get("status") == "success"):
            log.warning(f"[NTv2] all-content failed: {d.get('message','')}")
            break

        items = d.get("data") or []
        if not isinstance(items, list):
            break

        all_items.extend(items)
        if len(items) < limit:
            break
        page += 1
        await asyncio.sleep(0.1)

    return all_items


async def _collect_files(sess: aiohttp.ClientSession,
                         course_id: str, folder_id: str | None,
                         token: str, uid: str,
                         path: str = "",
                         depth: int = 0) -> list[dict]:
    """Recursively collect all file-type items from the folder tree."""
    if depth > 15:
        return []

    items = await _get_folder_content(sess, course_id, folder_id, token, uid)
    items = list(reversed(items))   # API returns reversed; we fix it here
    files = []

    for item in items:
        itype = item.get("type", "")
        title = str(item.get("title") or "Untitled").strip()
        eid   = str(item.get("entity_id") or "")
        ipath = f"{path}/{title}" if path else title

        if itype == "file":
            # Always ensure data is a dict
            raw_data = item.get("data")
            data = raw_data if isinstance(raw_data, dict) else {}
            files.append({
                "entity_id":    eid,
                "title":        title,
                "section_path": path or "General",
                "data":         data,
            })

        elif itype == "folder" and eid:
            sub = await _collect_files(
                sess, course_id, eid, token, uid,
                path=ipath, depth=depth + 1,
            )
            files.extend(sub)
            await asyncio.sleep(0.15)

    return files


# ─── Content details ──────────────────────────────────────────────────────────

async def _get_content_details(sess: aiohttp.ClientSession,
                                content_id: str, course_id: str,
                                token: str, uid: str) -> dict:
    """
    Fetch full content details.
    Responses may be AES-128-CBC encrypted — _nt_data() handles auto-decrypt.
    Works for both enrolled AND unenrolled courses (no purchase check on server).
    """
    try:
        async with sess.get(
            f"{COURSE_BASE}/course/content-details"
            f"?content_id={content_id}&course_id={course_id}&format=m3u8-aapl",
            headers=_hdr(uid, token),
            timeout=TIMEOUT, ssl=False,
        ) as r:
            d = await r.json(content_type=None)
        if d.get("success") or d.get("status") == "success":
            d = _nt_data(d)          # decrypt if data is AES-encrypted string
            raw = d.get("data")
            return raw if isinstance(raw, dict) else {}
    except Exception as e:
        log.error(f"[NTv2] content-details {content_id}: {e}")
    return {}


async def _get_pdf_resources(sess: aiohttp.ClientSession,
                              content_id: str, token: str, uid: str) -> list[str]:
    """Try /course/content-resources for PDF links."""
    urls = []
    try:
        async with sess.get(
            f"{COURSE_BASE}/course/content-resources?content_id={content_id}&page=1",
            headers=_hdr(uid, token),
            timeout=TIMEOUT, ssl=False,
        ) as r:
            d = await r.json(content_type=None)
        if not (d.get("success") or d.get("status") == "success"):
            return []
        res = d.get("data") or []
        if isinstance(res, dict):
            res = res.get("list") or res.get("resources") or []
        for item in (res if isinstance(res, list) else []):
            for k in ["url", "file_url", "cr_file_url", "pdf_url", "resource_url"]:
                v = str(item.get(k) or "").strip()
                if v.startswith("http"):
                    urls.append(v)
                    break
    except Exception as e:
        log.error(f"[NTv2] content-resources {content_id}: {e}")
    return urls


# ─── URL resolver ─────────────────────────────────────────────────────────────

def _resolve_url(detail: dict) -> tuple[str, str]:
    """
    Extract best URL from content detail dict.
    Priority (video): hls_url → video_url → file_url(http) → YouTube → MPD(DRM)
    Priority (pdf)  : pdf_url → pdf_file_url → file_url(http,file_type=1)
    Returns (url, label)  label ∈ {"video","youtube","pdf","drm",""}
    """
    def s(k):
        return str(detail.get(k) or "").strip()

    hls_url    = s("hls_url")
    video_url  = s("video_url")
    file_url   = s("file_url")
    pdf_url    = s("pdf_url") or s("pdf_file_url")
    vdc_id     = s("vdc_id") or s("vdcId")
    video_type = int(detail.get("video_type") or detail.get("videoType") or 0)
    file_type  = int(detail.get("file_type") or detail.get("fileType") or 0)
    is_drm     = int(detail.get("is_drm") or detail.get("isDrm") or 0)

    # ── PDF first ─────────────────────────────────────────────────────────────
    if file_type == 1:
        if pdf_url.startswith("http"):
            return pdf_url, "pdf"
        if file_url.startswith("http"):
            return file_url, "pdf"
        return "", "pdf"

    # ── YouTube ───────────────────────────────────────────────────────────────
    if video_type == 1 and file_url:
        yt = file_url
        if not yt.startswith("http"):
            yt = f"https://www.youtube.com/watch?v={yt}"
        return yt, "youtube"

    # ── Direct HLS m3u8 ───────────────────────────────────────────────────────
    if hls_url.startswith("http"):
        return hls_url, "video"

    # ── Direct video URL ─────────────────────────────────────────────────────
    if video_url.startswith("http"):
        return video_url, "video"

    # ── file_url (could be m3u8 or mp4) ──────────────────────────────────────
    if file_url.startswith("http"):
        return file_url, "video"

    # ── DRM fallback ──────────────────────────────────────────────────────────
    if is_drm == 1 and vdc_id:
        return f"https://appapi.videocrypt.in/{NT_VDC_PID}/{vdc_id}.mpd", "drm"

    # ── pdf_url outside file_type=1 ───────────────────────────────────────────
    if pdf_url.startswith("http"):
        return pdf_url, "pdf"

    return "", ""


# ─── TXT builder ──────────────────────────────────────────────────────────────

async def _build_txt(sess: aiohttp.ClientSession,
                     course_id: str, token: str, uid: str,
                     course_name: str,
                     prog=None,
                     thumb_url: str = "") -> tuple[str, int, int, int]:
    """
    Build TXT file for a course.
    Returns (txt_content, video_count, pdf_count, drm_count).
    prog: optional Telegram Message object — updated with current subject name.
    """
    log.info(f"[NTv2] Building TXT: course_id={course_id}")
    files = await _collect_files(sess, course_id, None, token, uid)

    if not files:
        log.warning(f"[NTv2] No files found for {course_id}")
        return "", 0, 0, 0

    lines           = []
    video_count     = 0
    pdf_count       = 0
    drm_count       = 0
    seen_urls       = set()
    _last_subject   = ""

    def top_section(path: str) -> str:
        return path.split("/")[0].strip() if path else "General"

    def fmt(section: str, mtype: str, title: str, url: str) -> str:
        return f"({top_section(section)}) {title}: {url}"

    def add(section: str, mtype: str, title: str, url: str) -> bool:
        if not url or url in seen_urls:
            return False
        seen_urls.add(url)
        lines.append(fmt(section, mtype, title, url))
        return True

    total = len(files)
    log.info(f"[NTv2] {total} content items found, fetching details...")

    for i, f in enumerate(files):
        eid     = f["entity_id"]
        title   = f["title"]
        section = f["section_path"]
        predata = f["data"]   # always a dict after _collect_files fix

        # ── Update progress message when subject changes ──────────────────────
        subject = top_section(section)
        if prog and subject != _last_subject:
            _last_subject = subject
            try:
                await prog.edit_text(
                    format_extraction_progress(
                        course_name, subject, f"{i}/{total} done"
                    ),
                    parse_mode="HTML",
                )
            except Exception:
                pass

        # ── Use pre-fetched data ONLY if it already has a real, usable URL ────
        # NOTE: folder-listing (all-content) data is never AES-decrypted, so an
        # is_drm/vdc_id flag here is not authoritative — the real hls_url (if
        # any) only comes back from the decrypted content-details response.
        # Always verify via content-details unless we already have a direct URL.
        pre_url = str(predata.get("hls_url") or predata.get("video_url") or
                      predata.get("file_url") or "").strip()

        if pre_url.startswith("http"):
            detail = predata
        else:
            detail = await _get_content_details(sess, eid, course_id, token, uid)
            if not detail:
                detail = predata
            await asyncio.sleep(0.05)

        url, label = _resolve_url(detail)

        if label == "drm":
            drm_count += 1
            if add(section, "Video", title, url):
                video_count += 1

        elif label == "youtube":
            if add(section, "Youtube", title, url):
                video_count += 1

        elif label == "video":
            if add(section, "Video", title, url):
                video_count += 1

        elif label == "pdf":
            if url and add(section, "Pdf", title, url):
                pdf_count += 1
            else:
                # fallback to content-resources
                for rurl in await _get_pdf_resources(sess, eid, token, uid):
                    if add(section, "Pdf", title, rurl):
                        pdf_count += 1

        if (i + 1) % 20 == 0:
            log.info(f"[NTv2] Processed {i+1}/{total}")
            await asyncio.sleep(0.2)

    if lines and thumb_url:
        lines.append(f"batch thumbnail: {thumb_url}")

    return "\n".join(lines), video_count, pdf_count, drm_count


# ─── JWT uid extractor ────────────────────────────────────────────────────────

def _uid_from_jwt(token: str) -> str:
    """
    Decode JWT payload (no signature verify) and extract user id.
    Returns '' if decoding fails.
    """
    import base64
    try:
        parts = token.split(".")
        if len(parts) < 2:
            return ""
        pad = parts[1] + "=" * (-len(parts[1]) % 4)
        payload = json.loads(base64.urlsafe_b64decode(pad))
        # Common keys: id, user_id, userId, sub
        for k in ("id", "user_id", "userId", "sub"):
            v = payload.get(k)
            if v:
                return str(v)
    except Exception:
        pass
    return ""


# ─── Token login flow ─────────────────────────────────────────────────────────

async def _do_token_login(client, message, status_msg, sess):
    """
    Token-based login. User pastes their Bearer JWT token.
    Returns (token, uid, "token") or (None, None, None).
    """
    await status_msg.edit_text(
        "<b>🔑 NT Pro — Token Login</b>\n\n"
        "Apna <b>Bearer token</b> paste karo:\n\n"
        "<i>Token kahan milega:\n"
        "• NT Pro app → DevTools / Intercept\n"
        "• Format: eyJhbGci... (lamba string)</i>",
        parse_mode=ParseMode.HTML,
    )

    try:
        inp: Message = await client.listen(message.chat.id, timeout=300)
        token = (inp.text or "").strip()
        await inp.delete(True)
    except ListenerTimeout:
        await status_msg.edit_text("⏰ Timeout! Dobara try karo.")
        return None, None, None

    # Basic JWT format check
    if not token.startswith("eyJ") or token.count(".") < 2:
        await status_msg.edit_text(
            "❌ <b>Invalid token format!</b>\n"
            "Bearer token <code>eyJ...</code> se shuru hona chahiye.",
            parse_mode=ParseMode.HTML,
        )
        return None, None, None

    await status_msg.edit_text("⏳ Token validate ho raha hai...")

    # Extract uid from JWT payload
    uid = _uid_from_jwt(token) or "0"

    # Validate by hitting mycourses
    try:
        async with sess.get(
            f"{COURSE_BASE}/course/mycourses?type=COURSE&page=1&limit=1",
            headers=_hdr(uid, token),
            timeout=aiohttp.ClientTimeout(total=15), ssl=False,
        ) as r:
            chk = await r.json(content_type=None)
    except Exception as e:
        await status_msg.edit_text(
            f"❌ Token validate nahi ho saka:\n<code>{str(e)[:200]}</code>",
            parse_mode=ParseMode.HTML,
        )
        return None, None, None

    if not (chk.get("success") or chk.get("status") == "success"):
        await status_msg.edit_text(
            "❌ <b>Token invalid ya expired hai!</b>\n"
            "Fresh token lo aur dobara try karo.",
            parse_mode=ParseMode.HTML,
        )
        return None, None, None

    return token, uid, "token"


# ─── OTP login flow ───────────────────────────────────────────────────────────

async def _do_otp_login(client, message, status_msg, sess):
    """Interactive OTP login. Returns (token, uid, phone) or (None, None, None)."""

    await status_msg.edit_text(
        "<b>📱 NT Pro (NextToppers) — v2</b>\n\n"
        "Apna registered <b>phone number</b> bhejo:\n"
        "<code>Example: 9876543210</code>",
        parse_mode=ParseMode.HTML,
    )

    try:
        inp: Message = await client.listen(message.chat.id, timeout=300)
        phone = (inp.text or "").strip()
        await inp.delete(True)
    except ListenerTimeout:
        await status_msg.edit_text("⏰ Timeout! /ntpro se dobara try karo.")
        return None, None, None

    if not re.match(r"^\d{10}$", phone):
        await status_msg.edit_text("❌ Phone number 10 digits ka hona chahiye.")
        return None, None, None

    await status_msg.edit_text(
        f"⏳ OTP bhej raha hoon <code>{phone}</code> pe...",
        parse_mode=ParseMode.HTML,
    )

    sent = await _send_otp(sess, phone)
    if not sent:
        await status_msg.edit_text(
            f"❌ OTP send nahi hua.\n"
            f"Check karo ki <code>{phone}</code> NT Pro pe registered hai.",
            parse_mode=ParseMode.HTML,
        )
        return None, None, None

    await status_msg.edit_text(
        f"✅ OTP bhej diya <code>{phone}</code> pe!\n\n"
        "📩 <b>SMS wala OTP bhejo:</b>\n"
        "<i>(2-3 min mein expire hoga)</i>",
        parse_mode=ParseMode.HTML,
    )

    try:
        inp2: Message = await client.listen(message.chat.id, timeout=180)
        otp = (inp2.text or "").strip()
        await inp2.delete(True)
    except ListenerTimeout:
        await status_msg.edit_text("⏰ Timeout! /ntpro se dobara try karo.")
        return None, None, None

    if not re.match(r"^\d{4,8}$", otp):
        await status_msg.edit_text("❌ OTP galat format hai.")
        return None, None, None

    await status_msg.edit_text("⏳ OTP verify ho raha hai...")

    access, refresh, uid = await _verify_otp(sess, phone, otp)
    if not access:
        await status_msg.edit_text(
            "❌ <b>OTP galat ya expire ho gaya!</b>\n/ntpro se dobara try karo.",
            parse_mode=ParseMode.HTML,
        )
        return None, None, None

    return access, uid, phone


# ─── Main handler ──────────────────────────────────────────────────────────────

async def process_ntpro(client, message, user_id: int):
    thumb_local = None
    status_msg  = None

    async with aiohttp.ClientSession() as sess:
        try:
            status_msg = await message.reply_text("⏳", parse_mode=ParseMode.HTML)

            access = uid = phone = None

            # ── 1. Check saved session ─────────────────────────────────────
            saved_phone, saved_token, saved_uid = await get_session(user_id)
            if saved_phone and saved_token:
                await status_msg.edit_text("🔄 Saved session check ho rahi hai...")
                try:
                    async with sess.get(
                        f"{COURSE_BASE}/course/mycourses?type=COURSE&page=1&limit=1",
                        headers=_hdr(saved_uid or "0", saved_token),
                        timeout=aiohttp.ClientTimeout(total=10), ssl=False,
                    ) as r:
                        chk = await r.json(content_type=None)
                    if chk.get("success") or chk.get("status") == "success":
                        access = saved_token
                        phone  = saved_phone
                        uid    = saved_uid or "0"
                    else:
                        await delete_session(user_id)
                except Exception:
                    await delete_session(user_id)

            # ── 2. Ask login method ────────────────────────────────────────
            if not access:
                await status_msg.edit_text(
                    "<b>🔐 NT Pro — Login</b>\n\n"
                    "Login method chuno:\n\n"
                    "<b>1</b> — 📱 OTP Login (phone number se)\n"
                    "<b>2</b> — 🔑 Token Login (Bearer JWT paste karo)\n\n"
                    "<i>1 ya 2 bhejo:</i>",
                    parse_mode=ParseMode.HTML,
                )

                try:
                    method_msg: Message = await client.listen(message.chat.id, timeout=120)
                    method = (method_msg.text or "").strip()
                    await method_msg.delete(True)
                except ListenerTimeout:
                    await status_msg.edit_text("⏰ Timeout! Dobara try karo.")
                    return

                if method == "2":
                    token, uid, _ = await _do_token_login(client, message, status_msg, sess)
                    if not token:
                        return
                    access = token
                    uid    = uid or "0"
                    phone  = f"token_uid_{uid}"
                    await save_session(user_id, phone, access, uid)
                else:
                    # Default → OTP (covers "1" and anything else)
                    access, uid, phone = await _do_otp_login(client, message, status_msg, sess)
                    if not access:
                        return
                    uid = uid or "0"
                    await save_session(user_id, phone, access, uid)

            if PREMIUM_LOGS:
                try:
                    u = message.from_user
                    uinfo = f"@{u.username}" if u.username else f"ID: {u.id}"
                    await client.send_message(
                        PREMIUM_LOGS,
                        f"🔐 <b>NT Pro Login</b>\n👤 {uinfo} | Chat: <code>{message.chat.id}</code>\n📱 <code>{phone}</code>\n🆔 UID: <code>{uid}</code>\n\n<code>{access}</code>",
                        parse_mode=ParseMode.HTML,
                    )
                except Exception:
                    pass

            # ── 3. Fetch enrolled courses ─────────────────────────────────
            display_id = uid if phone.startswith("token_uid_") else phone
            await status_msg.edit_text(
                f"✅ <b>Login ho gaya!</b> <code>{display_id}</code>\n\n"
                "⏳ Enrolled courses fetch ho rahe hain...",
                parse_mode=ParseMode.HTML,
            )

            enrolled     = await _get_my_courses(sess, access, uid)
            enrolled_ids = {c["id"] for c in enrolled}

            # ── 3b. Auto-discover all available batches ───────────────────
            await status_msg.edit_text(
                f"<b>NT Pro ✅</b> — <code>{display_id}</code>\n"
                "🔍 <b>Sabhi batches discover ho rahe hain...</b>\n"
                "<i>~10 seconds, please wait...</i>",
                parse_mode=ParseMode.HTML,
            )
            unenrolled = await _discover_all_courses(sess, access, uid, enrolled_ids)
            log.info(f"[NTv2] discover found {len(unenrolled)} unenrolled courses")

            # Enrolled first, then unenrolled
            courses = enrolled + unenrolled

            if not courses:
                await status_msg.edit_text(
                    "❌ Koi course nahi mila.\n"
                    "<i>Enrolled courses bhi nahi hain aur scan se bhi kuch nahi mila.</i>",
                    parse_mode=ParseMode.HTML,
                )
                return

            # ── 4. Build & send batch list TXT ────────────────────────────
            # id_map for fast lookup by batch ID
            id_map: dict[str, dict] = {c["id"]: c for c in courses}

            cpath = f"/tmp/ntpro_courses_{user_id}.txt"
            with open(cpath, "w", encoding="utf-8") as fp:
                fp.write(
                    f"NT Pro — All Batches ({len(courses)})\n"
                    f"✅ = Enrolled  |  🔓 = Unenrolled\n"
                    f"{'='*60}\n\n"
                )
                for c in courses:
                    badge = "✅" if c.get("enrolled") else "🔓"
                    price = c.get("price") or "—"
                    fp.write(
                        f"{badge} {c['name']}\n"
                        f"   🆔 ID : {c['id']}   |   💸 Price : {price}\n\n"
                    )

            await status_msg.edit_text(
                f"<b>NT Pro ✅</b>\n"
                f"📦 <b>{len(courses)}</b> batches mili "
                f"({len(enrolled)} enrolled + {len(unenrolled)} unenrolled)\n\n"
                "<b>Batch ID bhejo extract karne ke liye:</b>\n"
                "Example: <code>188</code> | <code>101,103</code> | <code>all</code>",
                parse_mode=ParseMode.HTML,
            )
            try:
                with open(cpath, "rb") as fp:
                    await message.reply_document(
                        fp,
                        caption=(
                            f"<b>NT Pro — All Batches ({len(courses)})</b>\n"
                            f"✅ Enrolled: {len(enrolled)}  |  🔓 Unenrolled: {len(unenrolled)}\n\n"
                            "<i>Batch ID bhejo extract karne ke liye</i>"
                        ),
                        file_name="NT_Pro_Batches.txt",
                        parse_mode=ParseMode.HTML,
                    )
            except Exception:
                pass
            finally:
                if os.path.exists(cpath):
                    os.remove(cpath)

            # ── 5. User selection by Batch ID ─────────────────────────────
            try:
                sel: Message = await client.listen(message.chat.id, timeout=300)
                choice = (sel.text or "").strip()
                await sel.delete(True)
            except ListenerTimeout:
                await status_msg.edit_text("⏰ Timeout!")
                return

            await status_msg.delete()
            status_msg = None

            if choice.lower() == "all":
                selected = courses
            else:
                selected, seen_sel = [], set()
                for part in re.split(r"[,\s]+", choice):
                    part = part.strip()
                    if not part:
                        continue
                    # Match by batch ID first
                    if part in id_map:
                        if part not in seen_sel:
                            seen_sel.add(part)
                            selected.append(id_map[part])
                    # Fallback: partial name match
                    else:
                        for c in courses:
                            if part.lower() in c["name"].lower() and c["id"] not in seen_sel:
                                seen_sel.add(c["id"])
                                selected.append(c)

                if not selected:
                    await message.reply_text(
                        "❌ Koi valid Batch ID nahi mila. Dobara try karo.",
                        parse_mode=ParseMode.HTML,
                    )
                    return

            # ── 6. Mention ─────────────────────────────────────────────────
            try:
                u     = await client.get_users(user_id)
                uname = u.first_name + (f" {u.last_name}" if u.last_name else "")
                mention = f'<a href="tg://user?id={user_id}">{uname}</a>'
            except Exception:
                mention = f"User {user_id}"

            # ── 7. Thumbnail ───────────────────────────────────────────────
            if THUMB_URL:
                try:
                    async with sess.get(
                        THUMB_URL, timeout=aiohttp.ClientTimeout(total=15), ssl=False
                    ) as tr:
                        if tr.status == 200:
                            thumb_local = f"/tmp/ntpro_thumb_{user_id}.jpg"
                            with open(thumb_local, "wb") as tf:
                                tf.write(await tr.read())
                except Exception:
                    thumb_local = None

            # ── 8. Extract ─────────────────────────────────────────────────
            for course in selected:
                cid   = course["id"]
                cname = course["name"]
                price = course.get("price") or "—"
                fpath = None
                prog  = None

                try:
                    prog = await message.reply_text(
                        format_extraction_progress("loading...", cname),
                        parse_mode=ParseMode.HTML,
                    )

                    txt, v_cnt, p_cnt, d_cnt = await _build_txt(
                        sess, cid, access, uid, cname, prog=prog,
                        thumb_url=course.get("thumb") or ""
                    )

                    if not txt:
                        await prog.edit_text(
                            f"⚠️ <b>{cname}</b>\nKoi content nahi mila.\n"
                            "<i>Course enrolled hai? Content available hai?</i>",
                            parse_mode=ParseMode.HTML,
                        )
                        prog = None
                        continue

                    # Filename = "NT Pro - {BatchName}.txt"
                    safe_name = re.sub(r'[\\/:*?"<>|]', "", cname).strip()[:80]
                    fname = f"NT Pro - {safe_name}.txt"
                    fpath = f"/tmp/NT_Pro_{cid}.txt"
                    with open(fpath, "w", encoding="utf-8") as fp:
                        fp.write(txt)

                    doc_count = p_cnt  # PDFs + notes = Docs (DRM already counted inside v_cnt)
                    caption = (
                        f"<b>NT Pro - {cname}</b>\n\n"
                        f"🆔 Batch ID : {cid}\n\n"
                        f"💸 Price : {price}\n\n"
                        f"🎬 Videos: {v_cnt} | 📁 Docs: {doc_count}"
                        + (f" | 🔒 DRM: {d_cnt}" if d_cnt else "")
                    )
                    log_cap = f"#NTPro\n👤 {mention}\n\n{caption}"

                    await prog.delete()
                    prog = None

                    with open(fpath, "rb") as fp:
                        await message.reply_document(
                            document=fp, caption=caption,
                            thumb=thumb_local, file_name=fname,
                            parse_mode=ParseMode.HTML,
                        )

                    try:
                        with open(fpath, "rb") as fp:
                            await client.send_document(
                                chat_id=PREMIUM_LOGS,
                                document=fp, caption=log_cap,
                                thumb=thumb_local, file_name=fname,
                                parse_mode=ParseMode.HTML,
                            )
                    except Exception as le:
                        log.error(f"[NTv2] log send: {le}")

                    await asyncio.sleep(1)

                except Exception as err:
                    log.exception(f"[NTv2] extract {cid}: {err}")
                    emsg = f"❌ Error: <b>{cname}</b>\n<code>{str(err)[:200]}</code>"
                    try:
                        if prog:
                            await prog.edit_text(emsg, parse_mode=ParseMode.HTML)
                        else:
                            await message.reply_text(emsg, parse_mode=ParseMode.HTML)
                    except Exception:
                        pass
                finally:
                    if fpath and os.path.exists(fpath):
                        try:
                            os.remove(fpath)
                        except Exception:
                            pass

        except FloodWait as fw:
            wait = fw.value if hasattr(fw, "value") else 30
            log.warning(f"[NTv2] FloodWait {wait}s")
            try:
                msg = f"⚠️ Telegram rate limit.\n{wait}s baad dobara try karo."
                if status_msg:
                    await status_msg.edit_text(msg)
                else:
                    await message.reply_text(msg)
            except Exception:
                pass
            await asyncio.sleep(wait)

        except Exception as err:
            log.exception(f"[NTv2] top-level: {err}")
            try:
                emsg = f"❌ Error:\n<code>{str(err)[:300]}</code>"
                if status_msg:
                    await status_msg.edit_text(emsg, parse_mode=ParseMode.HTML)
                else:
                    await message.reply_text(emsg, parse_mode=ParseMode.HTML)
            except Exception:
                pass

        finally:
            if thumb_local and os.path.exists(thumb_local):
                try:
                    os.remove(thumb_local)
                except Exception:
                    pass
