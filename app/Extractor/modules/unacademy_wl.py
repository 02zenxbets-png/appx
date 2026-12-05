"""
Unacademy Pro — Without Login Extractor  (v5 — CONFIRMED WORKING)
══════════════════════════════════════════════════════════════════
Discovery:
  Unacademy uses TWO different UIDs per lesson:
    • 8-char  class UID  (schedule API) — e.g. VQRLODO6
    • 20-char recording UID (CDN)       — e.g. WA1A1751T8ER81EOPYQU

  The 20-char UIDs + PDF filenames are embedded in the lesson page
  __NEXT_DATA__ JSON (one page scrape gives ALL lessons' recording UIDs).

Strategy:
  1. api-frontend.unacademy.com → get all 8-char class UIDs + metadata
  2. cloudscraper → fetch lesson page → extract
       class_uid  →  recording_uid  mapping   (from videoUrl params)
       recording_uid  →  PDF filenames         (from slides_pdf URLs)
  3. Build confirmed CDN URLs for each past class:
       Video : https://uamedia.uacdn.net/lesson-raw/{rec_uid}/output.webm
       PDF   : https://player.uacdn.net/slides_pdf/{rec_uid}/{filename}.pdf
  4. Send TXT file + log channel

No HEAD probing needed — URLs are confirmed directly from page data.
"""

import asyncio
import html
import json
import logging
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import aiohttp
import cloudscraper
from pyrogram import filters
from pyrogram.enums import ParseMode
from pyrogram.types import Message

from Extractor import app
from Extractor.modules.progress import ProgressReporter, format_extraction_progress
from Extractor.modules.next_topper_pro import _fetch_document_thumbnail
from config import PREMIUM_LOGS
import config

try:
    from pyromod.exceptions import ListenerTimeout
except ImportError:
    try:
        from pyromod.listen import ListenerTimeout
    except ImportError:
        class ListenerTimeout(Exception):
            pass

log = logging.getLogger(__name__)

CDN_VIDEO    = "https://uamedia.uacdn.net"
CDN_SLIDES   = "https://player.uacdn.net"
API_FRONTEND = "https://api-frontend.unacademy.com"

# 8-char class UID
_CLS_RE = re.compile(r'^[A-Z0-9]{6,12}$')
# 20-char recording UID
_REC_RE = re.compile(r'^[A-Z0-9]{20}$')

_JSON_HDR = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Origin": "https://unacademy.com",
    "Referer": "https://unacademy.com/",
}

_HTML_HDR = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Cache-Control": "max-age=0",
    "Upgrade-Insecure-Requests": "1",
}

_executor = ThreadPoolExecutor(max_workers=20)


# ─── Utilities ────────────────────────────────────────────────────────────────

def _now_ist() -> str:
    import pytz
    return datetime.now(pytz.timezone("Asia/Kolkata")).strftime("%d-%m-%Y %H:%M:%S IST")


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _parse_dt(s) -> datetime | None:
    if not s:
        return None
    try:
        return datetime.fromisoformat(str(s).rstrip("Z") + "+00:00")
    except Exception:
        return None


def _fmt_dt(dt: datetime | None) -> str:
    if dt is None:
        return "Unknown date"
    import pytz
    return dt.astimezone(pytz.timezone("Asia/Kolkata")).strftime("%d %b %Y, %I:%M %p IST")


def _clean(name: str, max_len: int = 55) -> str:
    return re.sub(r'[\\/:*?"<>|\t\n\r]+', "", name).strip()[:max_len]


def _count(urls: list) -> dict:
    text = "\n".join(urls)
    return {
        "total": len(urls),
        "video": len(re.findall(r'output\.webm', text, re.I)),
        "pdf":   len(re.findall(r'\.pdf', text, re.I)),
    }


def _parse_batch_url(raw: str):
    """Returns (full_url, batch_id, slug) or (None, raw_id, None)."""
    raw = raw.strip().rstrip("/")
    if "unacademy.com/batch/" in raw:
        parts    = raw.split("unacademy.com", 1)
        path     = parts[1]
        segs     = path.strip("/").split("/")
        batch_id = segs[-1]
        slug     = segs[-2] if len(segs) >= 3 else batch_id
        return f"https://unacademy.com{path}", batch_id, slug
    elif "/" in raw:
        segs     = raw.strip("/").split("/")
        batch_id = segs[-1]
        slug     = segs[-2] if len(segs) >= 2 else batch_id
        return f"https://unacademy.com/{raw.strip('/')}", batch_id, slug
    return None, raw.strip(), None


# ─── Step 1: API — get all class UIDs + metadata ──────────────────────────────

async def _api_json(session: aiohttp.ClientSession, url: str):
    try:
        async with session.get(
            url, headers=_JSON_HDR,
            timeout=aiohttp.ClientTimeout(total=20),
            allow_redirects=True, ssl=False,
        ) as r:
            if r.status == 200:
                return await r.json(content_type=None)
            log.warning(f"[UNA] API {r.status} → {url}")
    except Exception as e:
        log.error(f"[UNA] API error: {e}")
    return None


async def _fetch_schedule(session: aiohttp.ClientSession,
                           batch_id: str) -> list:
    """
    Paginate api-frontend schedule for past=False (full curriculum).
    Returns list of lesson dicts with 8-char class UIDs.
    """
    now     = _utcnow()
    lessons = {}   # class_uid → dict
    rank    = 1
    _sample_logged = False  # log first item's raw structure once

    for _ in range(300):
        url = (
            f"{API_FRONTEND}/api/v1/batch/{batch_id}/schedule/"
            f"?limit=50&offset=0&past=False&rank={rank}&timezone_difference=0"
        )
        data = await _api_json(session, url)
        if not isinstance(data, dict):
            break
        results = data.get("results") or []
        if not results:
            break

        for item in results:
            props    = item.get("properties") or {}
            uid      = str(props.get("uid") or "")
            if not _CLS_RE.match(uid) or uid in lessons:
                continue
            title    = props.get("name") or "Unknown"
            tg_list  = item.get("topicGroups") or item.get("topic_groups") or []
            tg       = tg_list[0] if tg_list else {}
            section  = (
                tg.get("name") or tg.get("groupName") or tg.get("title") or
                item.get("subject") or item.get("subjectName") or
                props.get("subject") or props.get("subjectName") or ""
            )
            # section_confirmed = True means API gave real topicGroups data
            # False means we fell back to title-split (unreliable)
            section_confirmed = bool(section)
            if not section:
                log.warning(f"[UNA-SEC] topicGroups empty for uid={uid} title={title!r}. "
                            f"item_keys={list(item.keys())} props_keys={list(props.keys())}")
                section = title.split(" : ")[0].strip() or "Lesson"
            if not _sample_logged:
                log.warning(f"[UNA-SAMPLE] uid={uid} title={title!r} "
                            f"raw_topicGroups={item.get('topicGroups')} "
                            f"raw_topic_groups={item.get('topic_groups')} "
                            f"week={item.get('week')} "
                            f"programme={props.get('programme')} "
                            f"section_resolved={section!r} "
                            f"section_confirmed={section_confirmed} "
                            f"item_keys={list(item.keys())}")
                _sample_logged = True
            live_at  = _parse_dt(props.get("live_at") or props.get("liveAt"))
            is_past  = bool(live_at and live_at < now)
            rel_link = props.get("relative_link") or props.get("relativeLink") or ""
            page_url = props.get("permalink") or ""
            if rel_link.startswith("/"):
                # Build lesson page URL (needed for cloudscraper scrape)
                # /class/slug/UID  →  https://unacademy.com/lesson/slug/UID
                lesson_url = "https://unacademy.com" + rel_link.replace(
                    "/class/", "/lesson/", 1
                )
            else:
                lesson_url = page_url

            lessons[uid] = {
                "class_uid":        uid,
                "title":            str(title),
                "section":          str(section),
                "section_confirmed": section_confirmed,  # True = API topicGroups gave real data
                "live_at":          live_at,
                "is_past":          is_past,
                "page_url":         page_url,
                "lesson_url":       lesson_url,
                "rec_uid":          None,   # filled later
                "pdf_entries":      [],     # filled later
            }

        last_rank = (
            results[-1].get("rank") or
            results[-1].get("contentTypeItemRank") or
            results[-1].get("content_type_item_rank")
        )
        if last_rank:
            rank = int(last_rank) + 1
        else:
            break
        if len(results) < 50:
            break

    # Also page backward through past=True to catch completed classes omitted
    # from the regular curriculum schedule.
    past_rank = 999999
    for _ in range(300):
        url = (
            f"{API_FRONTEND}/api/v1/batch/{batch_id}/schedule/"
            f"?limit=50&offset=0&past=True&rank={past_rank}"
            "&timezone_difference=0"
        )
        data = await _api_json(session, url)
        if not isinstance(data, dict):
            break
        results = data.get("results") or []
        if not results:
            break

        page_ranks = []
        for item in results:
            props = item.get("properties") or {}
            item_rank = (
                item.get("rank") or item.get("contentTypeItemRank")
                or item.get("content_type_item_rank")
                or props.get("rank") or props.get("content_type_item_rank")
            )
            if item_rank is not None:
                try:
                    page_ranks.append(int(item_rank))
                except (TypeError, ValueError):
                    pass
            uid   = str(props.get("uid") or "")
            if not _CLS_RE.match(uid) or uid in lessons:
                continue
            title    = props.get("name") or "Unknown"
            tg_list  = item.get("topicGroups") or item.get("topic_groups") or []
            tg       = tg_list[0] if tg_list else {}
            section  = (
                tg.get("name") or tg.get("groupName") or tg.get("title") or
                item.get("subject") or item.get("subjectName") or
                props.get("subject") or props.get("subjectName") or ""
            )
            section_confirmed = bool(section)
            if not section:
                log.warning(f"[UNA-SEC] topicGroups empty for uid={uid} title={title!r}. "
                            f"item_keys={list(item.keys())} props_keys={list(props.keys())}")
                section = title.split(" : ")[0].strip() or "Lesson"
            live_at  = _parse_dt(props.get("live_at") or props.get("liveAt"))
            rel_link = props.get("relative_link") or props.get("relativeLink") or ""
            lesson_url = (
                "https://unacademy.com" +
                rel_link.replace("/class/", "/lesson/", 1)
            ) if rel_link.startswith("/") else (props.get("permalink") or "")
            lessons[uid] = {
                "class_uid":         uid,
                "title":             str(title),
                "section":           str(section),
                "section_confirmed": section_confirmed,
                "live_at":           live_at,
                "is_past":           True,
                "page_url":          props.get("permalink") or "",
                "lesson_url":        lesson_url,
                "rec_uid":           None,
                "pdf_entries":       [],
            }

        if len(results) < 50 or not page_ranks:
            break
        next_rank = min(page_ranks) - 1
        if next_rank >= past_rank:
            break
        past_rank = next_rank

    return list(lessons.values())


async def _fetch_batch_info(session: aiohttp.ClientSession,
                            batch_id: str, slug: str) -> tuple:
    """Returns (title, price_str) e.g. ('Mrunal Economy', '₹2,999')."""
    title = ""
    price = ""
    for url in [
        f"https://unacademy.com/api/v2/batch/{batch_id}/",
        f"https://unacademy.com/api/v1/batch/{batch_id}/",
    ]:
        d = await _api_json(session, url)
        if not isinstance(d, dict):
            continue
        if not title:
            title = d.get("name") or d.get("title") or ""
        if not price:
            raw_price = (
                d.get("discount_price") or d.get("discountPrice") or
                d.get("price") or d.get("base_price") or
                d.get("basePrice") or ""
            )
            if raw_price:
                try:
                    amt = int(float(str(raw_price)))
                    price = f"₹{amt:,}"
                except Exception:
                    price = str(raw_price)
        if title:
            break
    if not title:
        batch_url = f"https://unacademy.com/batch/{slug}/{batch_id}"
        html = await _fetch_html(batch_url)
        if html:
            _, _, title, _ = _extract_recording_map(html)
    if not title:
        title = slug.replace("-", " ").title()
    return title, price


# ─── Step 2: cloudscraper — extract 20-char recording UIDs from lesson page ───

def _scrape_sync(url: str) -> str:
    try:
        s = cloudscraper.create_scraper(
            browser={"browser": "chrome", "platform": "windows", "mobile": False}
        )
        r = s.get(url, headers=_HTML_HDR, timeout=20, allow_redirects=True)
        return r.text if r.status_code == 200 else ""
    except Exception as e:
        log.error(f"[UNA-CS] {e}")
        return ""


async def _fetch_html(url: str) -> str:
    loop = asyncio.get_event_loop()
    return await loop.run_in_executor(_executor, _scrape_sync, url)


def _extract_section_map_from_data(data: dict) -> dict:
    """
    Extract {class_uid → section_name} from __NEXT_DATA__ structured JSON.
    ONLY uses topic_groups[0].name — never uses week.name (that is a period
    number like "Week 1", not a topic, and causes cross-section mismatches).
    Returns dict (may be empty if topic_groups not populated in HTML).
    """
    sec_map = {}
    try:
        results = data["props"]["pageProps"]["fallbackData"]["schedule"]["results"]
        for item in results:
            props = item.get("properties") or {}
            uid   = str(props.get("uid") or "")
            if not _CLS_RE.match(uid):
                continue
            # ONLY topic_groups — do NOT fall back to week.name
            # week.name = "Week 1" / "Week 2" (period number, not subject)
            tg_list = item.get("topicGroups") or item.get("topic_groups") or []
            section = ""
            if tg_list:
                tg = tg_list[0]
                section = (
                    tg.get("name") or tg.get("groupName") or tg.get("title") or ""
                )
            # week.subject / week.subjectName are real subject fields — safe to use
            if not section:
                week = item.get("week") or {}
                if isinstance(week, dict):
                    section = (
                        week.get("subject") or week.get("subjectName") or
                        week.get("topic") or ""
                        # NOTE: week.get("name") intentionally excluded — it gives
                        # "Week 3" style strings which are period numbers, not topics
                    )
            # Only add to map if we got a real topic name (not empty)
            if section:
                sec_map[uid] = section
    except Exception:
        pass
    # Log once so we know what HTML has
    if sec_map:
        sample = next(iter(sec_map.items()))
        log.warning(f"[UNA-HTML-SEC] Got {len(sec_map)} sections from HTML. "
                    f"Sample: uid={sample[0]} section={sample[1]!r}")
    else:
        log.warning("[UNA-HTML-SEC] topic_groups also empty in HTML __NEXT_DATA__")
    return sec_map


def _extract_recording_map(html: str) -> tuple:
    """
    Parse __NEXT_DATA__ from a lesson/batch page.
    Returns:
      class_to_rec     : { class_uid(8) → rec_uid(20) }
      rec_to_pdfs      : { rec_uid(20) → [(filename, full_url), ...] }
      batch_title      : str (may be empty)
      class_to_section : { class_uid(8) → section_name } from HTML topic_groups
    """
    class_to_rec     = {}
    rec_to_pdfs      = {}
    batch_title      = ""
    class_to_section = {}

    # Batch/page title
    t_m = re.search(r'<title[^>]*>(.*?)</title>', html, re.DOTALL | re.I)
    if t_m:
        raw_t = re.sub(r'\s*[|\-–]\s*Unacademy.*$', '',
                       t_m.group(1).strip(), flags=re.I)
        batch_title = raw_t.strip()

    nd = re.search(
        r'<script[^>]+id=["\']__NEXT_DATA__["\'][^>]*>(.*?)</script>',
        html, re.DOTALL,
    )
    if not nd:
        # Fallback: raw regex on full HTML
        _fill_from_raw(html, class_to_rec, rec_to_pdfs)
        return class_to_rec, rec_to_pdfs, batch_title, class_to_section

    try:
        data = json.loads(nd.group(1))
    except Exception as e:
        log.error(f"[UNA] NEXT_DATA parse error: {e}")
        _fill_from_raw(html, class_to_rec, rec_to_pdfs)
        return class_to_rec, rec_to_pdfs, batch_title, class_to_section

    full = json.dumps(data)

    # Get batch name from pageProps if possible
    try:
        bd = data["props"]["pageProps"]["fallbackData"]["batchDetails"]
        bt = bd.get("name") or bd.get("title") or ""
        if bt:
            batch_title = bt
    except Exception:
        pass

    # Extract section map from structured JSON (topic_groups)
    class_to_section = _extract_section_map_from_data(data)

    _fill_from_raw(full, class_to_rec, rec_to_pdfs)
    return class_to_rec, rec_to_pdfs, batch_title, class_to_section


def _fill_from_raw(text: str, class_to_rec: dict, rec_to_pdfs: dict):
    """
    Extract class→recording UID map and recording→PDFs map from raw text.

    In __NEXT_DATA__ JSON, '&' is encoded as '\\u0026', so the videoUrl looks like:
      ?replay=true\\u0026uid=REC20CHAR\\u0026is_replay=true\\u0026chat_id=CLS8CHAR
    The separator between uid= and chat_id= can exceed 20 chars when extra params
    exist — so we use [^"]{1,200}? (stays within the JSON string boundary).
    """
    # Primary: uid=REC20 ... chat_id=CLS8
    # [^"] keeps us inside the current JSON string (won't cross " boundary).
    # 200-char limit handles any extra URL params between the two fields.
    for rec_uid, class_uid in re.findall(
        r'uid=([A-Z0-9]{20})[^"]{1,200}?chat_id=([A-Z0-9]{6,12})',
        text,
    ):
        if _REC_RE.match(rec_uid) and _CLS_RE.match(class_uid):
            if class_uid not in class_to_rec:
                class_to_rec[class_uid] = rec_uid

    # Reversed order: chat_id=CLS8 ... uid=REC20
    # (some pages put chat_id before uid in the query string)
    for class_uid, rec_uid in re.findall(
        r'chat_id=([A-Z0-9]{6,12})[^"]{1,200}?uid=([A-Z0-9]{20})',
        text,
    ):
        if _CLS_RE.match(class_uid) and _REC_RE.match(rec_uid):
            if class_uid not in class_to_rec:
                class_to_rec[class_uid] = rec_uid

    # JSON object form "uid":"REC20" ... "chat_id":"CLS8"
    for rec_uid, class_uid in re.findall(
        r'"uid"\s*:\s*"([A-Z0-9]{20})"[^}]{0,300}?"chat_id"\s*:\s*"([A-Z0-9]{6,12})"',
        text,
    ):
        if _REC_RE.match(rec_uid) and _CLS_RE.match(class_uid):
            if class_uid not in class_to_rec:
                class_to_rec[class_uid] = rec_uid

    # JSON object reversed: "chat_id":"CLS8" ... "uid":"REC20"
    for class_uid, rec_uid in re.findall(
        r'"chat_id"\s*:\s*"([A-Z0-9]{6,12})"[^}]{0,300}?"uid"\s*:\s*"([A-Z0-9]{20})"',
        text,
    ):
        if _CLS_RE.match(class_uid) and _REC_RE.match(rec_uid):
            if class_uid not in class_to_rec:
                class_to_rec[class_uid] = rec_uid

    # CDN path form: /lesson-raw/REC20/ (direct URL in page data)
    # Maps via nearby chat_id or class UID — try both directions
    for rec_uid, class_uid in re.findall(
        r'lesson-raw/([A-Z0-9]{20})/[^"]{0,300}?chat_id=([A-Z0-9]{6,12})',
        text,
    ):
        if _REC_RE.match(rec_uid) and _CLS_RE.match(class_uid):
            if class_uid not in class_to_rec:
                class_to_rec[class_uid] = rec_uid

    # PDF URLs: slides_pdf/{REC20}/{filename}.pdf
    for rec_uid, fname in re.findall(
        r'slides_pdf/([A-Z0-9]{20})/([^"\'\\/ \n]+\.pdf)',
        text,
    ):
        if rec_uid not in rec_to_pdfs:
            rec_to_pdfs[rec_uid] = []
        full_url = f"{CDN_SLIDES}/slides_pdf/{rec_uid}/{fname}"
        entry    = (fname, full_url)
        if entry not in rec_to_pdfs[rec_uid]:
            rec_to_pdfs[rec_uid].append(entry)


# ─── Step 3: build output URLs ────────────────────────────────────────────────

def _date_str(dt) -> str:
    """Return YYYY-MM-DD string for a datetime (IST-aware)."""
    if dt is None:
        return "0000-00-00"
    try:
        import pytz
        return dt.astimezone(pytz.timezone("Asia/Kolkata")).strftime("%Y-%m-%d")
    except Exception:
        return dt.strftime("%Y-%m-%d")


def _format_unacademy_line(section: str, class_title: str,
                           date: str, url: str) -> str:
    return f"[ {section} ] ({class_title}) {class_title} {date} : {url}"


def _format_batch_caption(
    batch_title: str,
    batch_id: str,
    batch_price: str,
    video_count: int,
    document_count: int,
    has_thumbnail: bool,
) -> str:
    thumb_part = " 🖼️" if has_thumbnail else ""
    return (
        f"<code>Unacademy Pro - {html.escape(batch_title)}</code>\n\n"
        f"🆔 Batch ID : <code>{html.escape(batch_id)}</code>\n\n"
        f"💸 Price : <code>{html.escape(batch_price or 'N/A')}</code>\n\n"
        f"🎬 Videos: {video_count} | 📁 Docs: {document_count}{thumb_part}"
    )


def _chapter_order(title: str) -> tuple[str, int | None]:
    def part_number(value: str) -> int:
        if value.isdigit():
            return int(value)
        values = {"i": 1, "v": 5, "x": 10, "l": 50, "c": 100, "d": 500, "m": 1000}
        total = 0
        previous = 0
        for character in reversed(value.casefold()):
            current = values[character]
            total += -current if current < previous else current
            previous = max(previous, current)
        return total

    title = title.strip()
    match = re.match(r"^L\s*[-–]?\s*(\d+)\s*[|:.-]\s*(.+)$", title, re.I)
    if match:
        return " ".join(match.group(2).casefold().split()), int(match.group(1))

    match = re.match(
        r"^(.+?)\s*[-–—:]?\s*\(?\s*(?:part|lecture)\s*#?\s*[-–—]?\s*"
        r"(\d+|[ivxlcdm]+)\s*\)?$",
        title,
        re.I,
    )
    if match:
        return (
            " ".join(match.group(1).casefold().split()),
            part_number(match.group(2)),
        )

    match = re.match(
        r"^(?:part|lecture)\s*#?\s*[-–—]?\s*(\d+|[ivxlcdm]+)\s*"
        r"[-–—:|]\s*(.+)$",
        title,
        re.I,
    )
    if match:
        return (
            " ".join(match.group(2).casefold().split()),
            part_number(match.group(1)),
        )

    return " ".join(title.casefold().split()), None


def _extract_batch_thumbnail(html: str) -> str:
    """
    Extract batch thumbnail URL from batch/lesson page HTML.
    Pattern: https://edge.uacdn.net/static/thumbnail/batch/{UUID}.(jpg|file)
    Returns full CDN URL or empty string.
    """
    m = re.search(
        r'https://edge\.uacdn\.net/static/thumbnail/batch/([a-f0-9]{32})\.(jpg|file)',
        html,
    )
    if m:
        uuid, ext = m.group(1), m.group(2)
        return (
            f"https://edge.uacdn.net/static/thumbnail/batch/{uuid}.{ext}"
            f"?q=75&w=1080&auto=format%2Ccompress"
        )
    return ""


def _build_urls(lessons: list,
                class_to_rec: dict,
                rec_to_pdfs:  dict) -> tuple:
    """
    Combine API lesson list with recording UID map to produce final URL list.

        Output format: [ Section ] (Class title) Class title Date : URL.

    Returns (lines, video_count, pdf_count, no_rec_list).
    Each element in `lines` is a single complete line string.
    """
    lines  = []
    vc     = 0
    pc     = 0
    no_rec = []

    past = [x for x in lessons if x["is_past"]]

    # Group by section preserving the order sections first appear (API order)
    section_order = []
    section_map   = {}
    for l in past:
        sec = l["section"]
        if sec not in section_map:
            section_order.append(sec)
            section_map[sec] = []
        section_map[sec].append(l)

    # Keep chapters in the order they first appeared, but restore numbered
    # lessons within each chapter to their intended sequence.
    _min_dt = datetime.min.replace(tzinfo=timezone.utc)
    for sec in section_order:
        chapters = {}
        for lesson in sorted(
            section_map[sec], key=lambda x: x["live_at"] or _min_dt
        ):
            chapter, part_number = _chapter_order(lesson["title"])
            chapters.setdefault(chapter, []).append((lesson, part_number))

        for chapter_lessons in chapters.values():
            ordered_lessons = sorted(
                chapter_lessons,
                key=lambda item: (
                    item[1] is None,
                    item[1] if item[1] is not None else 0,
                    item[0]["live_at"] or _min_dt,
                ),
            )
            for l, _ in ordered_lessons:
                class_uid = l["class_uid"]
                rec_uid   = class_to_rec.get(class_uid) or l.get("rec_uid")
                title     = l["title"]
                date      = _date_str(l.get("live_at"))
                if not rec_uid:
                    no_rec.append(l)
                    continue

                # Video line
                lines.append(
                    _format_unacademy_line(
                        sec, title, date,
                        f"{CDN_VIDEO}/lesson-raw/{rec_uid}/output.webm",
                    )
                )
                vc += 1

                # PDF lines from page data
                pdfs = rec_to_pdfs.get(rec_uid, [])
                if pdfs:
                    seen = set()
                    for fname, pdf_url in pdfs:
                        if pdf_url not in seen:
                            lines.append(
                                _format_unacademy_line(sec, title, date, pdf_url)
                            )
                            seen.add(pdf_url)
                            pc += 1
                else:
                    for suffix in ("notes_with_anno.pdf", "notes_no_anno.pdf"):
                        lines.append(_format_unacademy_line(
                            sec, title, date,
                            f"{CDN_SLIDES}/slides_pdf/{rec_uid}/{suffix}",
                        ))
                        pc += 1

    return lines, vc, pc, no_rec


# ─── HTML fallback (batch page) for lesson list ───────────────────────────────

def _lessons_from_html_fallback(html: str) -> tuple:
    """
    Extract lessons from __NEXT_DATA__ schedule when API fails.
    Returns (batch_title, [lesson_dicts]).
    """
    now     = _utcnow()
    title   = ""
    lessons = {}

    t_m = re.search(r'<title[^>]*>(.*?)</title>', html, re.DOTALL | re.I)
    if t_m:
        title = re.sub(r'\s*[|\-–]\s*Unacademy.*$', '',
                       t_m.group(1).strip(), flags=re.I).strip()

    nd = re.search(
        r'<script[^>]+id=["\']__NEXT_DATA__["\'][^>]*>(.*?)</script>',
        html, re.DOTALL,
    )
    if not nd:
        return title, list(lessons.values())

    try:
        data = json.loads(nd.group(1))
    except Exception:
        return title, list(lessons.values())

    try:
        bd = data["props"]["pageProps"]["fallbackData"]["batchDetails"]
        bt = bd.get("name") or bd.get("title") or ""
        if bt:
            title = bt
    except Exception:
        pass

    try:
        sched   = data["props"]["pageProps"]["fallbackData"]["schedule"]
        results = sched.get("results") or []
        for item in results:
            props    = item.get("properties") or {}
            uid      = str(props.get("uid") or "")
            if not _CLS_RE.match(uid) or uid in lessons:
                continue
            t        = props.get("name") or "Unknown"
            tg_list  = item.get("topicGroups") or item.get("topic_groups") or []
            tg       = tg_list[0] if tg_list else {}
            section  = (
                tg.get("name") or tg.get("groupName") or tg.get("title") or
                item.get("subject") or item.get("subjectName") or
                props.get("subject") or props.get("subjectName") or ""
            )
            section_confirmed = bool(section)
            if not section:
                log.warning(f"[UNA-SEC] topicGroups empty for uid={uid} title={t!r}. "
                            f"item_keys={list(item.keys())} props_keys={list(props.keys())}")
                section = t.split(" : ")[0].strip() or "Lesson"
            live_at  = _parse_dt(props.get("live_at") or props.get("liveAt"))
            is_past  = bool(live_at and live_at < now)
            rel_link = props.get("relative_link") or props.get("relativeLink") or ""
            lesson_url = (
                "https://unacademy.com" +
                rel_link.replace("/class/", "/lesson/", 1)
            ) if rel_link.startswith("/") else (props.get("permalink") or "")
            lessons[uid] = {
                "class_uid":         uid,
                "title":             str(t),
                "section":           str(section),
                "section_confirmed": section_confirmed,
                "live_at":           live_at,
                "is_past":           is_past,
                "page_url":          props.get("permalink") or "",
                "lesson_url":        lesson_url,
                "rec_uid":           None,
                "pdf_entries":       [],
            }
    except Exception as e:
        log.warning(f"[UNA-HTML] {e}")

    return title, list(lessons.values())


# ─── Main handler ─────────────────────────────────────────────────────────────

async def process_unacademy_nologin(bot, m: Message, user_id: int):
    """Unacademy Pro — simplified flow, no login required."""
    CONN = aiohttp.TCPConnector(limit=60, ssl=False)
    async with aiohttp.ClientSession(connector=CONN) as session:

        editable   = None
        thumb_path = None

        try:
            # ── Prompt ───────────────────────────────────────────────────────
            editable = await m.reply_text(
                "<b>Send Batch URL For Extracting</b>\n\n"
                "<code>https://unacademy.com/batch/aarambh-armb-foundation-batch-"
                "comprehensive-batch-for-upsc-cse-2026-bilingual-909/GF5S3623</code>",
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
                await editable.edit("⏰ Timeout! Dobara try karo.",
                                    parse_mode=ParseMode.HTML)
                return

            if not raw:
                await editable.edit("❌ Koi input nahi mila.",
                                    parse_mode=ParseMode.HTML)
                return

            raw_lines = [l.strip() for l in raw.splitlines() if l.strip()]
            batches   = []
            for line in raw_lines:
                full_url, batch_id, slug = _parse_batch_url(line)
                if not full_url:
                    await m.reply_text(
                        f"⚠️ Invalid URL. Example:\n"
                        f"<code>https://unacademy.com/batch/name/{batch_id}</code>",
                        parse_mode=ParseMode.HTML,
                    )
                    continue
                batches.append((full_url, batch_id, slug))

            if not batches:
                await editable.edit("❌ Valid batch URL nahi mila.", parse_mode=ParseMode.HTML)
                return

            # Fetch bot thumbnail once
            if config.THUMB_URL:
                try:
                    async with session.get(
                        config.THUMB_URL,
                        timeout=aiohttp.ClientTimeout(total=15),
                    ) as r:
                        if r.status == 200:
                            thumb_path = f"una_thumb_{int(time.time())}.jpg"
                            with open(thumb_path, "wb") as tf:
                                tf.write(await r.read())
                except Exception:
                    thumb_path = None

            await editable.delete()

            for full_url, batch_id, slug in batches:

                status   = None
                progress_reporter = None
                filename = None

                try:
                    start_t     = time.time()
                    batch_title = slug.replace("-", " ").title()
                    batch_price = ""
                    batch_thumb = ""

                    # ── 1. Fetch lessons + batch info ─────────────────────────
                    (lessons, (title_result, price_result)) = await asyncio.gather(
                        _fetch_schedule(session, batch_id),
                        _fetch_batch_info(session, batch_id, slug),
                    )
                    if title_result:
                        batch_title = title_result
                    if price_result:
                        batch_price = price_result

                    status = await m.reply_text(
                        format_extraction_progress(batch_title),
                        parse_mode=ParseMode.HTML,
                    )
                    progress_reporter = ProgressReporter(
                        status, logger=log, parse_mode=ParseMode.HTML
                    )
                    progress_reporter.start()

                    # HTML fallback if API gave nothing
                    if not lessons:
                        html = await _fetch_html(full_url)
                        if html:
                            extracted_title, lessons = _lessons_from_html_fallback(html)
                            if extracted_title:
                                batch_title = extracted_title

                    if not lessons:
                        await status.edit(
                            f"❌ Koi lesson nahi mila.\n"
                            f"Batch ID: <code>{batch_id}</code>",
                            parse_mode=ParseMode.HTML,
                        )
                        continue

                    past_lessons = [l for l in lessons if l["is_past"]]
                    upcoming     = sorted(
                        [l for l in lessons if not l["is_past"]],
                        key=lambda l: l["live_at"] or datetime.max.replace(tzinfo=timezone.utc),
                    )

                    # ── 2. Extract recording UIDs ──────────────────────────────
                    class_to_rec     = {}
                    rec_to_pdfs      = {}
                    class_to_section = {}

                    if past_lessons:
                        # Step A: first past lesson page
                        scrape_url = (
                            past_lessons[0].get("lesson_url") or
                            past_lessons[0].get("page_url") or
                            full_url
                        )
                        html = await _fetch_html(scrape_url)
                        if html:
                            c2r, r2p, ext_title, c2s = _extract_recording_map(html)
                            class_to_rec.update(c2r)
                            rec_to_pdfs.update(r2p)
                            class_to_section.update(c2s)
                            if ext_title and not batch_title:
                                batch_title = ext_title
                            batch_thumb = _extract_batch_thumbnail(html)

                        # Step B: batch page
                        if scrape_url != full_url:
                            html2 = await _fetch_html(full_url)
                            if html2:
                                c2r2, r2p2, _, c2s2 = _extract_recording_map(html2)
                                class_to_rec.update(c2r2)
                                rec_to_pdfs.update(r2p2)
                                class_to_section.update(c2s2)
                                if not batch_thumb:
                                    batch_thumb = _extract_batch_thumbnail(html2)

                        # Step C: scrape each still-missing lesson page
                        missing = [
                            l for l in past_lessons
                            if l["class_uid"] not in class_to_rec
                        ]
                        if missing:
                            CHUNK = 15
                            missing_by_section = {}
                            for lesson in missing:
                                missing_by_section.setdefault(
                                    lesson["section"], []
                                ).append(lesson)

                            for subject_name, section_lessons in missing_by_section.items():
                                await progress_reporter.update(
                                    format_extraction_progress(
                                        batch_title, subject_name
                                    )
                                )
                                seen_urls = {scrape_url, full_url}
                                urls_to_fetch = []
                                for m_lesson in section_lessons:
                                    m_url = (
                                        m_lesson.get("lesson_url") or
                                        m_lesson.get("page_url")
                                    )
                                    if not m_url:
                                        try:
                                            parts  = full_url.rstrip("/").split("/")
                                            b_slug = parts[-2]
                                            m_url  = (
                                                f"https://unacademy.com/lesson/"
                                                f"{b_slug}/{m_lesson['class_uid']}"
                                            )
                                        except Exception:
                                            pass
                                    if m_url and m_url not in seen_urls:
                                        urls_to_fetch.append(m_url)
                                        seen_urls.add(m_url)

                                for i in range(0, len(urls_to_fetch), CHUNK):
                                    chunk        = urls_to_fetch[i:i + CHUNK]
                                    results_html = await asyncio.gather(
                                        *[_fetch_html(u) for u in chunk],
                                        return_exceptions=True,
                                    )
                                    for m_html in results_html:
                                        if not m_html or isinstance(m_html, Exception):
                                            continue
                                        c2r_m, r2p_m = {}, {}
                                        _fill_from_raw(m_html, c2r_m, r2p_m)
                                        class_to_rec.update(c2r_m)
                                        rec_to_pdfs.update(r2p_m)
                                        if not batch_thumb:
                                            batch_thumb = _extract_batch_thumbnail(m_html)

                    if not batch_thumb:
                        html_bp = await _fetch_html(full_url)
                        if html_bp:
                            _, _, _, c2s_bp = _extract_recording_map(html_bp)
                            class_to_section.update(c2s_bp)
                            batch_thumb = _extract_batch_thumbnail(html_bp)

                    document_thumb = await _fetch_document_thumbnail(
                        session,
                        asyncio.Semaphore(1),
                        batch_thumb if batch_thumb.startswith(("http://", "https://")) else "",
                    ) or thumb_path

                    # Override section only for lessons where API had no topicGroups
                    if class_to_section:
                        for lesson in lessons:
                            uid = lesson["class_uid"]
                            if uid in class_to_section and not lesson.get("section_confirmed"):
                                lesson["section"] = class_to_section[uid]
                                lesson["section_confirmed"] = True

                    # ── 3. Build CDN URLs ─────────────────────────────────────
                    lines, vc, pc, no_rec = _build_urls(
                        lessons, class_to_rec, rec_to_pdfs
                    )

                    # ── 4. Write TXT file ─────────────────────────────────────
                    clean_name = _clean(batch_title)
                    filename   = f"{clean_name}.txt"

                    with open(filename, "w", encoding="utf-8") as f:
                        if lines:
                            f.write("\n".join(lines))
                            f.write("\n")
                        if no_rec:
                            for l in no_rec:
                                date = _date_str(l["live_at"])
                                f.write(
                                    _format_unacademy_line(
                                        l["section"], l["title"], date,
                                        f"[Recording not available — Class UID: {l['class_uid']}]",
                                    ) + "\n"
                                )
                        if batch_thumb:
                            f.write(f"batch thumbnail: {batch_thumb}\n")

                    # ── 5. Send file ──────────────────────────────────────────
                    caption = _format_batch_caption(
                        batch_title,
                        batch_id,
                        batch_price,
                        vc,
                        pc,
                        bool(batch_thumb),
                    )

                    user_obj = await bot.get_users(user_id)
                    uname    = user_obj.first_name + (
                        f" {user_obj.last_name}" if user_obj.last_name else "")
                    mention  = f'<a href="tg://user?id={user_id}">{uname}</a>'
                    log_cap  = f"👤 {mention}\n\n" + caption

                    await progress_reporter.close()
                    await status.delete()
                    with open(filename, "rb") as f:
                        await m.reply_document(
                            document=f, caption=caption,
                            thumb=document_thumb, file_name=filename,
                            parse_mode=ParseMode.HTML,
                        )
                    try:
                        with open(filename, "rb") as f:
                            if hasattr(document_thumb, "seek"):
                                document_thumb.seek(0)
                            await bot.send_document(
                                chat_id=PREMIUM_LOGS, document=f,
                                caption=log_cap, thumb=document_thumb,
                                file_name=filename, parse_mode=ParseMode.HTML,
                            )
                    except Exception as le:
                        log.error(f"[UNA] Log channel: {le}")

                except Exception as e:
                    log.exception(f"[UNA] Batch {batch_id}: {e}")
                    try:
                        msg = f"❌ <b>Error</b>\n<code>{str(e)[:200]}</code>"
                        if progress_reporter:
                            await progress_reporter.close()
                        if status:
                            await status.edit(msg, parse_mode=ParseMode.HTML)
                        else:
                            await m.reply_text(msg, parse_mode=ParseMode.HTML)
                    except Exception:
                        pass

                finally:
                    if progress_reporter:
                        await progress_reporter.close()
                    if filename and os.path.exists(filename):
                        try:
                            os.remove(filename)
                        except Exception:
                            pass

        except Exception as outer:
            log.exception(f"[UNA] Outer: {outer}")
            try:
                msg = f"❌ <b>Error:</b>\n<code>{str(outer)[:300]}</code>"
                if editable:
                    await editable.edit(msg, parse_mode=ParseMode.HTML)
            except Exception:
                pass

        finally:
            if thumb_path and os.path.exists(thumb_path):
                try:
                    os.remove(thumb_path)
                except Exception:
                    pass
