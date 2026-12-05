"""
JRF Adda Pro — No-Login Search + Batch Extractor
==================================================
Backend : https://beta.jrfadda.com/api  (fully public, zero auth)

Flow:
  1. User taps "JrfAdda Pro"
  2. Bot asks: "Type Batch Name To Search"
  3. User types a keyword  →  Bot fetches matching packages and shows:

       JrfAdda Pro ✅

       BATCH ID ➤ BATCH NAME
       123 - XYZ Batch ✳️ ₹999
       ...
       123,456,789  (comma-separated IDs for multi-extraction)

  4. User sends one or more batch IDs (comma-separated)
  5. For each ID:
       GET /package/topics/{id}              → topic list
       GET /package/topics/{id}/videos/{t}   → videos per topic
       Build TXT: (TopicName) Lecture Title:URL
       Send TXT

API endpoints used (all 100% public, no auth):
  POST /package/list/non-paged  {"search": "..."}
  GET  /package/topics/{id}
  GET  /package/topics/{id}/videos/{topicId}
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
from Extractor.modules.next_topper_pro import _fetch_document_thumbnail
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

BASE = "https://beta.jrfadda.com/api"
MAX_RESULTS_DISPLAY = 50   # cap shown in search results message

_HDR = {
    "Accept": "application/json",
    "Content-Type": "application/json",
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Origin": "https://www.jrfadda.com",
    "Referer": "https://www.jrfadda.com/",
}

TIMEOUT = aiohttp.ClientTimeout(total=30)


# ─── HTTP helpers ────────────────────────────────────────────────────────────────

async def _get(sess: aiohttp.ClientSession, path: str):
    try:
        async with sess.get(
            BASE + path, headers=_HDR, timeout=TIMEOUT, ssl=False
        ) as r:
            return await r.json(content_type=None)
    except Exception as e:
        log.error(f"[JRFAdda] GET {path}: {e}")
        return {}


async def _post(sess: aiohttp.ClientSession, path: str, body: dict):
    try:
        async with sess.post(
            BASE + path, json=body, headers=_HDR, timeout=TIMEOUT, ssl=False
        ) as r:
            return await r.json(content_type=None)
    except Exception as e:
        log.error(f"[JRFAdda] POST {path}: {e}")
        return {}


# ─── API calls ───────────────────────────────────────────────────────────────────

async def api_search_packages(sess: aiohttp.ClientSession, query: str) -> list:
    """
    Search packages by name. Returns list of dicts:
      {id, name, price, thumbnail}
    Uses POST /package/list/non-paged with {"search": query}.
    """
    body = {"search": query.strip()}
    data = await _post(sess, "/package/list/non-paged", body)
    raw = data.get("responsePacket") or data.get("data") or []
    if isinstance(raw, dict):
        raw = raw.get("data") or raw.get("list") or []
    if not isinstance(raw, list):
        return []

    result = []
    for p in raw:
        pid = p.get("dlb_pkg_id") or p.get("id")
        name = (p.get("dlb_pkg_title") or p.get("name") or "").strip()
        offer = p.get("dlb_pkg_offerprice") or 0
        price = p.get("dlb_pkg_price") or 0
        display_price = offer if offer > 0 else price
        # try multiple thumbnail field names
        thumbnail = (
            p.get("dlb_pkg_image") or
            p.get("dlb_pkg_thumbnail") or
            p.get("thumbnail") or
            p.get("imageUrl") or
            p.get("image") or
            ""
        ).strip() if isinstance(
            p.get("dlb_pkg_image") or p.get("dlb_pkg_thumbnail") or
            p.get("thumbnail") or p.get("imageUrl") or p.get("image"), str
        ) else ""
        if pid:
            result.append({
                "id": str(pid),
                "name": name,
                "price": int(display_price),
                "thumbnail": thumbnail,
            })
    return result


async def api_batch_detail(sess: aiohttp.ClientSession, pkg_id: str) -> dict:
    """Try GET /package/{id} to fetch batch detail including thumbnail."""
    data = await _get(sess, f"/package/{pkg_id}")
    raw = data.get("responsePacket") or data.get("data") or {}
    if isinstance(raw, list) and raw:
        raw = raw[0]
    if not isinstance(raw, dict):
        return {}
    return raw


async def api_topics(sess: aiohttp.ClientSession, pkg_id: str) -> list:
    """GET /package/topics/{id} → [{"uuid": N, "topicName": "..."}, ...]"""
    data = await _get(sess, f"/package/topics/{pkg_id}")
    raw = data.get("responsePacket") or data.get("data") or []
    return raw if isinstance(raw, list) else []


async def api_videos(sess: aiohttp.ClientSession, pkg_id: str, topic_id) -> list:
    """GET /package/topics/{id}/videos/{topicId} → video list"""
    data = await _get(sess, f"/package/topics/{pkg_id}/videos/{topic_id}")
    raw = data.get("responsePacket") or data.get("data") or []
    return raw if isinstance(raw, list) else []


# ─── Formatting helpers ──────────────────────────────────────────────────────────

def _lecture_title(v: dict) -> str:
    return (
        (v.get("titleHindi") or "").strip() or
        (v.get("titleEnglish") or "").strip() or
        "Lecture"
    )


def _clean_fname(s: str) -> str:
    return re.sub(r'[\\/:*?"<>|\n\r\t]+', "_", s).strip()[:80]


def _add_lines(lines: list, topic_name: str, v: dict, vc: list, pc: list):
    """Append (TopicName) Title:URL lines for one video item."""
    title = _lecture_title(v)
    prefix = f"({topic_name}) {title}"

    hls = (v.get("hlsPath") or "").strip()
    pdf = (v.get("pdfUrl") or "").strip()

    if hls:
        lines.append(f"{prefix}:{hls}")
        vc[0] += 1
    if pdf:
        lines.append(f"{prefix}:{pdf}")
        pc[0] += 1


def _build_search_message(packages: list, query: str, total_found: int) -> str:
    """Build the Telegram message showing search results."""
    shown = packages[:MAX_RESULTS_DISPLAY]
    ids_line = ",".join(p["id"] for p in shown)

    header = (
        "JrfAdda Pro ✅\n\n\n"
        f"<b>BATCH ID ➤ BATCH NAME</b>\n\n"
    )

    rows = []
    for p in shown:
        rows.append(f"{p['id']} - {p['name']} ✳️ ₹{p['price']}")

    body = "\n\n".join(rows)

    footer = f"\n\n<code>{ids_line}</code>"

    note = ""
    if total_found > MAX_RESULTS_DISPLAY:
        note = (
            f"\n\n<i>Showing {MAX_RESULTS_DISPLAY} of {total_found} results. "
            "Refine your search for fewer results.</i>"
        )

    return header + body + footer + note


# ─── Single batch extractor ──────────────────────────────────────────────────────

async def _extract_one(
    bot, m: Message, sess: aiohttp.ClientSession,
    pkg_id: str, pkg_name: str, user_id: int,
    thumb_path: str | None,
    batch_thumbnail_url: str = "",
):
    """Extract one batch and send the TXT file."""
    prog = await m.reply_text(
        format_extraction_progress(pkg_name or pkg_id),
        parse_mode=ParseMode.HTML,
    )
    out_file = None
    try:
        topics = await api_topics(sess, pkg_id)

        if not topics:
            # silently remove progress message, do nothing
            try:
                await prog.delete()
            except Exception:
                pass
            return

        content_lines = []
        vc = [0]
        pc = [0]

        for topic in topics:
            topic_id = topic.get("uuid") or topic.get("id") or ""
            topic_name = (
                topic.get("topicName") or topic.get("name") or "General"
            ).strip()

            if not topic_id:
                continue

            await prog.edit(
                format_extraction_progress(pkg_name or pkg_id, topic_name),
                parse_mode=ParseMode.HTML,
            )

            videos = await api_videos(sess, pkg_id, topic_id)
            for v in videos:
                _add_lines(content_lines, topic_name, v, vc, pc)

        if not content_lines:
            await prog.edit(
                "<b>No downloadable content found.</b>\n\n"
                "The batch may have no recorded lectures or PDFs yet.",
                parse_mode=ParseMode.HTML,
            )
            return

        # If we still don't have a thumbnail URL, try fetching from detail API
        if not batch_thumbnail_url:
            detail = await api_batch_detail(sess, pkg_id)
            batch_thumbnail_url = (
                detail.get("dlb_pkg_image") or
                detail.get("dlb_pkg_thumbnail") or
                detail.get("thumbnail") or
                detail.get("imageUrl") or
                detail.get("image") or
                ""
            )
            if not isinstance(batch_thumbnail_url, str):
                batch_thumbnail_url = ""
            batch_thumbnail_url = batch_thumbnail_url.strip()

        # Append batch thumbnail to last line of txt
        if batch_thumbnail_url:
            content_lines.append(f"batch thumbnail: {batch_thumbnail_url}")
        document_thumb = await _fetch_document_thumbnail(
            sess,
            asyncio.Semaphore(1),
            batch_thumbnail_url
            if batch_thumbnail_url.startswith(("http://", "https://"))
            else "",
        ) or thumb_path

        # user mention
        try:
            u = await bot.get_users(user_id)
            uname = u.first_name + (f" {u.last_name}" if u.last_name else "")
            mention = f'<a href="tg://user?id={user_id}">{uname}</a>'
        except Exception:
            mention = f"User {user_id}"

        # write TXT — filename is batch name only, no timestamp
        fname_base = _clean_fname(pkg_name or pkg_id)
        out_file = f"{fname_base}.txt"
        with open(out_file, "w", encoding="utf-8") as f:
            f.write("\n".join(content_lines) + "\n")

        # Caption in IFAS Pro style
        caption = (
            f"<b>JRF Adda Pro</b> - {pkg_name or pkg_id}\n\n"
            f"🆔 Batch ID : <code>{pkg_id}</code>\n\n"
            f"🎬 Videos : {vc[0]} | 📁 PDFs : {pc[0]}"
        )
        log_cap = f"👤 {mention}\n\n" + caption

        await prog.delete()
        prog = None

        with open(out_file, "rb") as f:
            await m.reply_document(
                document=f,
                caption=caption,
                thumb=document_thumb,
                file_name=out_file,
                parse_mode=ParseMode.HTML,
            )

        try:
            with open(out_file, "rb") as f:
                if hasattr(document_thumb, "seek"):
                    document_thumb.seek(0)
                await bot.send_document(
                    chat_id=PREMIUM_LOGS,
                    document=f,
                    caption=log_cap,
                    thumb=document_thumb,
                    file_name=out_file,
                    parse_mode=ParseMode.HTML,
                )
        except Exception as le:
            log.error(f"[JRFAdda] Log channel: {le}")

    except Exception as err:
        log.exception(f"[JRFAdda] _extract_one {pkg_id}: {err}")
        msg = f"<b>Error extracting {pkg_id}:</b>\n<code>{str(err)[:200]}</code>"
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


# ─── Main handler ────────────────────────────────────────────────────────────────

async def process_jrfadda_pro(bot, m: Message, user_id: int):
    thumb_path = None

    conn = aiohttp.TCPConnector(limit=10, ssl=False)
    async with aiohttp.ClientSession(connector=conn) as sess:
        try:
            # ── Step 1: Ask for search query ─────────────────────────────────────
            ask_msg = await m.reply_text(
                "<b>Type Batch Name To Search</b>\n\n"
                "<i>e.g.</i> <code>CS Paper 2</code> or <code>DBMS</code>",
                parse_mode=ParseMode.HTML,
            )

            try:
                inp = await bot.listen(
                    chat_id=m.chat.id, filters=filters.user(user_id), timeout=300
                )
                query = (inp.text or "").strip()
                await inp.delete(True)
            except ListenerTimeout:
                await ask_msg.edit("Timeout! Please restart.", parse_mode=ParseMode.HTML)
                return

            await ask_msg.delete()

            if not query:
                await m.reply_text("No search query entered.", parse_mode=ParseMode.HTML)
                return

            # ── Step 2: Fetch matching packages ──────────────────────────────────
            wait_msg = await m.reply_text(
                f"Searching for <b>{query}</b>...", parse_mode=ParseMode.HTML
            )

            packages = await api_search_packages(sess, query)
            await wait_msg.delete()

            if not packages:
                await m.reply_text(
                    f"<b>No batches found for:</b> <code>{query}</code>\n\n"
                    "Try a different keyword.",
                    parse_mode=ParseMode.HTML,
                )
                return

            total_found = len(packages)

            # ── Step 3: Show search results ───────────────────────────────────────
            result_text = _build_search_message(packages, query, total_found)

            # Telegram 4096 char limit — split if needed
            if len(result_text) > 4096:
                result_text = result_text[:4090] + "…"

            result_msg = await m.reply_text(result_text, parse_mode=ParseMode.HTML)

            # ── Step 4: Ask for batch ID(s) ───────────────────────────────────────
            prompt = await m.reply_text(
                "<b>Send Batch ID to Extract</b>\n\n"
                "For multiple batches, send comma-separated IDs\n"
                "<i>e.g.</i> <code>500,501,502</code>",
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

            # Delete the batch list message after user sends IDs
            try:
                await result_msg.delete()
            except Exception:
                pass

            if not id_input:
                await m.reply_text("No batch ID entered.", parse_mode=ParseMode.HTML)
                return

            # Parse comma-separated IDs
            raw_ids = [x.strip() for x in id_input.split(",") if x.strip()]
            pkg_ids = []
            for rid in raw_ids:
                if re.match(r'^\d+$', rid):
                    pkg_ids.append(rid)

            if not pkg_ids:
                await m.reply_text(
                    "Invalid ID(s). Please send numeric batch ID(s).",
                    parse_mode=ParseMode.HTML,
                )
                return

            # Build ID → name/thumbnail lookup from search results
            id_name_map = {p["id"]: p["name"] for p in packages}
            id_thumb_map = {p["id"]: p.get("thumbnail", "") for p in packages}

            # ── Step 5: Fetch bot thumbnail once ──────────────────────────────────
            if THUMB_URL:
                try:
                    async with sess.get(
                        THUMB_URL,
                        timeout=aiohttp.ClientTimeout(total=15),
                        ssl=False,
                    ) as r:
                        if r.status == 200:
                            thumb_path = f"jrfadda_thumb_{int(time.time())}.jpg"
                            with open(thumb_path, "wb") as tf:
                                tf.write(await r.read())
                except Exception:
                    thumb_path = None

            # ── Step 6: Extract each batch ────────────────────────────────────────
            for pkg_id in pkg_ids:
                pkg_name = id_name_map.get(pkg_id, "")
                batch_thumbnail_url = id_thumb_map.get(pkg_id, "")
                await _extract_one(
                    bot, m, sess, pkg_id, pkg_name, user_id, thumb_path,
                    batch_thumbnail_url=batch_thumbnail_url,
                )

        except Exception as err:
            log.exception(f"[JRFAdda] process_jrfadda_pro: {err}")
            msg = f"<b>Error:</b>\n<code>{str(err)[:300]}</code>"
            try:
                await m.reply_text(msg, parse_mode=ParseMode.HTML)
            except Exception:
                pass

        finally:
            if thumb_path and os.path.exists(thumb_path):
                try:
                    os.remove(thumb_path)
                except Exception:
                    pass
