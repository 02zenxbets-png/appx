import asyncio
import html
import json
import logging
import re
from io import BytesIO
from typing import Any

import aiohttp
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

from config import PREMIUM_LOGS
from Extractor.modules.pw_format import format_content_line

log = logging.getLogger(__name__)

BATCHES_URL = "https://studyapkmod-eduteria.vercel.app/eduteria/batches"
SUBJECTS_URL = "https://et.lrnt.ccwu.cc/api/course/subjects"
TOPICS_URL = "https://et.lrnt.ccwu.cc/api/course/topics"
LECTURES_URL = "https://et.lrnt.ccwu.cc/api/course/lectures"
VIDEO_URL = "https://api.learn-topper.workers.dev/api/video/edu"
REQUEST_LIMIT = 5
TIMEOUT = aiohttp.ClientTimeout(total=25, connect=10, sock_read=20)


async def _get_json(
    session: aiohttp.ClientSession,
    semaphore: asyncio.Semaphore,
    url: str,
    params: dict[str, str] | None = None,
) -> Any:
    async with semaphore:
        async with session.get(url, params=params) as response:
            if response.status != 200:
                body = " ".join((await response.text(errors="replace")).split())
                details = f": {body[:300]}" if body else ""
                raise RuntimeError(
                    f"API returned HTTP {response.status}: {url}{details}"
                )
            try:
                payload = await response.json(content_type=None)
            except (
                aiohttp.ContentTypeError,
                json.JSONDecodeError,
                UnicodeDecodeError,
            ) as error:
                raise RuntimeError(f"API returned invalid JSON: {url}") from error

    if not isinstance(payload, dict) or payload.get("success") is False:
        raise RuntimeError(f"API returned an unsuccessful response: {url}")
    return payload


def _data_rows(payload: Any, endpoint: str) -> list[dict[str, Any]]:
    rows = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        raise RuntimeError(f"{endpoint} API returned an unexpected data list")
    return [row for row in rows if isinstance(row, dict)]


def _normalize_courses(payload: Any) -> list[dict[str, str]]:
    rows = payload.get("batches") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        raise RuntimeError("Batches API returned an unexpected batch list")
    courses: list[dict[str, str]] = []
    seen_ids: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        course_id = str(row.get("id") or "").strip()
        name = str(row.get("title") or "").strip()
        if course_id and name and course_id not in seen_ids:
            courses.append({"id": course_id, "title": name})
            seen_ids.add(course_id)
    return courses


def _select_courses(
    courses: list[dict[str, str]], selection: str
) -> list[dict[str, str]]:
    if selection.strip().lower() == "all":
        return courses

    by_id = {course["id"]: course for course in courses}
    selected: list[dict[str, str]] = []
    seen_ids: set[str] = set()
    for token in re.split(r"[\s,]+", selection.strip()):
        if not token:
            continue
        course = by_id.get(token)
        if course is None:
            try:
                index = int(token) - 1
            except ValueError:
                continue
            if 0 <= index < len(courses):
                course = courses[index]
        if course and course["id"] not in seen_ids:
            selected.append(course)
            seen_ids.add(course["id"])
    return selected


async def _course_links(
    session: aiohttp.ClientSession,
    semaphore: asyncio.Semaphore,
    course_id: str,
) -> tuple[list[str], int]:
    subjects_payload = await _get_json(
        session, semaphore, SUBJECTS_URL, {"courseId": course_id}
    )
    subjects = _data_rows(subjects_payload, "Subjects")
    lines: list[str] = []
    skipped = 0

    for subject in subjects:
        subject_id = str(subject.get("id") or "").strip()
        subject_name = str(subject.get("name") or "Subject").strip()
        if not subject_id:
            skipped += 1
            continue

        try:
            topics_payload = await _get_json(
                session,
                semaphore,
                TOPICS_URL,
                {"courseId": course_id, "subjectId": subject_id},
            )
            topics = _data_rows(topics_payload, "Topics")
        except Exception:
            log.exception(
                "Could not fetch topics for course %s subject %s",
                course_id,
                subject_id,
            )
            skipped += 1
            continue

        for topic in topics:
            topic_id = str(topic.get("id") or "").strip()
            topic_name = str(topic.get("name") or "Chapter").strip()
            if not topic_id:
                skipped += 1
                continue
            try:
                lectures_payload = await _get_json(
                    session,
                    semaphore,
                    LECTURES_URL,
                    {
                        "courseId": course_id,
                        "topicId": topic_id,
                        "subjectId": subject_id,
                    },
                )
                lectures = _data_rows(lectures_payload, "Lectures")
            except Exception:
                log.exception(
                    "Could not fetch lectures for course %s topic %s",
                    course_id,
                    topic_id,
                )
                skipped += 1
                continue

            for lecture in lectures:
                vdc_id = str(lecture.get("vdcId") or "").strip()
                title = str(lecture.get("name") or "Untitled lecture").strip()
                if not vdc_id:
                    skipped += 1
                    continue
                try:
                    video_payload = await _get_json(
                        session, semaphore, VIDEO_URL, {"id": vdc_id}
                    )
                    video_url = str(video_payload.get("url") or "").strip()
                    if not video_url.startswith(("https://", "http://")):
                        raise RuntimeError("Video API returned no valid URL")
                    lines.append(
                        format_content_line(
                            subject_name, topic_name, title, video_url
                        )
                    )
                except Exception:
                    log.exception(
                        "Could not resolve lecture %s for course %s",
                        vdc_id,
                        course_id,
                    )
                    skipped += 1

    return lines, skipped


def _safe_filename(value: str) -> str:
    return re.sub(r'[<>:"/\\|?*]', "_", value).strip() or "Eduteria Pro"


async def process_eduteria_pro_next_topper(
    bot: Client,
    message: Message,
    user_id: int,
) -> None:
    connector = aiohttp.TCPConnector(limit=REQUEST_LIMIT)
    semaphore = asyncio.Semaphore(REQUEST_LIMIT)
    async with aiohttp.ClientSession(
        connector=connector, timeout=TIMEOUT
    ) as session:
        editable = await message.reply_text(
            "⏳ <b>Eduteria Pro — batches fetch ho rahi hain...</b>",
            parse_mode=ParseMode.HTML,
        )
        try:
            courses = _normalize_courses(
                await _get_json(session, semaphore, BATCHES_URL)
            )
            if not courses:
                await editable.edit(
                    "❌ <b>Koi Eduteria Pro batch nahi mila.</b>",
                    parse_mode=ParseMode.HTML,
                )
                return

            batch_lines = ["Eduteria Pro", "", "BATCH ID ➤ BATCH NAME", ""]
            for course in courses:
                batch_lines.extend(
                    [f"{course['id']} - {course['title']}", ""]
                )
            batch_lines.extend(
                [
                    "For All Extraction -",
                    ",".join(course["id"] for course in courses),
                ]
            )
            batch_file = BytesIO("\n".join(batch_lines).encode("utf-8"))
            batch_file.name = "All Eduteria Pro Batches.txt"

            await editable.delete()
            await message.reply_document(
                document=batch_file,
                file_name=batch_file.name,
                caption="Batch ID ya batch number bhejein. Sab ke liye `all` bhejein.",
            )
            try:
                selection_message = await bot.listen(
                    chat_id=message.chat.id,
                    filters=filters.user(user_id),
                    timeout=300,
                )
                selection = (selection_message.text or "").strip()
                await selection_message.delete(True)
            except ListenerTimeout:
                await message.reply_text("⏰ <b>Selection timeout ho gaya.</b>")
                return

            selected = _select_courses(courses, selection)
            if not selected:
                await message.reply_text(
                    "❌ <b>Selection samajh nahi aayi.</b> Batch ID, number, ya "
                    "<code>all</code> bhejein.",
                    parse_mode=ParseMode.HTML,
                )
                return

            for index, course in enumerate(selected, 1):
                course_id = course["id"]
                title = course["title"]
                status_message = await message.reply_text(
                    f"<b>Extracting From:</b> <i>{html.escape(title)} 📥</i>",
                    parse_mode=ParseMode.HTML,
                )
                try:
                    lines, skipped = await _course_links(
                        session, semaphore, course_id
                    )
                    if not lines:
                        await message.reply_text(
                            f"⚠️ <b>No video links found:</b> "
                            f"<code>{html.escape(title)}</code>"
                            + (f"\nSkipped items: {skipped}" if skipped else ""),
                            parse_mode=ParseMode.HTML,
                        )
                        continue

                    output = BytesIO("\n".join(lines).encode("utf-8"))
                    output_name = f"Eduteria Pro - {_safe_filename(title)}.txt"
                    output.name = output_name
                    caption = (
                        f"<code>Eduteria Pro - {html.escape(title)}</code>\n\n"
                        f"🆔 Batch ID: <code>{html.escape(course_id)}</code>\n\n"
                        f"🎬 Videos: {len(lines)}"
                        + (
                            f"\n⚠️ Skipped items without a usable video URL: {skipped}"
                            if skipped
                            else ""
                        )
                    )
                    await message.reply_document(
                        document=output,
                        file_name=output_name,
                        caption=caption,
                        parse_mode=ParseMode.HTML,
                    )
                    try:
                        output.seek(0)
                        await bot.send_document(
                            chat_id=PREMIUM_LOGS,
                            document=output,
                            file_name=output_name,
                            caption=caption,
                            parse_mode=ParseMode.HTML,
                        )
                    except Exception:
                        log.exception(
                            "Could not forward Eduteria Pro batch %s to premium logs",
                            course_id,
                        )
                except Exception as error:
                    log.exception("Eduteria Pro batch %s extraction failed", course_id)
                    await message.reply_text(
                        f"❌ <b>{html.escape(title)} extract nahi hua:</b> "
                        f"<code>{html.escape(str(error))}</code>",
                        parse_mode=ParseMode.HTML,
                    )
                finally:
                    try:
                        await status_message.delete()
                    except Exception:
                        log.debug("Could not remove Eduteria Pro status message")
                if index < len(selected):
                    await asyncio.sleep(1)
        except Exception as error:
            log.exception("Eduteria Pro extraction failed")
            error_message = (
                "❌ <b>Eduteria Pro API error:</b> "
                f"<code>{html.escape(str(error))}</code>"
            )
            try:
                await editable.edit(error_message, parse_mode=ParseMode.HTML)
            except Exception:
                await message.reply_text(error_message, parse_mode=ParseMode.HTML)
