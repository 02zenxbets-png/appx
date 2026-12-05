"""
SelectionWay Pro — Full Extractor
==================================
Backend : Hranker (gdgoenkaratia.com/api)
Also tries Appx-style endpoints as fallback
Flow    : Fetch ALL batches (paginated + multi-endpoint) → User picks
          by number (1,3,5) or "all" → Extract content → Send TXT
"""

import os
import html
import re
import time
import asyncio
import logging
import aiohttp
from io import BytesIO
from concurrent.futures import ThreadPoolExecutor
from pyrogram import Client, filters
from pyrogram.enums import ParseMode
from pyrogram.types import Message

try:
    from pyromod.exceptions import ListenerTimeout
except ImportError:
    try:
        from pyromod.listen import ListenerTimeout
    except ImportError:
        class ListenerTimeout(Exception):
            pass

from Extractor import app
from Extractor.modules.pw_format import format_content_line
from Extractor.modules.progress import ProgressReporter, format_extraction_progress
from config import PREMIUM_LOGS
import config

join = config.join
THREADPOOL = ThreadPoolExecutor(max_workers=500)
log = logging.getLogger(__name__)

# ─── API Endpoints ────────────────────────────────────────────────────────────

HRANKER_BASE = "https://gdgoenkaratia.com/api"

# Appx-style endpoint on same domain (try as fallback)
APPX_ENDPOINTS = [
    f"{HRANKER_BASE}/get/livecourselistv3?userid=&start=-1",
    f"{HRANKER_BASE}/get/courselistv2?userid=&start=-1",
    f"{HRANKER_BASE}/get/livecourselistv2?userid=&start=-1",
]

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/124.0.0.0 Mobile Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Referer": "https://www.selectionway.com/",
    "Origin": "https://www.selectionway.com",
}

TIMEOUT = aiohttp.ClientTimeout(total=40)

# ─── Batch Fetchers ───────────────────────────────────────────────────────────

async def _get_json(session: aiohttp.ClientSession, url: str) -> dict | None:
    try:
        async with session.get(url, headers=HEADERS, timeout=TIMEOUT) as r:
            if r.status != 200:
                return None
            return await r.json(content_type=None)
    except Exception as e:
        log.debug(f"[SW] GET {url} → {e}")
        return None


async def _fetch_hranker_all(session: aiohttp.ClientSession) -> list:
    """
    Fetch ALL batches from Hranker API — including ones removed/hidden
    from the live website (status != "active").

    Key insight: `/api/courses` (no `/active` suffix) returns the FULL
    catalog with a `status` field ("active" / "inactive"), while
    `/api/courses/active` only returns the ~20-30 currently live ones.
    So we hit `/courses` FIRST (primary source of truth), then still
    layer `/courses/active` + pagination + other fallbacks on top in
    case any batch exists in one list but not the other.
    """
    seen_ids: set = set()
    all_batches: list = []

    # ── Pattern 0: /courses — full catalog, active + inactive/removed ─────
    url = f"{HRANKER_BASE}/courses?userId="
    data = await _get_json(session, url)
    if data and data.get("state") == 200:
        items = data.get("data") or []
        if isinstance(items, list):
            added = _merge(all_batches, seen_ids, items)
            n_inactive = sum(1 for i in items if i.get("status") != "active")
            log.info(f"[SW] /courses → {len(items)} ({added} new, {n_inactive} inactive/removed)")
    await asyncio.sleep(0.3)

    # ── Pattern 1: /courses/active with optional limit ────────────────────
    for limit_param in ["", "&limit=200", "&limit=500", "&page_size=200"]:
        url = f"{HRANKER_BASE}/courses/active?userId={limit_param}"
        data = await _get_json(session, url)
        if data and data.get("state") == 200:
            items = data.get("data") or []
            if isinstance(items, list):
                added = _merge(all_batches, seen_ids, items)
                log.info(f"[SW] /courses/active{limit_param} → {len(items)} ({added} new)")
                if len(items) >= 100:
                    break  # likely got all in one shot
    await asyncio.sleep(0.3)

    # ── Pattern 2: pagination with page param ─────────────────────────────
    if len(all_batches) < 50:
        for page in range(1, 10):
            url = f"{HRANKER_BASE}/courses/active?userId=&page={page}&limit=50"
            data = await _get_json(session, url)
            if not data or data.get("state") != 200:
                break
            items = data.get("data") or []
            if not items:
                break
            added = _merge(all_batches, seen_ids, items)
            log.info(f"[SW] page={page} → {len(items)} items ({added} new)")
            if len(items) < 50:
                break
            await asyncio.sleep(0.3)

    # ── Pattern 3: other catalog-style endpoints (extra fallback) ──────────
    for ep in ["/courses/all?userId=", "/courses/list?userId="]:
        url = HRANKER_BASE + ep
        data = await _get_json(session, url)
        if data and (data.get("state") == 200 or data.get("status") == 200):
            items = data.get("data") or []
            if isinstance(items, list) and items:
                added = _merge(all_batches, seen_ids, items)
                log.info(f"[SW] {ep} → {len(items)} items ({added} new)")
        await asyncio.sleep(0.2)

    return all_batches


async def _fetch_appx_fallback(session: aiohttp.ClientSession) -> list:
    """Try Appx-style endpoints on Hranker domain as fallback."""
    seen_ids: set = set()
    batches: list = []

    for url in APPX_ENDPOINTS:
        data = await _get_json(session, url)
        if not data:
            continue

        # Appx returns {"status": 1, "data": [...]}
        items = data.get("data") or []
        if not isinstance(items, list) or not items:
            continue

        # Normalize Appx fields to Hranker format
        for item in items:
            norm = {
                "id":    item.get("id") or item.get("course_id") or item.get("courseid"),
                "title": item.get("title") or item.get("course_name") or item.get("name", ""),
                "isFree": bool(item.get("is_free") or item.get("isFree")),
                "price":  item.get("price") or item.get("amount") or "N/A",
                "_appx":  True,
            }
            if norm["id"] and str(norm["id"]) not in seen_ids:
                seen_ids.add(str(norm["id"]))
                batches.append(norm)

        if batches:
            log.info(f"[SW] Appx fallback {url} → {len(batches)} batches")
            break
        await asyncio.sleep(0.3)

    return batches


def _merge(dest: list, seen: set, items: list) -> int:
    added = 0
    for item in items:
        bid = str(item.get("id") or "")
        if bid and bid not in seen:
            seen.add(bid)
            dest.append(item)
            added += 1
    return added


async def sw_fetch_all_batches(session: aiohttp.ClientSession) -> list:
    """
    Master batch fetcher — tries Hranker endpoints first, then Appx fallback.
    Returns normalized list of batch dicts.
    """
    batches = await _fetch_hranker_all(session)

    if not batches:
        log.info("[SW] Hranker fetch empty — trying Appx fallback...")
        batches = await _fetch_appx_fallback(session)

    return batches


# ─── Content Fetchers ─────────────────────────────────────────────────────────

async def sw_fetch_topics(session: aiohttp.ClientSession, course_id: str) -> list:
    url = f"{HRANKER_BASE}/topic-and-section?courseId={course_id}&userId="
    data = await _get_json(session, url)
    if data and data.get("state") == 200:
        return data.get("data", {}).get("topics", [])
    return []


async def sw_fetch_classes(
    session: aiohttp.ClientSession, topic_id: str, course_id: str
) -> list:
    url = f"{HRANKER_BASE}/topics/{topic_id}/classes?courseId={course_id}&userId="
    try:
        async with session.get(url, headers=HEADERS, timeout=aiohttp.ClientTimeout(total=60)) as r:
            data = await r.json(content_type=None)
            if data.get("state") == 200:
                return data.get("data", {}).get("classes", [])
    except Exception as e:
        log.debug(f"[SW] classes topic={topic_id}: {e}")
    return []


# ─── Content Extractor ────────────────────────────────────────────────────────

def _is_youtube(url: str) -> bool:
    return "youtube.com" in url or "youtu.be" in url


async def sw_extract_content(
    session: aiohttp.ClientSession,
    course_id: str,
    on_subject=None,
    on_chapter=None,
) -> tuple:
    """
    Extract m3u8, PDF, YouTube links.
    Returns (lines, video_count, pdf_count)
    """
    topics = await sw_fetch_topics(session, course_id)
    if not topics:
        return [], 0, 0

    lines: list       = []
    video_count: int  = 0
    pdf_count: int    = 0

    for topic in topics:
        topic_name = topic.get("topicName", "Unknown Topic")
        topic_id   = topic.get("topicId")

        classes = await sw_fetch_classes(session, topic_id, course_id)
        if not classes:
            continue

        subjects_seen = set()
        chapter_subjects = set()
        for cls in classes:
            section = cls.get("internalSection") or {}
            subject_name = section.get("sectionName") or "General"
            if subject_name not in subjects_seen:
                subjects_seen.add(subject_name)
                if on_subject:
                    await on_subject(subject_name)
            chapter_subject = (subject_name, topic_name)
            if chapter_subject not in chapter_subjects:
                chapter_subjects.add(chapter_subject)
                if on_chapter:
                    await on_chapter(subject_name, topic_name)

            title = cls.get("title", "Untitled")
            subtopic = cls.get("subTopic") or {}
            subtopic_name = subtopic.get("subTopicName", "").strip()
            chapter_label = (
                f"{topic_name} - {subtopic_name}" if subtopic_name else topic_name
            )

            def add_content(url: str):
                lines.append(
                    format_content_line(subject_name, chapter_label, title, url)
                )

            # ── HLS / m3u8 ──────────────────────────────────────────
            hls = (cls.get("class_link") or "").strip()
            if hls and (".m3u8" in hls or _is_youtube(hls)):
                add_content(hls)
                video_count += 1

            # ── YouTube fallback fields ──────────────────────────────
            yt = (
                cls.get("youtubeUrl") or cls.get("youtube_url") or
                cls.get("youtubeLink") or ""
            ).strip()
            if yt and _is_youtube(yt) and yt != hls:
                add_content(yt)
                video_count += 1

            # ── PDFs ────────────────────────────────────────────────
            for pdf in (cls.get("classPdf") or []):
                pdf_url = (pdf.get("url") or "").strip()
                if pdf_url and pdf_url.endswith(".pdf"):
                    add_content(pdf_url)
                    pdf_count += 1

        await asyncio.sleep(0.3)

    return lines, video_count, pdf_count


# ─── Bot Handler ──────────────────────────────────────────────────────────────

async def process_selectionway(bot: Client, m: Message, user_id: int):
    """Main handler for SelectionWay extraction."""
    CONNECTOR = aiohttp.TCPConnector(limit=100)
    async with aiohttp.ClientSession(connector=CONNECTOR) as session:
        editable   = None
        thumb_path = None
        try:
            editable = await m.reply_text(
                "⏳ <b>SelectionWay — saari batches fetch ho rahi hain...</b>",
                parse_mode=ParseMode.HTML,
            )

            batches = await sw_fetch_all_batches(session)

            if not batches:
                await editable.edit(
                    "❌ <b>Koi batch nahi mila.</b> API down ho sakti hai, baad mein try karo.",
                    parse_mode=ParseMode.HTML,
                )
                return

            total_b = len(batches)

            # ── Build the batch list — ONLY sent as a TXT file, no extra ──
            # chat message (100+ batches / Hindi titles would blow past
            # Telegram's message-length limit anyway).
            file_lines = [
                "SelectionWay Pro Login Successful ✅",
                "",
                "BATCH ID ➤ BATCH NAME",
                "",
            ]
            all_ids = []
            for b in batches:
                bid   = str(b.get("id", "N/A"))
                bname = b.get("title", "Unknown")
                price = b.get("discountPrice") or b.get("price") or b.get("finalPrice") or b.get("amount")
                tag   = "" if b.get("isFree") else (f" ✳️ ₹{price}" if price else "")

                file_lines.append(f"{bid} - {bname}{tag}")
                file_lines.append("")
                all_ids.append(bid)

            file_lines.append("For All Extraction - ")
            file_lines.append(",".join(all_ids))

            buf = BytesIO("\n".join(file_lines).encode())
            buf.name = "All Selectionway Batches.txt"

            await editable.delete()
            await m.reply_document(
                document=buf,
                file_name=buf.name,
                caption="Send Batch ID To Extract Txt file.",
            )

            # ── Wait for user selection ────────────────────────────────
            try:
                sel_inp  = await bot.listen(
                    chat_id=m.chat.id,
                    filters=filters.user(user_id),
                    timeout=300,
                )
                sel_text = (sel_inp.text or "").strip().lower()
                await sel_inp.delete(True)
            except ListenerTimeout:
                await m.reply_text("⏰ <b>Timeout!</b>", parse_mode=ParseMode.HTML)
                return

            # ── Parse selection ────────────────────────────────────────
            if sel_text == "all":
                selected = batches
            else:
                selected = []
                for tok in re.split(r"[\s,]+", sel_text):
                    tok = tok.strip()
                    if not tok:
                        continue
                    # Try as number first
                    try:
                        idx = int(tok) - 1
                        if 0 <= idx < len(batches):
                            selected.append(batches[idx])
                        continue
                    except ValueError:
                        pass
                    # Try as batch ID string
                    match = next(
                        (b for b in batches if str(b.get("id")) == tok), None
                    )
                    if match:
                        selected.append(match)

                if not selected:
                    await m.reply_text(
                        "❌ <b>Invalid selection.</b> Sahi Batch ID bhejo.",
                        parse_mode=ParseMode.HTML,
                    )
                    return

            # ── Thumbnail download ─────────────────────────────────────
            if config.THUMB_URL:
                try:
                    async with session.get(
                        config.THUMB_URL,
                        timeout=aiohttp.ClientTimeout(total=15),
                    ) as r:
                        if r.status == 200:
                            thumb_path = f"/tmp/sw_thumb_{int(time.time())}.jpg"
                            with open(thumb_path, "wb") as tf:
                                tf.write(await r.read())
                except Exception:
                    thumb_path = None

            total_sel = len(selected)

            # ── Extract each selected batch ────────────────────────────
            for num, batch in enumerate(selected, 1):
                batch_id    = str(batch.get("id", ""))
                batch_title = batch.get("title", "Unknown Batch")
                batch_price = (
                    batch.get("price") or batch.get("finalPrice") or
                    batch.get("amount") or "N/A"
                )
                clean_name = re.sub(r'[<>:"/\\|?*]', "_", batch_title).strip()
                filename   = f"{clean_name}.txt"

                status_msg = await m.reply_text(
                    format_extraction_progress(batch_title),
                    parse_mode=ParseMode.HTML,
                )
                progress_reporter = ProgressReporter(
                    status_msg, logger=log, parse_mode=ParseMode.HTML
                )
                progress_reporter.start()
                start_time = time.time()

                try:
                    async def update_subject(subject_name: str):
                        await progress_reporter.update(
                            format_extraction_progress(batch_title, subject_name)
                        )

                    async def update_chapter(subject_name: str, chapter_name: str):
                        await progress_reporter.update(
                            format_extraction_progress(
                                batch_title, subject_name, chapter_name
                            )
                        )

                    lines, vc, pc = await sw_extract_content(
                        session,
                        batch_id,
                        on_subject=update_subject,
                        on_chapter=update_chapter,
                    )

                    elapsed     = time.time() - start_time
                    mins, secs  = int(elapsed // 60), int(elapsed % 60)
                    fmt_time    = f"{mins}m {secs}s" if mins else f"{secs}s"

                    if not lines:
                        await status_msg.delete()
                        await m.reply_text(
                            f"⚠️ <b>No content:</b> <code>{batch_title}</code> — skipping.",
                            parse_mode=ParseMode.HTML,
                        )
                        continue

                    banner_url = batch.get("banner") or batch.get("bannerSquare") or ""

                    txt_lines = list(lines)
                    if banner_url:
                        txt_lines.append(f"Batch thumbnail: {banner_url}")
                    txt_content = "\n".join(txt_lines)
                    caption = (
                        f"<b>SelectionWay Pro - {batch_title}</b>\n\n"
                        f"🆔 <b>Batch ID :</b> <code>{batch_id}</code>\n\n"
                        f"💸 <b>Price :</b> ₹{batch_price}\n\n"
                        f"🎬 <b>Videos:</b> {vc} | 📁 <b>Docs:</b> {pc}\n"
                        f"<a href=\"{banner_url}\">🖼</a>"
                    )

                    buf = BytesIO(txt_content.encode())
                    buf.name = filename

                    # Send to user
                    await m.reply_document(
                        document=buf,
                        caption=caption,
                        file_name=filename,
                        thumb=thumb_path,
                        parse_mode=ParseMode.HTML,
                    )

                    # Log to PREMIUM_LOGS
                    try:
                        buf.seek(0)
                        await bot.send_document(
                            chat_id=PREMIUM_LOGS,
                            document=buf,
                            caption=caption,
                            file_name=filename,
                            thumb=thumb_path,
                            parse_mode=ParseMode.HTML,
                        )
                    except Exception:
                        pass

                except Exception as e:
                    log.error(f"[SW] batch {batch_id}: {e}")
                    await m.reply_text(
                        f"❌ <b>Error:</b> <code>{batch_title}</code>: <code>{e}</code>",
                        parse_mode=ParseMode.HTML,
                    )
                finally:
                    await progress_reporter.close()
                    try:
                        await status_msg.delete()
                    except Exception:
                        pass
                    try:
                        if os.path.exists(filename):
                            os.remove(filename)
                    except Exception:
                        pass

                if num < total_sel:
                    await asyncio.sleep(2)

        except Exception as e:
            log.exception(f"[SW] Unexpected: {e}")
            msg = f"❌ <b>Error:</b> <code>{e}</code>"
            if editable:
                try:
                    await editable.edit(msg, parse_mode=ParseMode.HTML)
                except Exception:
                    await m.reply_text(msg, parse_mode=ParseMode.HTML)
            else:
                await m.reply_text(msg, parse_mode=ParseMode.HTML)

        finally:
            if thumb_path and os.path.exists(thumb_path):
                try:
                    os.remove(thumb_path)
                except Exception:
                    pass
            await CONNECTOR.close()
