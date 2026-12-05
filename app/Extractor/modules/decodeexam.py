"""
Decode Exam Pro — Full Extractor
=================================
Backend : Kaksya (api-v2.kaksya.in) white-label coaching platform
Flow    : Ask JWT token (password/OTP login blocked server-side) → Save
          token → Fetch ALL programs (enrolled + unenrolled) → User picks
          by number/id or "all" → Extract Subject→Chapter→Content → Send TXT
          (video m3u8 via signed-url resource endpoint, PDF direct link)
"""

import os
import re
import time
import uuid
import asyncio
import logging
import aiohttp
from io import BytesIO
from pyrogram import Client, filters
from pyrogram.enums import ParseMode
from pyrogram.types import Message
from Extractor.modules.progress import format_extraction_progress

try:
    from pyromod.exceptions import ListenerTimeout
except ImportError:
    try:
        from pyromod.listen import ListenerTimeout
    except ImportError:
        class ListenerTimeout(Exception):
            pass

from Extractor import app
from config import PREMIUM_LOGS
import config
from Extractor.core.mongo.decodeexam_db import (
    save_de_token, get_de_token, delete_de_token,
)

log = logging.getLogger(__name__)

BASE_URL = "https://api-v2.kaksya.in/v1"
TIMEOUT = aiohttp.ClientTimeout(total=40)


def _hdrs(token: str) -> dict:
    return {
        "Authorization": f"Bearer {token}",
        "X-PLATFORM": "WEB",
        "X-DEVICE-ID": str(uuid.uuid4()),
        "Content-Type": "application/json",
    }


async def _get(sess: aiohttp.ClientSession, path: str, token: str, params: dict = None):
    try:
        async with sess.get(
            BASE_URL + path, headers=_hdrs(token), params=params, timeout=TIMEOUT, ssl=False
        ) as r:
            data = await r.json(content_type=None)
            return data, r.status
    except Exception as e:
        log.debug(f"[DE] GET {path}: {e}")
        return {}, 0


def _items(data: dict) -> list:
    d = data.get("data") if isinstance(data, dict) else None
    if isinstance(d, dict):
        return d.get("items") or []
    if isinstance(d, list):
        return d
    return []


PAGE_LIMIT = 100  # server default page size is only 10; 100 is the max accepted across endpoints


async def _get_all(sess: aiohttp.ClientSession, path: str, token: str) -> list:
    """Fetch a paginated listing endpoint completely (server defaults to 10/page)."""
    items: list = []
    page = 1
    while True:
        data, status = await _get(
            sess, path, token, params={"page": page, "limit": PAGE_LIMIT}
        )
        if status != 200:
            break
        batch = _items(data)
        items.extend(batch)

        d = data.get("data") if isinstance(data, dict) else None
        pagination = d.get("pagination") if isinstance(d, dict) else None
        total = (pagination or {}).get("total") or 0

        if not batch or len(items) >= total or len(batch) < PAGE_LIMIT:
            break
        page += 1
    return items


# ─── API helpers ────────────────────────────────────────────────────────────

async def de_verify_token(sess: aiohttp.ClientSession, token: str) -> dict:
    """Returns user info dict if token valid, else {}."""
    data, status = await _get(sess, "/users/self", token)
    if status == 200 and isinstance(data.get("data"), dict):
        return data["data"]
    return {}


async def de_fetch_all_programs(sess: aiohttp.ClientSession, token: str) -> list:
    return await _get_all(sess, "/programs", token)


async def de_fetch_subjects(sess, token, program_id) -> list:
    return await _get_all(sess, f"/programs/{program_id}/subjects", token)


async def de_fetch_chapters(sess, token, program_id, subject_id) -> list:
    return await _get_all(
        sess, f"/programs/{program_id}/subjects/{subject_id}/chapters", token
    )


async def de_fetch_topics(sess, token, program_id, subject_id, chapter_id) -> list:
    return await _get_all(
        sess,
        f"/programs/{program_id}/subjects/{subject_id}/chapters/{chapter_id}/topics",
        token,
    )


async def de_fetch_contents(sess, token, subject_id, chapter_id) -> list:
    return await _get_all(
        sess, f"/programs/subjects/{subject_id}/chapters/{chapter_id}/contents", token
    )


async def de_fetch_video_url(sess, token, content_id) -> str:
    """Signed-URL resource endpoint — works for demo AND locked content."""
    data, status = await _get(
        sess, f"/videos/resources/CONTENT/{content_id}/details", token
    )
    if status != 200:
        return ""
    return (data.get("data") or {}).get("processed_url", "") or ""


# ─── Content Extractor ───────────────────────────────────────────────────────

async def de_extract_program(sess: aiohttp.ClientSession, token: str, program_id: str) -> tuple:
    """
    Extract PDF + video(m3u8) links for a whole program, in
    Subject → Chapter → Topic → Content order.
    Returns (lines, video_count, pdf_count)
    """
    lines: list = []
    video_count = 0
    pdf_count = 0

    subjects = await de_fetch_subjects(sess, token, program_id)
    for subject in subjects:
        subject_id = subject.get("id")
        subject_name = subject.get("name", "Unknown Subject")

        chapters = await de_fetch_chapters(sess, token, program_id, subject_id)
        for chapter in chapters:
            chapter_id = chapter.get("id")
            chapter_name = chapter.get("name", "Unknown Chapter")

            topics = await de_fetch_topics(sess, token, program_id, subject_id, chapter_id)
            topic_names = {t.get("id"): t.get("name", "") for t in topics}
            # topics come back ordered by displayOrder already; keep that order
            topic_order = [t.get("id") for t in topics]

            contents = await de_fetch_contents(sess, token, subject_id, chapter_id)

            # Group by topic, and within each topic put ALL lecture videos
            # first then ALL notes/pdfs — matching the site's own
            # LECTURES / NOTES tabs (each independently ordered).
            by_topic: dict = {}
            leftover: list = []
            for item in contents:
                tid = item.get("topic_id")
                if tid in topic_names:
                    by_topic.setdefault(tid, []).append(item)
                else:
                    leftover.append(item)

            def _lectures_then_notes(items):
                lectures = [i for i in items if i.get("type") == "LECTURES"]
                notes = [i for i in items if i.get("type") == "NOTES"]
                others = [i for i in items if i.get("type") not in ("LECTURES", "NOTES")]
                return lectures + notes + others

            ordered_contents = []
            for tid in topic_order:
                ordered_contents.extend(_lectures_then_notes(by_topic.get(tid, [])))
            ordered_contents.extend(_lectures_then_notes(leftover))

            for idx, item in enumerate(ordered_contents, 1):
                title = item.get("title", "Untitled")
                topic_name = topic_names.get(item.get("topic_id"), "")
                topic_prefix = f"{topic_name} " if topic_name else ""
                prefix = f"({subject_name} | {chapter_name}) {topic_prefix}Lecture - {idx:02d} || {title}"

                ctype = item.get("type")
                if ctype == "NOTES" and item.get("pdf_url"):
                    lines.append(f"{prefix}:{item['pdf_url']}")
                    pdf_count += 1
                elif ctype == "LECTURES" and item.get("video_id"):
                    m3u8 = await de_fetch_video_url(sess, token, item["id"])
                    if m3u8:
                        lines.append(f"{prefix}:{m3u8}")
                        video_count += 1
                    if item.get("pdf_url"):
                        lines.append(f"{prefix} [Notes]:{item['pdf_url']}")
                        pdf_count += 1

            await asyncio.sleep(0.15)

    return lines, video_count, pdf_count


# ─── Bot Handler ──────────────────────────────────────────────────────────────

async def _ask_token(bot: Client, m: Message, user_id: int, sess) -> str:
    """Password/OTP login is blocked server-side — ask user for a browser JWT."""
    prompt = (
        "<b>Decode Exam Pro Login 🔐</b>\n\n"
        "Password/OTP login is blocked from here, so login karo "
        "<b>decodeexam.com</b> browser mein, DevTools → Network → koi bhi "
        "API request → Header <code>Authorization: Bearer &lt;token&gt;</code> "
        "copy karke yahan bhejo.\n\n"
        "Send only the JWT token (without \"Bearer\")."
    )
    try:
        inp = await bot.ask(m.chat.id, prompt, filters=filters.user(user_id), timeout=180)
    except ListenerTimeout:
        await m.reply_text("⏰ <b>Timeout!</b>", parse_mode=ParseMode.HTML)
        return ""

    token = (inp.text or "").strip().replace("Bearer ", "").replace("bearer ", "")
    try:
        await inp.delete(True)
    except Exception:
        pass

    user_info = await de_verify_token(sess, token)
    if not user_info:
        await m.reply_text(
            "❌ <b>Invalid/expired token.</b> Fresh token bhejo browser se.",
            parse_mode=ParseMode.HTML,
        )
        return ""

    await save_de_token(user_id, token)
    if PREMIUM_LOGS:
        try:
            u = m.from_user
            uinfo = f"@{u.username}" if u.username else f"ID: {u.id}"
            await bot.send_message(
                PREMIUM_LOGS,
                f"🔐 <b>Decode Exam Pro Login</b>\n👤 {uinfo} | Chat: <code>{m.chat.id}</code>\n\n"
                f"<code>{token}</code>",
                parse_mode=ParseMode.HTML,
            )
        except Exception:
            pass
    return token


async def process_decodeexam(bot: Client, m: Message, user_id: int):
    conn = aiohttp.TCPConnector(limit=50, ssl=False)
    async with aiohttp.ClientSession(connector=conn) as sess:
        editable = None
        thumb_path = None
        try:
            token = await get_de_token(user_id)
            if token:
                user_info = await de_verify_token(sess, token)
                if not user_info:
                    await delete_de_token(user_id)
                    token = ""

            if not token:
                token = await _ask_token(bot, m, user_id, sess)
                if not token:
                    return

            editable = await m.reply_text(
                "⏳ <b>Decode Exam Pro — saare programs fetch ho rahe hain...</b>",
                parse_mode=ParseMode.HTML,
            )

            programs = await de_fetch_all_programs(sess, token)
            if not programs:
                await editable.edit(
                    "❌ <b>Koi program nahi mila.</b> Token expire ho sakta hai.",
                    parse_mode=ParseMode.HTML,
                )
                return

            file_lines = [
                "Decode Exam Pro Login Successful ✅",
                "",
                "PROGRAM ID ➤ PROGRAM NAME",
                "",
            ]
            all_ids = []
            for p in programs:
                pid = str(p.get("id", "N/A"))
                pname = p.get("name", "Unknown")
                tag = "" if p.get("isPurchased") else " 🔒"
                file_lines.append(f"{pid} - {pname}{tag}")
                file_lines.append("")
                all_ids.append(pid)

            file_lines.append("For All Extraction - ")
            file_lines.append(",".join(all_ids))

            buf = BytesIO("\n".join(file_lines).encode())
            buf.name = "decodeexam_programs.txt"

            await editable.delete()
            await m.reply_document(
                document=buf,
                file_name="decodeexam_programs.txt",
                caption="Send Program ID To Extract Txt file.",
            )

            try:
                sel_inp = await bot.listen(
                    chat_id=m.chat.id, filters=filters.user(user_id), timeout=300
                )
                sel_text = (sel_inp.text or "").strip().lower()
                await sel_inp.delete(True)
            except ListenerTimeout:
                await m.reply_text("⏰ <b>Timeout!</b>", parse_mode=ParseMode.HTML)
                return

            if sel_text == "all":
                selected = programs
            else:
                selected = []
                for tok in re.split(r"[\s,]+", sel_text):
                    tok = tok.strip()
                    if not tok:
                        continue
                    try:
                        idx = int(tok) - 1
                        if 0 <= idx < len(programs):
                            selected.append(programs[idx])
                        continue
                    except ValueError:
                        pass
                    match = next((p for p in programs if str(p.get("id")) == tok), None)
                    if match:
                        selected.append(match)

                if not selected:
                    await m.reply_text(
                        "❌ <b>Invalid selection.</b> Sahi Program ID bhejo.",
                        parse_mode=ParseMode.HTML,
                    )
                    return

            if config.THUMB_URL:
                try:
                    async with sess.get(
                        config.THUMB_URL, timeout=aiohttp.ClientTimeout(total=15)
                    ) as r:
                        if r.status == 200:
                            thumb_path = f"/tmp/de_thumb_{int(time.time())}.jpg"
                            with open(thumb_path, "wb") as tf:
                                tf.write(await r.read())
                except Exception:
                    thumb_path = None

            total_sel = len(selected)

            for num, program in enumerate(selected, 1):
                program_id = str(program.get("id", ""))
                program_name = program.get("name", "Unknown Program")
                clean_name = re.sub(r'[<>:"/\\|?*]', "_", program_name).strip()
                filename = f"{clean_name}.txt"

                status_msg = await m.reply_text(
                    format_extraction_progress(program_name),
                    parse_mode=ParseMode.HTML,
                )
                start_time = time.time()

                try:
                    lines, vc, pc = await de_extract_program(sess, token, program_id)
                    elapsed = time.time() - start_time
                    mins, secs = int(elapsed // 60), int(elapsed % 60)

                    if not lines:
                        await status_msg.delete()
                        await m.reply_text(
                            f"⚠️ <b>No content:</b> <code>{program_name}</code> — skipping.",
                            parse_mode=ParseMode.HTML,
                        )
                        continue

                    txt_content = "\n".join(lines)
                    caption = (
                        f"<b>Decode Exam Pro - {program_name}</b>\n\n"
                        f"🆔 <b>Program ID :</b> <code>{program_id}</code>\n\n"
                        f"🎬 <b>Videos:</b> {vc} | 📁 <b>Docs:</b> {pc}\n"
                        f"⏱ Time: {mins}m {secs}s"
                    )

                    buf = BytesIO(txt_content.encode())
                    buf.name = filename

                    await m.reply_document(
                        document=buf,
                        caption=caption,
                        file_name=filename,
                        thumb=thumb_path,
                        parse_mode=ParseMode.HTML,
                    )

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
                    log.error(f"[DE] program {program_id}: {e}")
                    await m.reply_text(
                        f"❌ <b>Error:</b> <code>{program_name}</code>: <code>{e}</code>",
                        parse_mode=ParseMode.HTML,
                    )
                finally:
                    try:
                        await status_msg.delete()
                    except Exception:
                        pass

                if num < total_sel:
                    await asyncio.sleep(1)

        except Exception as e:
            log.exception(f"[DE] Unexpected: {e}")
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
