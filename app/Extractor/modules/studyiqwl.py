"""
StudyIQ — Login-Based Full Extractor (Premium/Without-Login Section)
Flow:
  1. Phone number → OTP  OR  direct Token
  2. Fetch ALL courses (free + paid)
  3. User picks IDs (or sends ALL)
  4. Extract every m3u8 / mpd / pdf / doc link
"""

import asyncio
import logging
import os
import re
import time

import aiohttp
from pyrogram import filters
from pyrogram.enums import ParseMode
from pyrogram.types import Message

from Extractor import app
from config import PREMIUM_LOGS, join, OWNER_ID, BOT_TEXT
import config
from Extractor.core.mongo import plans_db
from Extractor.core.mongo.studyiq_db import get_studyiq_token, save_studyiq_token

try:
    from pyromod.exceptions import ListenerTimeout
except ImportError:
    try:
        from pyromod.listen import ListenerTimeout
    except ImportError:
        class ListenerTimeout(Exception):
            pass

# ─── API base URLs ────────────────────────────────────────────────────────────
API_WEB   = "https://www.studyiq.net/api/web"
API_BACK  = "https://backend.studyiq.net/app-content-ws"
API_BACK2 = "https://backend.studyiq.net"
API_WEB2  = "https://www.studyiq.com"
API_STORE = "https://backend.studyiq.net/store-ws/api/v3/store/search"
STORE_TOKEN = "9A3BDDEEBD4DFB213D3C15D29126151206E47E4F"


WEB_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Linux; Android 12; SM-G991B) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/112.0.0.0 Mobile Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Content-Type": "application/json",
    "Origin": "https://www.studyiq.com",
    "Referer": "https://www.studyiq.com/",
    "Platform": "WEB",
}


# ─── Utilities ────────────────────────────────────────────────────────────────

def _now():
    from datetime import datetime
    import pytz
    return datetime.now(pytz.timezone("Asia/Kolkata")).strftime("%d-%m-%Y %H:%M:%S IST")


def _clean(name: str, max_len: int = 55) -> str:
    name = re.sub(r'[\\/:*?"<>|\t\n\r]+', "", name).strip()
    return name[:max_len] if len(name) > max_len else name

def _count(urls: list[str]) -> dict:
    text = "\n".join(urls)
    return {
        "total"  : len(urls),
        "video"  : len(re.findall(r'\.(m3u8|mpd|mp4)', text, re.I)),
        "mpd"    : len(re.findall(r'\.mpd', text, re.I)),
        "pdf"    : len(re.findall(r'\.pdf', text, re.I)),
        "doc"    : len(re.findall(r'\.(doc|docx|ppt|pptx)', text, re.I)),
    }

async def _post(session: aiohttp.ClientSession, url: str,
                payload: dict, hdrs: dict = None) -> dict:
    h = {**WEB_HEADERS, **(hdrs or {})}
    try:
        async with session.post(url, json=payload, headers=h,
                                timeout=aiohttp.ClientTimeout(total=30)) as r:
            return await r.json(content_type=None)
    except Exception as e:
        logging.error(f"[SIQ] POST {url}: {e}")
        return {}


async def _get(session: aiohttp.ClientSession, url: str,
               hdrs: dict = None) -> dict:
    h = {**WEB_HEADERS, **(hdrs or {})}
    try:
        async with session.get(url, headers=h,
                               timeout=aiohttp.ClientTimeout(total=30)) as r:
            if r.status in (200, 201):
                return await r.json(content_type=None)
            # 403 = authenticated but not purchased — server MAY still include
            # course structure / URLs in the body (isPurchased: false).
            # Parse and return the body so blind-scanner can catch any URLs.
            if r.status == 403:
                try:
                    body = await r.json(content_type=None)
                    if body:
                        logging.info(f"[SIQ] 403 body keys: {list(body.keys())[:8]}")
                        return body
                except Exception:
                    pass
            if r.status in (400, 401):
                try:
                    body = await r.json(content_type=None)
                    logging.error(
                        f"[SIQ] {r.status} → {body.get('message') or body.get('error') or body}"
                    )
                except Exception:
                    pass
            logging.warning(f"[SIQ] {r.status} → {url}")
            return {}
    except Exception as e:
        logging.error(f"[SIQ] GET {url}: {e}")
        return {}


# ─── Login helpers ────────────────────────────────────────────────────────────

async def _send_otp(session, phone: str) -> dict:
    """Step-1: send OTP to phone."""
    return await _post(session, f"{API_WEB}/userlogin", {"mobile": phone})


async def _verify_otp(session, user_id: str, otp: str) -> dict:
    """Step-2: verify OTP and get api_token."""
    return await _post(session, f"{API_WEB}/web_user_login",
                       {"user_id": user_id, "otp": otp})


async def _login_password(session, phone: str, password: str) -> dict:
    """Alternative: phone + password login."""
    for endpoint in [
        f"{API_WEB}/userlogin_pwd",
        f"{API_WEB}/login_with_password",
    ]:
        data = await _post(session, endpoint,
                           {"mobile": phone, "password": password,
                            "login_type": "password"})
        if data.get("data"):
            return data
    return {}


# ─── Course + Content fetchers ────────────────────────────────────────────────

async def _fetch_all_courses(session, auth: dict) -> list:
    """Fetch purchased + free courses."""
    courses = []
    for url in [
        f"{API_BACK}/api/v1/getAllPurchasedCourses?source=WEB",
        f"{API_BACK}/api/v1/getCourses?source=WEB",
        f"{API_BACK}/api/v1/getAllCourses?source=WEB",
    ]:
        data = await _get(session, url, auth)
        found = data.get("data") or []
        if found and isinstance(found, list):
            # merge without duplicates
            existing_ids = {str(c.get("courseId") or c.get("id")) for c in courses}
            for c in found:
                cid = str(c.get("courseId") or c.get("id") or "")
                if cid and cid not in existing_ids:
                    courses.append(c)
                    existing_ids.add(cid)
    return courses


def _course_id(course: dict) -> str:
    return str(
        course.get("courseId") or course.get("batchId")
        or course.get("productId") or course.get("course_id")
        or course.get("batch_id") or course.get("product_id")
        or course.get("id") or ""
    ).strip()


def _course_title(course: dict) -> str:
    return str(
        course.get("courseTitle") or course.get("batchName")
        or course.get("productName") or course.get("title")
        or course.get("course_name") or course.get("batch_name")
        or course.get("name") or "Unknown"
    ).strip()


def _search_items(body: dict) -> list:
    """Collect course-like records from the store search response."""
    found = []
    seen = set()

    def visit(value):
        if isinstance(value, dict):
            if _course_id(value) and any(
                    key in value for key in
                    ("courseId", "batchId", "productId", "course_id",
                     "batch_id", "product_id", "courseTitle", "batchName",
                     "productName", "title", "name")
            ):
                cid = _course_id(value)
                if cid not in seen:
                    found.append(value)
                    seen.add(cid)
            for child in value.values():
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)

    visit(body)
    return found


async def _search_store(session: aiohttp.ClientSession,
                        search_string: str, auth: dict,
                        page: int = 1, page_size: int = 100) -> list:
    results = []
    seen = set()
    current_page = page

    # The store API returns pagination metadata alongside courseList.
    total_pages = None
    while total_pages is None or current_page <= total_pages:
        body = await _post(
            session, API_STORE,
            {"page": current_page, "pageSize": page_size,
             "searchString": search_string.strip()},
            {"Platform": "WEB", "token": STORE_TOKEN, **(auth or {})}
        )
        data = body.get("data") if isinstance(body, dict) else {}
        data = data if isinstance(data, dict) else {}
        page_items = _search_items(data.get("courseList") or data)
        try:
            total_pages = int(data.get("totalPages"))
        except (TypeError, ValueError):
            total_pages = current_page if len(page_items) < page_size else None
        for item in page_items:
            cid = _course_id(item)
            if cid and cid not in seen:
                results.append(item)
                seen.add(cid)
        if not page_items or len(page_items) < page_size:
            break
        current_page += 1

    return results


def _sequence_search_results(results: list[dict], query: str) -> list[dict]:
    """Keep results whose titles contain every query word in the same order."""
    query_words = re.findall(r"\w+", query.casefold())
    if not query_words:
        return []

    ranked = []
    for position, course in enumerate(results):
        title_words = re.findall(r"\w+", _course_title(course).casefold())
        matched_positions = []
        next_index = 0
        for word in query_words:
            try:
                match_index = title_words.index(word, next_index)
            except ValueError:
                break
            matched_positions.append(match_index)
            next_index = match_index + 1
        else:
            gaps = matched_positions[-1] - matched_positions[0] + 1 - len(query_words)
            ranked.append(((gaps, position), course))

    ranked.sort(key=lambda item: item[0])
    return [course for _, course in ranked]


def _extract_pdfs_from_dict(ld: dict, topic: str, name: str, all_urls: list, pc: list) -> bool:
    """Try every known structure pattern to pull PDF/doc URLs from a dict. Returns True if found."""
    found = False

    # ── options → urls ────────────────────────────────────────────────────────
    for opt in (ld.get("options") or []):
        for ud in (opt.get("urls") or []):
            pu = (ud.get("url") or ud.get("link") or "").strip()
            pn = ud.get("name") or ud.get("title") or name
            if pu and (pu.lower().endswith(".pdf") or
                       re.search(r'\.(doc|docx|ppt|pptx)', pu, re.I)):
                entry = f"[{topic}] {pn}: {pu}"
                if entry not in all_urls:
                    all_urls.append(entry)
                    pc[0] += 1
                    found = True

    # ── direct urls list ──────────────────────────────────────────────────────
    for ud in (ld.get("urls") or []):
        pu = (ud.get("url") or ud.get("link") or "").strip()
        pn = ud.get("name") or ud.get("title") or name
        if pu and (pu.lower().endswith(".pdf") or
                   re.search(r'\.(doc|docx|ppt|pptx)', pu, re.I)):
            entry = f"[{topic}] {pn}: {pu}"
            if entry not in all_urls:
                all_urls.append(entry)
                pc[0] += 1
                found = True

    # ── named lists: pdfs / pdf_list / attachments / documents / files ────────
    for list_key in ("pdfs", "pdf_list", "attachments", "documents", "files", "resources"):
        for pf in (ld.get(list_key) or []):
            if isinstance(pf, str):
                pu, pn = pf, name
            else:
                pu = (pf.get("url") or pf.get("link") or pf.get("file") or "").strip()
                pn = pf.get("name") or pf.get("title") or name
            if pu and (pu.lower().endswith(".pdf") or
                       re.search(r'\.(doc|docx|ppt|pptx)', pu, re.I)):
                entry = f"[{topic}] {pn}: {pu}"
                if entry not in all_urls:
                    all_urls.append(entry)
                    pc[0] += 1
                    found = True

    # ── direct string PDF fields ──────────────────────────────────────────────
    for pk in ("pdfUrl", "pdf_url", "pdfLink", "documentUrl", "docUrl",
               "fileUrl", "attachmentUrl", "resourceUrl"):
        pu = (ld.get(pk) or "").strip()
        if pu and (pu.lower().endswith(".pdf") or
                   re.search(r'\.(doc|docx|ppt|pptx)', pu, re.I)):
            entry = f"[{topic}] {name}: {pu}"
            if entry not in all_urls:
                all_urls.append(entry)
                pc[0] += 1
                found = True

    return found


_VIDEO_EXTS = re.compile(r'\.(m3u8|mpd|mp4|mkv|webm|ts)($|\?)', re.I)
_PDF_EXTS   = re.compile(r'\.(pdf|doc|docx|ppt|pptx)($|\?)', re.I)
_URL_RE     = re.compile(r'https?://', re.I)

# Fields that are IDs/numbers/flags — skip these during blind URL scan
_SKIP_FIELDS = {
    "contentId", "courseId", "id", "lessonId", "parentId",
    "subFolderOrderId", "order", "duration", "isLocked", "isPurchased",
    "isFree", "status", "type", "contentType", "language", "languageId",
    "createdAt", "updatedAt", "thumbnail", "thumbUrl", "image",
}


def _scan_all_urls(obj, topic: str, name: str,
                   all_urls: list, vc: list, pc: list,
                   _depth: int = 0):
    """
    Recursively scan every string value in obj (dict or list).
    Picks up video/PDF URLs regardless of what field name they're stored under.
    """
    if _depth > 6:
        return
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in _SKIP_FIELDS:
                continue
            if isinstance(v, str):
                v = v.strip()
                if not v or not _URL_RE.search(v):
                    continue
                if _VIDEO_EXTS.search(v):
                    entry = f"[{topic}] {name}: {v}"
                    if entry not in all_urls:
                        all_urls.append(entry)
                        vc[0] += 1
                elif _PDF_EXTS.search(v):
                    entry = f"[{topic}] {name}: {v}"
                    if entry not in all_urls:
                        all_urls.append(entry)
                        pc[0] += 1
            elif isinstance(v, (dict, list)):
                _scan_all_urls(v, topic, name, all_urls, vc, pc, _depth + 1)
    elif isinstance(obj, list):
        for item in obj:
            _scan_all_urls(item, topic, name, all_urls, vc, pc, _depth + 1)


def _is_course_id_label(value: str, batch_id: str) -> bool:
    label = str(value or "").strip().casefold()
    return label in {
        "",
        "unknown",
        "course_id",
        "course id",
        batch_id.casefold(),
        f"course_{batch_id}".casefold(),
        f"course {batch_id}".casefold(),
    }


async def _process_item(session, item: dict, topic: str,
                         batch_id: str, auth: dict,
                         all_urls: list, vc: list, pc: list,
                         course_title: str = ""):
    """Extract video + PDF from one content leaf (locked or unlocked)."""
    fallback = course_title.strip()
    if _is_course_id_label(fallback, batch_id):
        fallback = "Content"
    if _is_course_id_label(topic, batch_id):
        topic = fallback

    name = (
        item.get("name") or item.get("contentTitle")
        or item.get("title") or item.get("fileName") or "Unknown"
    )
    if _is_course_id_label(name, batch_id):
        name = topic if not _is_course_id_label(topic, batch_id) else fallback
    c_id = item.get("contentId")

    # ── PASS 1: Blind-scan the item itself ───────────────────────────────────
    # Catches ANY URL (video or PDF) in any field, including locked content
    # whose URL sits in an unexpected field like `lockedUrl`, `drmUrl`, etc.
    _scan_all_urls(item, topic, name, all_urls, vc, pc)

    # ── PASS 2: Lesson data API — multiple endpoints + shapes ─────────────────
    if c_id:
        LESSON_ENDPOINTS = [
            # Correct params from DevTools: languageId=2, isOfflineCourse=false
            f"{API_BACK}/v1/content/detail?contentId={c_id}&courseId={batch_id}&languageId=2&isOfflineCourse=false&offlineCentreId=",
            f"{API_BACK}/api/lesson/data?lesson_id={c_id}&courseId={batch_id}&languageId=2",
            f"{API_BACK}/api/lesson/data?lessonId={c_id}&courseId={batch_id}&languageId=2",
            f"{API_BACK}/api/v1/lesson/data?lesson_id={c_id}&courseId={batch_id}&languageId=2",
            f"{API_BACK}/v1/lesson/getData?lessonId={c_id}&courseId={batch_id}&languageId=2",
        ]
        before = len(all_urls)
        for endpoint in LESSON_ENDPOINTS:
            if "/api/lesson/data?" in endpoint:
                lesson = await _post(session, endpoint, {}, auth)
            else:
                lesson = await _get(session, endpoint, auth)
            if not lesson:
                continue
            # Blind-scan the entire lesson response — catches all structures
            _scan_all_urls(lesson, topic, name, all_urls, vc, pc)
            # Also run structured PDF extractor for named fields
            _extract_pdfs_from_dict(lesson, topic, name, all_urls, pc)
            nested = lesson.get("data")
            if isinstance(nested, dict):
                _extract_pdfs_from_dict(nested, topic, name, all_urls, pc)
            elif isinstance(nested, list):
                for it in nested:
                    if isinstance(it, dict):
                        _extract_pdfs_from_dict(it, topic, name, all_urls, pc)
            if len(all_urls) > before:
                break  # Got something — stop trying endpoints

    await asyncio.sleep(0.04)


def _siq_url(batch_id: str, parent_id: str = None) -> str:
    """
    Build the exact URL format captured from browser DevTools:
      courseId=X  &languageId=2  &isOfflineCourse=false  &offlineCentreId=
    parentId appended when given.
    """
    url = (f"{API_BACK}/v1/course/getDetails"
           f"?courseId={batch_id}&languageId=2"
           f"&isOfflineCourse=false&offlineCentreId=")
    if parent_id:
        url += f"&parentId={parent_id}"
    return url


async def _get_data(session, batch_id: str, auth: dict,
                    parent_id: str = None) -> dict:
    """Fetch getDetails with correct params; returns {} on failure."""
    return await _get(session, _siq_url(batch_id, parent_id), auth)


async def _extract_course(session, batch_id: str, auth: dict,
                            progress_cb=None) -> tuple:
    """Full extraction for purchased courses (with Bearer token)."""
    all_urls = []
    vc = [0]
    pc = [0]

    master = await _get_data(session, batch_id, auth)
    title  = master.get("courseTitle") or master.get("title") or f"Course_{batch_id}"
    topics = master.get("data") or []

    if not topics:
        return title, all_urls, 0, 0

    for idx, topic in enumerate(topics, 1):
        t_id   = topic.get("contentId")
        t_name = topic.get("name") or f"Section_{idx}"
        if not t_id:
            continue

        if progress_cb:
            try:
                await progress_cb(idx, len(topics), t_name, len(all_urls))
            except Exception:
                pass

        parent = await _get_data(session, batch_id, auth, parent_id=str(t_id))
        items  = parent.get("data") or []
        if not items:
            continue

        has_sub = any(x.get("subFolderOrderId") is not None for x in items)

        if not has_sub:
            tasks = [_process_item(session, item, t_name, batch_id,
                                   auth, all_urls, vc, pc, title)
                     for item in items]
            await asyncio.gather(*tasks, return_exceptions=True)
        else:
            for sub in items:
                s_id   = sub.get("contentId")
                s_name = sub.get("name") or t_name
                if not s_id:
                    continue
                leaf_resp = await _get_data(session, batch_id, auth,
                                            parent_id=f"{t_id}/{s_id}")
                leaves = leaf_resp.get("data") or []
                if leaves:
                    tasks = [_process_item(session, lf, s_name, batch_id,
                                           auth, all_urls, vc, pc, title)
                             for lf in leaves]
                    await asyncio.gather(*tasks, return_exceptions=True)

    return title, all_urls, vc[0], pc[0]



async def process_studyiq_wl(bot, m: Message, user_id: int):
    CONNECTOR = aiohttp.TCPConnector(limit=200, ssl=False)
    async with aiohttp.ClientSession(connector=CONNECTOR) as session:

        editable   = None
        thumb_path = None
        token      = None
        auth       = {}

        try:
            saved_token = await get_studyiq_token(user_id)
            if not saved_token:
                saved_token = await get_studyiq_token(OWNER_ID)

            # ── Step 1: Ask for credentials ─────────────────────────────────
            editable = await m.reply_text(
                "🧠 <b>Study IQ — Full Extractor</b>\n\n"
                "Login karke <b>free + paid</b> sab courses extract kar sakte ho!\n\n"
                "━━━━━━━━━━━━━━━━━━━━━━\n"
                "📲 <b>Option 1 — Phone se login:</b>\n"
                "   Apna 10 digit number bhejo\n"
                "   Example: <code>9876543210</code>\n\n"
                "🔑 <b>Option 2 — Saved Token se:</b>\n"
                "   Pehle ka token bhejo\n"
                "   Example: <code>eyJhbGciOiJ...</code>\n\n"
                "━━━━━━━━━━━━━━━━━━━━━━\n"
                "👇 <b>Phone number ya Token bhejo:</b>",
                parse_mode=ParseMode.HTML
            )

            if saved_token:
                raw = saved_token
                await editable.edit(
                    "🔐 <b>Saved StudyIQ token use ho raha hai...</b>",
                    parse_mode=ParseMode.HTML
                )
            else:
                try:
                    inp = await bot.listen(
                        chat_id=m.chat.id,
                        filters=filters.user(user_id),
                        timeout=300
                    )
                    raw = inp.text.strip() if inp.text else ""
                    await inp.delete(True)
                except ListenerTimeout:
                    await editable.edit("⏰ <b>Timeout!</b> Dobara try karo.", parse_mode=ParseMode.HTML)
                    return

            if not raw:
                await editable.edit("❌ <b>Koi input nahi mila.</b>", parse_mode=ParseMode.HTML)
                return

            # ── Step 2: Phone → OTP flow ─────────────────────────────────────
            if raw.isdigit() and len(raw) <= 12:
                phone = raw
                await editable.edit(
                    f"📲 <b>OTP bheja ja raha hai...</b>\n"
                    f"Phone: <code>{phone}</code>",
                    parse_mode=ParseMode.HTML
                )

                otp_resp = await _send_otp(session, phone)

                if not otp_resp.get("data"):
                    msg = otp_resp.get("msg") or otp_resp.get("message") or "OTP send failed"
                    await editable.edit(
                        f"❌ <b>OTP Send Failed</b>\n\n"
                        f"<code>{msg}</code>\n\n"
                        "Phone number check karo aur dobara try karo.",
                        parse_mode=ParseMode.HTML
                    )
                    return

                siq_user_id = otp_resp["data"].get("user_id") or \
                              otp_resp["data"].get("userId") or ""

                await editable.edit(
                    f"✅ <b>OTP Sent!</b>\n\n"
                    f"📱 Phone: <code>{phone}</code>\n\n"
                    "📬 <b>StudyIQ app / SMS se OTP bhejo:</b>",
                    parse_mode=ParseMode.HTML
                )

                try:
                    otp_msg = await bot.listen(
                        chat_id=m.chat.id,
                        filters=filters.user(user_id),
                        timeout=180
                    )
                    otp = otp_msg.text.strip()
                    await otp_msg.delete(True)
                except ListenerTimeout:
                    await editable.edit("⏰ <b>OTP Timeout!</b> Dobara /iq ya button try karo.",
                                        parse_mode=ParseMode.HTML)
                    return

                await editable.edit("🔐 <b>OTP verify ho raha hai...</b>", parse_mode=ParseMode.HTML)

                verify_resp = await _verify_otp(session, str(siq_user_id), otp)

                if not verify_resp.get("data"):
                    msg = verify_resp.get("msg") or verify_resp.get("message") or "OTP wrong hai"
                    await editable.edit(
                        f"❌ <b>OTP Verify Failed</b>\n\n"
                        f"<code>{msg}</code>\n\n"
                        "Sahi OTP bhejo aur dobara try karo.",
                        parse_mode=ParseMode.HTML
                    )
                    return

                token = verify_resp["data"].get("api_token") or \
                        verify_resp["data"].get("token") or ""

                if not token:
                    await editable.edit(
                        "❌ <b>Token nahi mila login ke baad.</b>\n\n"
                        "StudyIQ server issue — thodi der baad try karo.",
                        parse_mode=ParseMode.HTML
                    )
                    return

                auth = {"Authorization": f"Bearer {token}"}

                await editable.edit(
                    f"✅ <b>Login Successful!</b>\n\n"
                    f"🔑 <b>Aapka Token (save kar lo):</b>\n"
                    f"<code>{token}</code>\n\n"
                    "⏳ Courses fetch ho rahe hain...",
                    parse_mode=ParseMode.HTML
                )

            else:
                # Direct token
                token = raw
                auth  = {"Authorization": f"Bearer {token}"}
                await editable.edit(
                    "🔑 <b>Token accepted!</b>\n\n"
                    "⏳ Courses fetch ho rahe hain...",
                    parse_mode=ParseMode.HTML
                )

            # ── Step 3: Fetch all courses ─────────────────────────────────────
            courses = await _fetch_all_courses(session, auth)

            if not courses:
                await editable.edit(
                    "⚠️ <b>Koi courses nahi mile.</b>\n\n"
                    "Reasons:\n"
                    "• Token expire ho gaya — dobara login karo\n"
                    "• Account mein koi course enrolled nahi\n"
                    "• StudyIQ server issue",
                    parse_mode=ParseMode.HTML
                )
                return

            await save_studyiq_token(user_id, token)

            # ── Step 4: Show course list ─────────────────────────────────────
            all_ids  = []
            chunks   = [courses[i:i+25] for i in range(0, len(courses), 25)]

            for part_idx, chunk in enumerate(chunks, 1):
                txt = f"📚 <b>Study IQ — Courses (Part {part_idx}/{len(chunks)})</b>\n\n"
                for c in chunk:
                    cid   = c.get("courseId") or c.get("id") or "?"
                    ctitle= c.get("courseTitle") or c.get("title") or "Unknown"
                    txt  += f"🆔 <code>{cid}</code> — {ctitle}\n"
                    all_ids.append(str(cid))

                if part_idx == 1:
                    all_ids_str = "&".join(all_ids[:len(all_ids)])
                    txt += (
                        f"\n━━━━━━━━━━━━━━━━━━━━━━\n"
                        f"📥 <b>Kaunse courses extract karne hain?</b>\n\n"
                        f"Single: <code>1234</code>\n"
                        f"Multiple: <code>1234&5678</code>\n"
                        f"<b>Sab ek saath:</b>\n"
                        f"<code>{'&'.join(all_ids)}</code>"
                    )
                    await editable.edit(txt, parse_mode=ParseMode.HTML)
                else:
                    await m.reply_text(txt, parse_mode=ParseMode.HTML)

            # ── Step 5: Listen for batch selection ───────────────────────────
            try:
                sel_msg = await bot.listen(
                    chat_id=m.chat.id,
                    filters=filters.user(user_id),
                    timeout=300
                )
                raw_ids = sel_msg.text.strip()
                await sel_msg.delete(True)
            except ListenerTimeout:
                await m.reply_text("⏰ <b>Timeout!</b> Dobara try karo.", parse_mode=ParseMode.HTML)
                return

            batch_ids = [b.strip() for b in raw_ids.split("&")
                         if b.strip() and b.strip().isdigit()]
            if not batch_ids:
                await m.reply_text(
                    "❌ <b>Invalid IDs.</b> Sirf numbers bhejo jaise <code>1234&5678</code>",
                    parse_mode=ParseMode.HTML
                )
                return

            # ── Step 6: Download thumbnail ───────────────────────────────────
            if config.THUMB_URL:
                try:
                    async with session.get(config.THUMB_URL,
                                           timeout=aiohttp.ClientTimeout(total=15)) as r:
                        if r.status == 200:
                            thumb_path = f"siq_thumb_{int(time.time())}.jpg"
                            with open(thumb_path, "wb") as tf:
                                tf.write(await r.read())
                except Exception:
                    thumb_path = None

            try:
                await editable.delete()
            except Exception:
                pass

            # ── Step 7: Extract each batch ───────────────────────────────────
            total_b = len(batch_ids)
            done    = 0

            for batch_num, batch_id in enumerate(batch_ids, 1):
                # Find course name from list
                matched = next(
                    (c for c in courses
                     if str(c.get("courseId") or c.get("id") or "") == batch_id),
                    None
                )
                preview_title = (matched.get("courseTitle") or matched.get("title")
                                 or f"Course_{batch_id}") if matched else f"Course_{batch_id}"

                status = await m.reply_text(
                    f"⏳ <b>Extracting {batch_num}/{total_b}</b>\n"
                    f"📦 <code>{preview_title[:45]}</code>\n"
                    f"🆔 ID: <code>{batch_id}</code>\n\n"
                    "📡 Content fetch ho raha hai...",
                    parse_mode=ParseMode.HTML
                )
                start_t  = time.time()
                filename = None

                try:
                    async def _prog(idx, tot, tname, found):
                        try:
                            await status.edit(
                                f"⏳ <b>Extracting {batch_num}/{total_b}</b>\n"
                                f"📦 <code>{preview_title[:40]}</code>\n"
                                f"🆔 ID: <code>{batch_id}</code>\n\n"
                                f"📂 Section: {idx}/{tot}\n"
                                f"📌 <code>{tname[:40]}</code>\n"
                                f"🔗 Links: <b>{found}</b>",
                                parse_mode=ParseMode.HTML
                            )
                        except Exception:
                            pass

                    title, all_urls, vc, pc = await _extract_course(
                        session, batch_id, auth, progress_cb=_prog
                    )

                    elapsed    = time.time() - start_t
                    mins, secs = int(elapsed // 60), int(elapsed % 60)
                    fmt_time   = f"{mins}m {secs}s" if mins else f"{secs}s"
                    clean_name = _clean(title)
                    filename   = f"SIQ_{clean_name}.txt"
                    stats      = _count(all_urls)

                    if not all_urls:
                        await status.edit(
                            f"⚠️ <b>No links found:</b> <code>{title}</code>\n\n"
                            "Course empty hai ya content locked hai.",
                            parse_mode=ParseMode.HTML
                        )
                        continue

                    with open(filename, "w", encoding="utf-8") as f:
                        f.write(f"# Study IQ — {title}\n")
                        f.write(f"# Course ID  : {batch_id}\n")
                        f.write(f"# Extracted  : {_now()}\n")
                        f.write(f"# Videos     : {vc}  |  PDFs/Docs: {pc}\n")
                        f.write(f"# Total Links: {stats['total']}\n")
                        f.write("# ─────────────────────────────────────────\n\n")
                        f.write("\n".join(all_urls))

                    user_obj = await bot.get_users(user_id)
                    uname    = user_obj.first_name + (
                        f" {user_obj.last_name}" if user_obj.last_name else "")
                    mention  = f'<a href="tg://user?id={user_id}">{uname}</a>'

                    caption = (
                        f"{title}\n\n"
                        f"🆔 Batch ID : {batch_id}\n\n"
                        f"🎬 Videos: {stats['video']} | 📁 Docs: {stats['pdf'] + stats['doc']}"
                    )
                    log_cap = f"👤 {mention}\n\n" + caption

                    with open(filename, "rb") as f:
                        await m.reply_document(
                            document=f,
                            caption=caption,
                            thumb=thumb_path,
                            file_name=filename,
                            parse_mode=ParseMode.HTML
                        )
                    try:
                        with open(filename, "rb") as f:
                            await bot.send_document(
                                chat_id=PREMIUM_LOGS,
                                document=f,
                                caption=log_cap,
                                thumb=thumb_path,
                                file_name=filename,
                                parse_mode=ParseMode.HTML
                            )
                    except Exception as le:
                        logging.error(f"[SIQ] Log channel error: {le}")

                    done += 1

                except Exception as e:
                    logging.exception(f"[SIQ] Batch {batch_id} error: {e}")
                    await m.reply_text(
                        f"❌ <b>Error — Course</b> <code>{batch_id}</code>:\n"
                        f"<code>{str(e)[:250]}</code>",
                        parse_mode=ParseMode.HTML
                    )
                finally:
                    try:
                        await status.delete()
                    except Exception:
                        pass
                    if filename and os.path.exists(filename):
                        try:
                            os.remove(filename)
                        except Exception:
                            pass

                if batch_num < total_b:
                    await asyncio.sleep(2)

            # ── Done summary ─────────────────────────────────────────────────
            await m.reply_text(
                f"✅ <b>Extraction Complete!</b>\n\n"
                f"📦 <b>{done}/{total_b}</b> courses extracted.\n\n"
                f"💡 Token save kar lo next time ke liye:\n"
                f"<code>{token}</code>",
                parse_mode=ParseMode.HTML
            )

        except Exception as e:
            logging.exception(f"[SIQ] Unexpected: {e}")
            err = f"❌ <b>Error:</b> <code>{str(e)[:300]}</code>"
            try:
                if editable:
                    await editable.edit(err, parse_mode=ParseMode.HTML)
                else:
                    await m.reply_text(err, parse_mode=ParseMode.HTML)
            except Exception:
                await m.reply_text(err, parse_mode=ParseMode.HTML)

        finally:
            if thumb_path and os.path.exists(thumb_path):
                try:
                    os.remove(thumb_path)
                except Exception:
                    pass
            await CONNECTOR.close()


# ─── Without-Purchase extractor (Login once → any Batch ID) ──────────────────

# Android-style headers — the mobile app backend is less restricted
_ANDROID_UA = (
    "Dalvik/2.1.0 (Linux; U; Android 12; SM-G991B Build/SP1A.210812.016)"
)

API_V2 = "https://backend.studyiq.net/app-content-ws/v2/course/getDetails"


def _pick_info(body: dict) -> tuple:
    """Extract (name, price, thumbnail) from an API response dict."""
    name  = (body.get("courseTitle") or body.get("title")
             or body.get("courseSlug") or "")
    price = (body.get("price") or body.get("finalPrice")
             or body.get("amount") or body.get("discountedPrice")
             or body.get("discountPrice") or body.get("basePrice") or "N/A")
    thumb = (body.get("thumbnail") or body.get("thumbUrl")
             or body.get("image") or body.get("courseImage")
             or body.get("bannerImage") or body.get("thumbnailUrl") or "")
    return name, str(price), thumb


async def _fetch_batch_info(session: aiohttp.ClientSession,
                             batch_id: str, auth: dict,
                             preferred: dict = None) -> tuple:
    """Fetch course title + price + thumbnail for a given batch ID.
    Returns (name: str, price: str, thumbnail_url: str).
    """
    if preferred:
        name, price, thumb = _pick_info(preferred)
        if name:
            return name, price, thumb

    try:
        matches = await _search_store(session, batch_id, auth)
        match = next((item for item in matches
                      if _course_id(item) == str(batch_id)), None)
        if match:
            name, price, thumb = _pick_info(match)
            if name:
                return name, price, thumb
    except Exception:
        pass

    url = (f"{API_V2}?courseId={batch_id}&languageId=2"
           f"&isOfflineCourse=false&offlineCentreId=")
    headers = {**WEB_HEADERS, "User-Agent": _ANDROID_UA, **(auth or {})}
    try:
        async with session.get(url, headers=headers,
                               timeout=aiohttp.ClientTimeout(total=15)) as r:
            body = await r.json(content_type=None)
            name, price, thumb = _pick_info(body)
            if name:
                return name, price, thumb
    except Exception:
        pass
    # v1 fallback
    try:
        v1 = await _get_data(session, batch_id, auth)
        name, price, thumb = _pick_info(v1)
        if name:
            return name, price, thumb
    except Exception:
        pass
    return batch_id, "N/A", ""


async def _get_v2(session: aiohttp.ClientSession,
                  batch_id: str, auth: dict,
                  parent_id: str = None) -> dict:
    """
    v2 getDetails — uses Android User-Agent which is less restricted than web.
    Returns full body for both 200 and 403 (403 often still contains structure).
    """
    url = (f"{API_V2}?courseId={batch_id}&languageId=2"
           f"&isOfflineCourse=false&offlineCentreId=")
    if parent_id:
        url += f"&parentId={parent_id}"

    headers = {
        **WEB_HEADERS,
        "User-Agent": _ANDROID_UA,
        **(auth or {}),
    }
    try:
        async with session.get(url, headers=headers,
                               timeout=aiohttp.ClientTimeout(total=30)) as r:
            if r.status in (200, 201):
                return await r.json(content_type=None)
            if r.status == 403:
                try:
                    body = await r.json(content_type=None)
                    if body:
                        logging.info(f"[SIQ-NL] v2 403 keys: {list(body.keys())[:10]}")
                        return body
                except Exception:
                    pass
            if r.status in (400, 401):
                try:
                    body = await r.json(content_type=None)
                    logging.error(
                        f"[SIQ-NL] v2 {r.status} → "
                        f"{body.get('message') or body.get('error') or body}"
                    )
                except Exception:
                    pass
            logging.warning(f"[SIQ-NL] v2 {r.status} → {url}")
            return {}
    except Exception as e:
        logging.error(f"[SIQ-NL] v2 GET error: {e}")
        return {}


async def _extract_course_nologin(session: aiohttp.ClientSession,
                                   batch_id: str, auth: dict,
                                   progress_cb=None) -> tuple:
    """
    Without-purchase extraction.
    Strategy:
      1. v2 getDetails (Android UA) — top-level chapter list + course title
      2. Build chapter_id → chapter_name map from top-level data
      3. ONE bulk call per chapter to get all leaf items (Android API returns
         full-course data regardless of parent_id, so we deduplicate by URL)
      4. Each item labeled with its proper chapter name via parentId lookup
      5. Lesson API per content item — scan all 200/403 bodies for URLs
    """
    all_urls: list[str] = []
    vc = [0]
    pc = [0]

    # ── Title + top-level chapter list ────────────────────────────────────────
    meta_v2 = await _get_v2(session, batch_id, auth)
    title   = (meta_v2.get("courseTitle") or meta_v2.get("title")
               or meta_v2.get("courseSlug") or f"Course_{batch_id}")
    logging.info(f"[SIQ-NL] title={title!r} batch={batch_id}")

    raw_top = meta_v2.get("data") or []
    if not raw_top:
        logging.info("[SIQ-NL] v2 data empty, trying v1 fallback")
        meta_v1 = await _get_data(session, batch_id, auth)
        raw_top = meta_v1.get("data") or []
        if not title or title.startswith("Course_"):
            title = (meta_v1.get("courseTitle") or meta_v1.get("courseSlug")
                     or title)

    chapters = [s for s in raw_top if isinstance(s, dict)]
    logging.info(f"[SIQ-NL] found {len(chapters)} top-level chapters")

    if not chapters:
        logging.warning(f"[SIQ-NL] no chapters found for batch {batch_id}")
        return title, all_urls, 0, 0

    # ── Build chapter_id → chapter_name lookup map ────────────────────────────
    chapter_map: dict[str, str] = {}
    for ch in chapters:
        cid = str(ch.get("contentId") or ch.get("parentId") or ch.get("id") or "")
        cname = (ch.get("name") or ch.get("parentTitle") or "")
        if cid and cname:
            chapter_map[cid] = cname

    logging.info(f"[SIQ-NL] chapter_map has {len(chapter_map)} entries")

    # ── ONE bulk call — Android v2 returns full-course data regardless ─────────
    # We pick the first chapter's id just to trigger a response with all items.
    first_ch = chapters[0]
    first_id = str(first_ch.get("contentId") or first_ch.get("parentId")
                   or first_ch.get("id") or "")

    if progress_cb:
        try:
            await progress_cb(1, len(chapters), "Fetching all content...", 0)
        except Exception:
            pass

    bulk = await _get_v2(session, batch_id, auth,
                         parent_id=first_id if first_id else None)
    all_items = [x for x in (bulk.get("data") or []) if isinstance(x, dict)]

    logging.info(f"[SIQ-NL] bulk returned {len(all_items)} items")

    # ── Process each item with correct chapter label ───────────────────────────
    def _chapter_for(item: dict) -> str:
        """
        Determine the proper chapter/section label for an item.
        Priority:
          1. item.parentId  → look up in chapter_map
          2. item.parentTitle
          3. item.folderName / item.chapterName / item.sectionName
          4. first chapter name as fallback
        """
        pid = str(item.get("parentId") or item.get("subFolderOrderId") or "")
        if pid and pid in chapter_map:
            return chapter_map[pid]
        pt = (item.get("parentTitle") or item.get("folderName")
              or item.get("chapterName") or item.get("sectionName") or "")
        if pt:
            return pt
        return first_ch.get("name") or "Content"

    if all_items:
        tasks = [
            _process_item(session, item, _chapter_for(item),
                          batch_id, auth, all_urls, vc, pc, title)
            for item in all_items
        ]
        await asyncio.gather(*tasks, return_exceptions=True)
    else:
        # Fallback: iterate chapters individually (slower but safer)
        logging.info("[SIQ-NL] bulk empty, falling back to per-chapter calls")
        for idx, ch in enumerate(chapters, 1):
            c_id   = str(ch.get("contentId") or ch.get("parentId")
                         or ch.get("id") or "")
            c_name = ch.get("name") or ch.get("parentTitle") or f"Chapter_{idx}"
            if not c_id:
                continue

            if progress_cb:
                try:
                    await progress_cb(idx, len(chapters), c_name, len(all_urls))
                except Exception:
                    pass

            resp  = await _get_v2(session, batch_id, auth, parent_id=c_id)
            items = [x for x in (resp.get("data") or []) if isinstance(x, dict)]

            tasks = [_process_item(session, item, c_name, batch_id,
                                   auth, all_urls, vc, pc, title)
                     for item in items]
            await asyncio.gather(*tasks, return_exceptions=True)

    # URL-level dedup — same underlying URL can appear with different topic/name
    # prefixes when Android v2 API returns full-course data for each section call.
    # We extract the raw URL from each entry and keep only the first occurrence.
    _url_re = re.compile(r'https?://\S+')
    seen_raw_urls: set = set()
    unique_urls: list = []
    for entry in all_urls:
        m = _url_re.search(entry)
        raw = m.group(0) if m else entry
        if raw not in seen_raw_urls:
            seen_raw_urls.add(raw)
            unique_urls.append(entry)
    all_urls = unique_urls

    return title, all_urls, vc[0], pc[0]


# ─────────────────────────────────────────────────────────────────────────────

async def process_studyiq_nologin(bot, m: Message, user_id: int):
    """StudyIQ public store search followed by optional batch extraction."""
    CONNECTOR = aiohttp.TCPConnector(limit=200, ssl=False)
    async with aiohttp.ClientSession(connector=CONNECTOR) as session:

        editable   = None
        thumb_path = None

        try:
            # ── Prompt ───────────────────────────────────────────────────────
            editable = await m.reply_text(
                "<b>StudyIQ batch search karo</b>\n\n"
                "Batch ID ya course name bhejo.\n"
                "Eg. <code>9281</code> ya <code>NEET 2027</code>",
                parse_mode=ParseMode.HTML
            )

            try:
                inp = await bot.listen(chat_id=m.chat.id,
                                       filters=filters.user(user_id),
                                       timeout=300)
                raw_ids = inp.text.strip() if inp.text else ""
                await inp.delete(True)
            except ListenerTimeout:
                await editable.edit("⏰ Timeout! Dobara try karo.",
                                    parse_mode=ParseMode.HTML)
                return

            if not raw_ids:
                await m.reply_text("❌ Koi input nahi mila.", parse_mode=ParseMode.HTML)
                return

            requested_ids = [
                value.strip() for value in raw_ids.replace("&", ",").split(",")
                if value.strip()
            ]
            direct_batch_ids = requested_ids if requested_ids and all(
                value.isdigit() for value in requested_ids
            ) else []

            if direct_batch_ids:
                # Numeric input is already a batch ID; do not require a search
                # result before starting extraction.
                results = [{"courseId": batch_id} for batch_id in direct_batch_ids]
                await editable.edit(
                    "✅ <b>Batch ID received.</b> Extraction start ho rahi hai:\n"
                    + "\n".join(f"🆔 <code>{batch_id}</code>" for batch_id in direct_batch_ids),
                    parse_mode=ParseMode.HTML,
                )
            else:
                results = await _search_store(session, raw_ids, {})
                results = _sequence_search_results(results, raw_ids)
                if not results:
                    await editable.edit(
                        "⚠️ Search results nahi mile.\n"
                        "StudyIQ search service blocked/down ho sakti hai, "
                        "ya query se koi batch match nahi hua.",
                        parse_mode=ParseMode.HTML
                    )
                    return

                result_lines = ["🔎 <b>Search results:</b>\n"]
                for index, course in enumerate(results, 1):
                    result_lines.append(
                        f"{index}. 🆔 <code>{_course_id(course)}</code> — "
                        f"{_course_title(course)[:70]}"
                    )
                result_lines.append(
                    "\n📥 Extract karne ke liye IDs bhejo:\n"
                    "Single: <code>9281</code>\n"
                    "Multiple: <code>9281&1234</code>"
                )
                result_chunks = []
                current_chunk = []
                current_size = 0
                for line in result_lines:
                    if current_chunk and current_size + len(line) + 1 > 3500:
                        result_chunks.append("\n".join(current_chunk))
                        current_chunk = []
                        current_size = 0
                    current_chunk.append(line)
                    current_size += len(line) + 1
                if current_chunk:
                    result_chunks.append("\n".join(current_chunk))

                await editable.edit(result_chunks[0], parse_mode=ParseMode.HTML)
                for chunk in result_chunks[1:]:
                    await m.reply_text(chunk, parse_mode=ParseMode.HTML)

                try:
                    selection = await bot.listen(
                        chat_id=m.chat.id,
                        filters=filters.user(user_id),
                        timeout=300
                    )
                    raw_ids = selection.text.strip() if selection.text else ""
                    await selection.delete(True)
                except ListenerTimeout:
                    await m.reply_text("⏰ <b>Timeout!</b> Dobara try karo.", parse_mode=ParseMode.HTML)
                    return

            await editable.delete()

            auth = {"Authorization": f"Bearer {STORE_TOKEN}"}
            batch_ids = direct_batch_ids or [
                value.strip() for value in raw_ids.replace("&", ",").split(",")
                if value.strip() and value.strip().isdigit()
            ]
            if not batch_ids:
                await m.reply_text("❌ Valid batch IDs nahi mile. Search result se ID bhejo.",
                                   parse_mode=ParseMode.HTML)
                return

            # Thumbnail once
            if config.THUMB_URL:
                try:
                    async with session.get(
                            config.THUMB_URL,
                            timeout=aiohttp.ClientTimeout(total=15)) as r:
                        if r.status == 200:
                            thumb_path = f"siq_nl_thumb_{int(time.time())}.jpg"
                            with open(thumb_path, "wb") as tf:
                                tf.write(await r.read())
                except Exception:
                    thumb_path = None

            # ── Extract each batch ────────────────────────────────────────────
            for batch_id in batch_ids:

                selected = next(
                    (item for item in results
                     if _course_id(item) == batch_id), None
                )
                batch_name, batch_price, batch_thumb = await _fetch_batch_info(
                    session, batch_id, auth, preferred=selected
                )
                clean_name = _clean(batch_name)
                filename   = None
                status     = None

                try:
                    status = await m.reply_text(
                        f"📥 <b>Extracting from:</b> {batch_name}",
                        parse_mode=ParseMode.HTML
                    )

                    title, all_urls, vc, pc = await _extract_course_nologin(
                        session, batch_id, auth
                    )
                    stats = _count(all_urls)

                    if not all_urls:
                        await status.edit(
                            f"⚠️ No links found for <code>{batch_id}</code>",
                            parse_mode=ParseMode.HTML
                        )
                        continue

                    filename = f"{clean_name}.txt"
                    with open(filename, "w", encoding="utf-8") as f:
                        f.write("\n".join(all_urls))
                        if batch_thumb:
                            f.write(f"\n\nBatch Thumbnail : {batch_thumb}")

                    thumb_part = (
                        f' | <a href="{batch_thumb}">🖼</a>' if batch_thumb else ""
                    )
                    price_line = f"\n💸 Price : {batch_price}\n" if batch_price else ""

                    caption = (
                        f"<b>StudyIq Pro</b> - {batch_name}\n\n"
                        f"🆔 Batch ID : <code>{batch_id}</code>\n"
                        f"{price_line}"
                        f"\n🎬 Videos: {stats['video']} | 📁 Docs: {stats['pdf'] + stats['doc']}{thumb_part}"
                    )

                    user_obj = await bot.get_users(user_id)
                    uname    = user_obj.first_name + (
                        f" {user_obj.last_name}" if user_obj.last_name else "")
                    mention  = f'<a href="tg://user?id={user_id}">{uname}</a>'
                    log_cap  = f"{mention}\n\n{caption}"

                    with open(filename, "rb") as f:
                        await m.reply_document(
                            document=f, caption=caption,
                            thumb=thumb_path, file_name=filename,
                            parse_mode=ParseMode.HTML
                        )
                    try:
                        with open(filename, "rb") as f:
                            await bot.send_document(
                                chat_id=PREMIUM_LOGS, document=f,
                                caption=log_cap, thumb=thumb_path,
                                file_name=filename, parse_mode=ParseMode.HTML
                            )
                    except Exception as le:
                        logging.error(f"[SIQ-NL] Log error: {le}")

                except Exception as e:
                    logging.exception(f"[SIQ-NL] Batch {batch_id}: {e}")
                    try:
                        err = f"❌ Error — <code>{batch_id}</code>: <code>{str(e)[:200]}</code>"
                        if status:
                            await status.edit(err, parse_mode=ParseMode.HTML)
                        else:
                            await m.reply_text(err, parse_mode=ParseMode.HTML)
                    except Exception:
                        pass
                finally:
                    if status:
                        try:
                            await status.delete()
                        except Exception:
                            pass
                    if filename and os.path.exists(filename):
                        try:
                            os.remove(filename)
                        except Exception:
                            pass

        except Exception as e:
            logging.exception(f"[SIQ-NL] Unexpected: {e}")
            try:
                err = f"❌ <b>Error:</b> <code>{str(e)[:300]}</code>"
                if editable:
                    await editable.edit(err, parse_mode=ParseMode.HTML)
                else:
                    await m.reply_text(err, parse_mode=ParseMode.HTML)
            except Exception:
                pass

        finally:
            if thumb_path and os.path.exists(thumb_path):
                try:
                    os.remove(thumb_path)
                except Exception:
                    pass
            await CONNECTOR.close()


# ─── Command handlers ─────────────────────────────────────────────────────────

async def siqfree_cmd(client, message: Message):
    user_id    = message.from_user.id
    is_premium = await plans_db.check_premium(user_id)
    if user_id != OWNER_ID and not is_premium:
        await message.reply_text(
            "⚠️ <b>Premium Required</b>\n\n"
            "Yeh feature sirf premium users ke liye hai.\n"
            "Admin se contact karo.",
            parse_mode=ParseMode.HTML
        )
        return
    await process_studyiq_nologin(client, message, user_id)


async def freeiq_cmd(client, message: Message):
    user_id    = message.from_user.id
    is_premium = await plans_db.check_premium(user_id)
    if user_id != OWNER_ID and not is_premium:
        await message.reply_text(
            "⚠️ <b>Premium Required</b>\n\n"
            "Yeh feature sirf premium users ke liye hai.\n"
            "Admin se contact karo.",
            parse_mode=ParseMode.HTML
        )
        return
    await process_studyiq_nologin(client, message, user_id)

