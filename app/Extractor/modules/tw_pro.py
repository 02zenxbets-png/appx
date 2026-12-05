import asyncio
import html
import logging
import re
from io import BytesIO
from typing import Any
from urllib.parse import urlencode

import aiohttp
from pyrogram import Client, filters
from pyrogram.enums import ParseMode
from pyrogram.types import Message

from Extractor.modules.next_topper_pro import (
    HEADERS,
    TIMEOUT,
    ListenerTimeout,
    _get_json,
    _select_batches,
)
from config import PREMIUM_LOGS

log = logging.getLogger(__name__)

TW_API = "https://studyapkmod-toperwis.vercel.app/api"
TW_REQUEST_LIMIT = 4
TW_COURSE_PAUSE_SECONDS = 2


def _api_data(payload: Any, endpoint: str) -> Any:
    if not isinstance(payload, dict):
        raise RuntimeError(f"TW Pro {endpoint} API returned an unexpected response")
    state = payload.get("state")
    if state is False or (
        isinstance(state, int) and not isinstance(state, bool) and state >= 400
    ):
        raise RuntimeError(f"TW Pro {endpoint} API returned an unsuccessful response")
    if "data" not in payload:
        raise RuntimeError(f"TW Pro {endpoint} API response has no data")
    return payload["data"]


def _normalize_courses(payload: Any) -> list[dict[str, str]]:
    data = _api_data(payload, "courses")
    if not isinstance(data, list):
        raise RuntimeError("TW Pro courses API returned an unexpected response")

    courses = []
    seen_ids: set[str] = set()
    for item in data:
        if not isinstance(item, dict):
            continue
        course_id = str(item.get("id") or "").strip()
        title = str(item.get("title") or "").strip()
        if not course_id or not title or course_id in seen_ids:
            continue
        seen_ids.add(course_id)
        courses.append(
            {
                "id": course_id,
                "title": title,
                "thumbnail": _http_url(item.get("banner")),
            }
        )
    return courses


def _format_course_list(courses: list[dict[str, str]]) -> list[str]:
    lines = ["TW Pro", "", "COURSE ID ➤ COURSE NAME", ""]
    lines.extend(
        f"{course['id']} - {course['title']}" for course in courses
    )
    lines.extend(
        [
            "",
            "Sab courses ke liye `all` bhejein.",
            "",
            "ALL COURSE IDS (comma-separated):",
            ",".join(course["id"] for course in courses),
        ]
    )
    return lines


async def _fetch_json(
    session: aiohttp.ClientSession,
    semaphore: asyncio.Semaphore,
    path: str,
) -> Any:
    return await _get_json(session, semaphore, f"{TW_API}{path}")


async def _fetch_courses(
    session: aiohttp.ClientSession,
    semaphore: asyncio.Semaphore,
) -> list[dict[str, str]]:
    return _normalize_courses(
        await _fetch_json(session, semaphore, "/courses")
    )


async def _fetch_topics(
    session: aiohttp.ClientSession,
    semaphore: asyncio.Semaphore,
    course_id: str,
) -> list[dict[str, Any]]:
    query = urlencode({"courseId": course_id})
    payload = await _fetch_json(
        session, semaphore, f"/topic-and-section?{query}"
    )
    data = _api_data(payload, "topics")
    topics = data.get("topics") if isinstance(data, dict) else None
    if not isinstance(topics, list):
        raise RuntimeError("TW Pro topics API returned an unexpected response")
    return [topic for topic in topics if isinstance(topic, dict)]


async def _fetch_topic_classes(
    session: aiohttp.ClientSession,
    semaphore: asyncio.Semaphore,
    course_id: str,
    topic: dict[str, Any],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    topic_id = str(topic.get("topicId") or "").strip()
    if not topic_id:
        raise RuntimeError("TW Pro topic is missing its ID")
    query = urlencode({"courseId": course_id})
    payload = await _fetch_json(
        session,
        semaphore,
        f"/topics/{topic_id}/classes?{query}",
    )
    data = _api_data(payload, "classes")
    classes = data.get("classes") if isinstance(data, dict) else None
    if not isinstance(classes, list):
        raise RuntimeError(
            f"TW Pro classes API returned invalid data for topic {topic_id}"
        )
    return topic, [item for item in classes if isinstance(item, dict)]


def _http_url(value: Any) -> str:
    url = str(value or "").strip()
    return url if url.startswith(("http://", "https://")) else ""


def _first_http_url(*values: Any) -> str:
    for value in values:
        url = _http_url(value)
        if url:
            return url
    return ""


def _class_subtopic_name(class_item: dict[str, Any]) -> str:
    subtopic = class_item.get("subTopic")
    if isinstance(subtopic, dict):
        return str(subtopic.get("subTopicName") or "").strip()
    return str(subtopic or "").strip()


def _append_course_thumbnail(lines: list[str], thumbnail_url: str) -> list[str]:
    output_lines = list(lines)
    if thumbnail_url:
        output_lines.append(f"batch thumbnail: {thumbnail_url}")
    return output_lines


def _pdf_label(pdf: dict[str, Any]) -> str:
    text = f"{pdf.get('title') or ''} {pdf.get('description') or ''}".lower()
    is_handwriting = re.search(
        r"\bhand[\s_-]*written\b|\bhandwriting\b", text
    )
    return "Handwriting Notes" if is_handwriting else "Class Notes"


async def _extract_course_lines(
    session: aiohttp.ClientSession,
    semaphore: asyncio.Semaphore,
    course_id: str,
) -> tuple[list[str], int, int, int]:
    topics = await _fetch_topics(session, semaphore, course_id)
    if not topics:
        return [], 0, 0, 0

    topic_results = await asyncio.gather(
        *(
            _fetch_topic_classes(session, semaphore, course_id, topic)
            for topic in topics
        ),
        return_exceptions=True,
    )
    failures = [
        result for result in topic_results if isinstance(result, Exception)
    ]
    if failures:
        details = "; ".join(str(error) for error in failures)
        raise RuntimeError(f"Could not fetch all TW Pro topics: {details}")

    lines = []
    lecture_count = 0
    class_note_count = 0
    handwriting_note_count = 0
    seen_pdf_urls: set[str] = set()

    for result in topic_results:
        topic, classes = result
        topic_name = str(topic.get("topicName") or "Topic").strip()
        for class_item in classes:
            class_title = str(class_item.get("title") or "Lecture").strip()
            subtopic_name = _class_subtopic_name(class_item) or "Subtopic"
            prefix = f"[{topic_name}] ({subtopic_name})"

            lecture_url = _first_http_url(
                class_item.get("class_link"), class_item.get("link")
            )
            if lecture_url:
                lines.append(
                    f"{prefix} {class_title} : {lecture_url}"
                )
                lecture_count += 1

            pdfs = class_item.get("classPdf")
            if not isinstance(pdfs, list):
                continue
            for pdf in pdfs:
                if not isinstance(pdf, dict):
                    continue
                pdf_url = _first_http_url(
                    pdf.get("uploadPdf"), pdf.get("link")
                )
                if not pdf_url or pdf_url in seen_pdf_urls:
                    continue
                seen_pdf_urls.add(pdf_url)
                pdf_title = str(
                    pdf.get("title") or pdf.get("description") or "PDF"
                ).strip()
                label = _pdf_label(pdf)
                lines.append(
                    f"{prefix} {label} - {pdf_title} : {pdf_url}"
                )
                if label == "Handwriting Notes":
                    handwriting_note_count += 1
                else:
                    class_note_count += 1

    return lines, lecture_count, class_note_count, handwriting_note_count


async def process_tw_pro(
    bot: Client,
    message: Message,
    user_id: int,
):
    connector = aiohttp.TCPConnector(limit=TW_REQUEST_LIMIT)
    semaphore = asyncio.Semaphore(TW_REQUEST_LIMIT)
    headers = {
        "Accept": "application/json",
        "User-Agent": HEADERS["User-Agent"],
        "Referer": "https://studyapkmod-toperwis.vercel.app/",
    }
    async with aiohttp.ClientSession(
        connector=connector, headers=headers, timeout=TIMEOUT
    ) as session:
        status = None
        try:
            status = await message.reply_text(
                "⏳ <b>TW Pro — courses fetch ho rahe hain...</b>",
                parse_mode=ParseMode.HTML,
            )
            courses = await _fetch_courses(session, semaphore)
            if not courses:
                await status.edit_text("❌ <b>Koi TW Pro course nahi mila.</b>")
                return

            course_file = BytesIO(
                "\n".join(_format_course_list(courses)).encode("utf-8")
            )
            course_file.name = "All TW Pro Courses.txt"
            await status.delete()
            await message.reply_document(
                document=course_file,
                file_name=course_file.name,
                caption="Course ID ya course number bhejein. Sab ke liye `all` bhejein.",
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

            selected = _select_batches(courses, selection)
            if not selected:
                await message.reply_text(
                    "❌ <b>Selection samajh nahi aayi.</b> Course ID, number, ya "
                    "<code>all</code> bhejein.",
                    parse_mode=ParseMode.HTML,
                )
                return

            for index, course in enumerate(selected, 1):
                course_id = course["id"]
                course_title = course["title"]
                status = await message.reply_text(
                    f"<b>Extracting TW Pro:</b> "
                    f"<i>{html.escape(course_title)} 📥</i>",
                    parse_mode=ParseMode.HTML,
                )
                try:
                    lines, lectures, class_notes, handwriting_notes = (
                        await _extract_course_lines(
                            session, semaphore, course_id
                        )
                    )
                    if not lines:
                        await message.reply_text(
                            f"⚠️ <b>Koi lecture ya notes link nahi mila:</b> "
                            f"<code>{html.escape(course_title)}</code>",
                            parse_mode=ParseMode.HTML,
                        )
                        continue

                    output_lines = _append_course_thumbnail(
                        lines, course.get("thumbnail", "")
                    )
                    output = BytesIO(
                        ("\n".join(output_lines) + "\n").encode("utf-8")
                    )
                    safe_title = re.sub(
                        r'[<>:"/\\|?*]', "_", course_title
                    ).strip()
                    filename = f"TW Pro - {safe_title or course_id}.txt"
                    output.name = filename
                    caption = (
                        f"<code>TW Pro - {html.escape(course_title)}</code>\n\n"
                        f"🎬 Lectures: {lectures} | "
                        f"📄 Class notes: {class_notes} | "
                        f"✍️ Handwriting notes: {handwriting_notes}"
                    )
                    await message.reply_document(
                        document=output,
                        file_name=filename,
                        caption=caption,
                        parse_mode=ParseMode.HTML,
                    )
                    try:
                        output.seek(0)
                        await bot.send_document(
                            chat_id=PREMIUM_LOGS,
                            document=output,
                            file_name=filename,
                            caption=caption,
                            parse_mode=ParseMode.HTML,
                        )
                    except Exception as error:
                        log.warning(
                            "Could not forward TW Pro course %s to premium logs: %s",
                            course_id,
                            error,
                        )
                except Exception as error:
                    log.exception(
                        "TW Pro course %s extraction failed", course_id
                    )
                    await message.reply_text(
                        f"❌ <b>{html.escape(course_title)} extract nahi hua:</b> "
                        f"<code>{html.escape(str(error))}</code>",
                        parse_mode=ParseMode.HTML,
                    )
                finally:
                    try:
                        await status.delete()
                    except Exception as error:
                        log.debug(
                            "Could not remove TW Pro status message: %s", error
                        )
                if index < len(selected):
                    await asyncio.sleep(TW_COURSE_PAUSE_SECONDS)

        except Exception as error:
            log.exception("TW Pro extraction failed")
            error_message = (
                f"❌ <b>TW Pro API error:</b> "
                f"<code>{html.escape(str(error))}</code>"
            )
            if status:
                try:
                    await status.edit_text(error_message, parse_mode=ParseMode.HTML)
                except Exception:
                    await message.reply_text(
                        error_message, parse_mode=ParseMode.HTML
                    )
            else:
                await message.reply_text(
                    error_message, parse_mode=ParseMode.HTML
                )
