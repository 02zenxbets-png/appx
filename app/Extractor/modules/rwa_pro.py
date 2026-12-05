import asyncio
import html
import json
import logging
import re
from io import BytesIO
from typing import Any
from urllib.parse import urlsplit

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
from Extractor.modules.pw_format import format_content_line
from Extractor.modules.progress import format_extraction_progress, ProgressReporter
from config import PREMIUM_LOGS

log = logging.getLogger(__name__)

RWA_BATCHES_URL = "https://asmultiverse.website/rwax/batches.json"
RWA_API_URL = "https://asmultiverse.website/rwa.php"
RWA_REQUEST_LIMIT = 3


def _normalize_rwa_batches(payload: Any) -> list[dict[str, str]]:
    if not isinstance(payload, dict) or not isinstance(payload.get("new"), list):
        raise RuntimeError("RWA batch API returned an unexpected response")

    batches: list[dict[str, str]] = []
    seen_ids: set[str] = set()
    for item in payload["new"]:
        if not isinstance(item, dict):
            continue
        batch_id = str(item.get("id") or "").strip()
        title = str(item.get("title") or "").strip()
        if not batch_id or not title or batch_id in seen_ids:
            continue
        seen_ids.add(batch_id)
        batches.append(
            {
                "id": batch_id,
                "title": title,
                "thumbnail": str(item.get("thumbnail") or "").strip(),
            }
        )
    return batches


def _format_rwa_batch_list(batches: list[dict[str, str]]) -> list[str]:
    lines = ["RWA Pro", "", "BATCH ID ➤ BATCH NAME", ""]
    lines.extend(f"{batch['id']} - {batch['title']}" for batch in batches)
    lines.extend(
        [
            "",
            "Ek ya zyada Batch ID bhejein. Sab ke liye `all` bhejein.",
            "",
            "ALL BATCH IDS (comma-separated):",
            ",".join(batch["id"] for batch in batches),
        ]
    )
    return lines


def _append_batch_thumbnails(
    lines: list[str], batches: list[dict[str, str]]
) -> list[str]:
    output = list(lines)
    output.extend(
        f"batch thumbnail: {batch['thumbnail']}"
        for batch in batches
        if batch.get("thumbnail")
    )
    return output


def _build_rwa_caption(
    selected: list[dict[str, str]],
    video_count: int,
    pdf_count: int,
) -> str:
    batch_title = selected[0]["title"] if len(selected) == 1 else "Multiple Batches"
    batch_ids = ",".join(batch["id"] for batch in selected)
    thumbnail_url = selected[0].get("thumbnail", "") if len(selected) == 1 else ""
    image_link = (
        f' | <a href="{html.escape(thumbnail_url, quote=True)}">🖼</a>'
        if thumbnail_url.startswith(("http://", "https://"))
        else ""
    )
    return (
        f"<code>RWA Pro - {html.escape(batch_title)}</code>\n\n"
        f"🆔 Batch ID : <code>{html.escape(batch_ids)}</code>\n\n"
        f"💫 Started : <code>N/A</code>\n\n"
        f"🎬 Videos: {video_count} | 📁 Docs: {pdf_count}{image_link}"
    )


def _rwa_output_filename(selected: list[dict[str, str]]) -> str:
    batch_title = (
        selected[0]["title"] if len(selected) == 1 else "Multiple Batches"
    )
    safe_title = re.sub(r'[<>:"/\\|?*]', "_", batch_title).strip()
    return f"RWA - {safe_title or 'Batch'}.txt"


def _parse_token(value: str) -> str:
    token = value.strip()
    token_match = re.match(r"^token\s*=\s*(.*)$", token, re.IGNORECASE | re.DOTALL)
    if token_match:
        token = token_match.group(1).strip()
    if len(token) < 20:
        raise ValueError("Invalid token. Raw token ya token=VALUE bhejein.")
    return token


def _response_items(payload: Any, item_name: str) -> list[Any]:
    if isinstance(payload, list):
        return payload
    if not isinstance(payload, dict):
        raise RuntimeError(f"RWA {item_name} API returned an unexpected response")
    if payload.get("success") is False:
        raise RuntimeError(f"RWA {item_name} API rejected the request")

    collection_keys = (item_name, "data", "result")
    for key in collection_keys:
        value = payload.get(key)
        if isinstance(value, list):
            return value
        if isinstance(value, dict):
            for nested_key in collection_keys:
                nested_value = value.get(nested_key)
                if isinstance(nested_value, list):
                    return nested_value
    raise RuntimeError(
        f"RWA {item_name} API response did not contain a {item_name} list"
    )


def _subject_items(payload: Any) -> list[Any]:
    return _response_items(payload, "subjects")


def _item_id(item: Any, keys: tuple[str, ...]) -> str:
    if not isinstance(item, dict):
        return ""
    for key in keys:
        value = item.get(key)
        if isinstance(value, dict):
            value = value.get("id") or value.get("_id")
        if value is not None and str(value).strip():
            return str(value).strip()
    return ""


def _item_name(item: Any, keys: tuple[str, ...], fallback: str) -> str:
    if isinstance(item, dict):
        for key in keys:
            value = item.get(key)
            if value:
                return str(value).strip()
    return fallback


def _format_video_lines(
    video: dict[str, Any],
    subject_name: str,
    topic_name: str,
    course_id: str,
) -> list[str]:
    title = _item_name(
        video,
        ("Class", "class", "Title", "name", "title", "video_name", "videoName"),
        "Video",
    )
    video_id = _item_id(
        video,
        (
            "Lectureid",
            "lectureid",
            "lecture_id",
            "lectureId",
            "video_id",
            "videoId",
            "id",
            "_id",
        ),
    )
    lines: list[str] = []
    if video_id:
        video_url = _video_query(course_id, video_id)
        lines.append(
            format_content_line(subject_name, topic_name, title, video_url)
        )
    pdf_url = _select_video_pdf(video)
    if pdf_url and video_id:
        pdf_url = _content_query("pdf", course_id, video_id)
        lines.append(format_content_line(subject_name, topic_name, title, pdf_url))
    return lines


def _select_video_pdf(video: dict[str, Any]) -> str:
    for key in ("pdf_link2", "pdf_link"):
        pdf_url = str(video.get(key) or "").strip()
        if not pdf_url.startswith(("http://", "https://")):
            continue
        try:
            if urlsplit(pdf_url).path.lower().endswith(".pdf"):
                return pdf_url
        except ValueError:
            continue
    return ""


def _video_query(course_id: str, video_id: str) -> str:
    return _content_query("video", course_id, video_id)


def _content_query(content_type: str, course_id: str, video_id: str) -> str:
    return (
        f"https://karvabhaiya.com/{content_type}/"
        f"courseid={course_id}&videoid={video_id}"
    )


async def _fetch_rwa_batches(
    session: aiohttp.ClientSession,
    semaphore: asyncio.Semaphore,
) -> list[dict[str, str]]:
    payload = await _get_json(session, semaphore, RWA_BATCHES_URL)
    batches = _normalize_rwa_batches(payload)
    if not batches:
        raise RuntimeError("RWA batch API returned no usable batches")
    return batches


async def _fetch_subjects(
    session: aiohttp.ClientSession,
    semaphore: asyncio.Semaphore,
    course_id: str,
    token: str,
) -> list[Any]:
    try:
        async with semaphore:
            async with session.get(
                RWA_API_URL,
                params={
                    "action": "subjects",
                    "courseid": course_id,
                    "token": token,
                },
            ) as response:
                if response.status != 200:
                    raise RuntimeError(
                        f"RWA subjects API returned HTTP {response.status}"
                    )
                try:
                    payload = await response.json(content_type=None)
                except (aiohttp.ContentTypeError, json.JSONDecodeError) as error:
                    raise RuntimeError(
                        "RWA subjects API returned invalid JSON"
                    ) from error
    except (aiohttp.ClientError, asyncio.TimeoutError):
        raise RuntimeError("Could not reach the RWA subjects API") from None
    return _subject_items(payload)


async def _fetch_topics(
    session: aiohttp.ClientSession,
    semaphore: asyncio.Semaphore,
    course_id: str,
    subject_id: str,
    token: str,
) -> list[Any]:
    try:
        async with semaphore:
            async with session.get(
                RWA_API_URL,
                params={
                    "action": "topics",
                    "courseid": course_id,
                    "subjectid": subject_id,
                    "token": token,
                },
            ) as response:
                if response.status != 200:
                    raise RuntimeError(
                        f"RWA topics API returned HTTP {response.status}"
                    )
                try:
                    payload = await response.json(content_type=None)
                except (aiohttp.ContentTypeError, json.JSONDecodeError) as error:
                    raise RuntimeError(
                        "RWA topics API returned invalid JSON"
                    ) from error
    except (aiohttp.ClientError, asyncio.TimeoutError):
        raise RuntimeError("Could not reach the RWA topics API") from None
    return _response_items(payload, "topics")


async def _fetch_concepts(
    session: aiohttp.ClientSession,
    semaphore: asyncio.Semaphore,
    course_id: str,
    subject_id: str,
    topic_id: str,
    token: str,
) -> list[Any]:
    try:
        async with semaphore:
            async with session.get(
                RWA_API_URL,
                params={
                    "action": "concepts",
                    "courseid": course_id,
                    "subjectid": subject_id,
                    "topicid": topic_id,
                    "token": token,
                },
            ) as response:
                if response.status != 200:
                    raise RuntimeError(
                        f"RWA concepts API returned HTTP {response.status}"
                    )
                try:
                    payload = await response.json(content_type=None)
                except (aiohttp.ContentTypeError, json.JSONDecodeError) as error:
                    raise RuntimeError(
                        "RWA concepts API returned invalid JSON"
                    ) from error
    except (aiohttp.ClientError, asyncio.TimeoutError):
        raise RuntimeError("Could not reach the RWA concepts API") from None
    return _response_items(payload, "concepts")


async def _fetch_videos(
    session: aiohttp.ClientSession,
    semaphore: asyncio.Semaphore,
    course_id: str,
    subject_id: str,
    topic_id: str,
    concept_id: str,
    token: str,
) -> list[Any]:
    try:
        async with semaphore:
            async with session.get(
                RWA_API_URL,
                params={
                    "action": "videos",
                    "courseid": course_id,
                    "subjectid": subject_id,
                    "topicid": topic_id,
                    "conceptid": concept_id,
                    "start": "0",
                    "token": token,
                },
            ) as response:
                if response.status != 200:
                    raise RuntimeError(
                        f"RWA videos API returned HTTP {response.status}"
                    )
                try:
                    payload = await response.json(content_type=None)
                except (aiohttp.ContentTypeError, json.JSONDecodeError) as error:
                    raise RuntimeError(
                        "RWA videos API returned invalid JSON"
                    ) from error
    except (aiohttp.ClientError, asyncio.TimeoutError):
        raise RuntimeError("Could not reach the RWA videos API") from None
    return _response_items(payload, "videos")


async def process_rwa_pro(
    bot: Client,
    message: Message,
    user_id: int,
):
    connector = aiohttp.TCPConnector(limit=RWA_REQUEST_LIMIT)
    semaphore = asyncio.Semaphore(RWA_REQUEST_LIMIT)
    headers = {
        "Accept": "application/json",
        "User-Agent": HEADERS["User-Agent"],
        "Referer": "https://asmultiverse.website/",
    }

    async with aiohttp.ClientSession(
        connector=connector, headers=headers, timeout=TIMEOUT
    ) as session:
        try:
            batches = await _fetch_rwa_batches(session, semaphore)
            batch_file = BytesIO(
                ("\n".join(_format_rwa_batch_list(batches)) + "\n").encode("utf-8")
            )
            batch_file.name = "All RWA Pro Batches.txt"
            await message.reply_document(
                document=batch_file,
                file_name=batch_file.name,
                caption="Batch ID choose karein. Subjects ke liye apna RWA token bhejein.",
            )

            token_prompt = await message.reply_text(
                "RWA token bhejein (`token=VALUE` ya raw token)."
            )
            try:
                token_message: Message = await bot.listen(
                    chat_id=message.chat.id,
                    filters=filters.user(user_id),
                    timeout=300,
                )
            except ListenerTimeout:
                await token_prompt.delete()
                await message.reply_text("⏰ Token input timeout ho gaya.")
                return

            try:
                token = _parse_token(token_message.text or "")
            except ValueError as error:
                await token_message.delete(True)
                await token_prompt.delete()
                await message.reply_text(f"❌ {html.escape(str(error))}")
                return
            await token_message.delete(True)
            await token_prompt.delete()

            selection_prompt = await message.reply_text(
                "Subjects nikalne ke liye Batch ID(s) bhejein, ya `all`."
            )
            try:
                selection_message: Message = await bot.listen(
                    chat_id=message.chat.id,
                    filters=filters.user(user_id),
                    timeout=300,
                )
            except ListenerTimeout:
                await selection_prompt.delete()
                await message.reply_text("⏰ Batch selection timeout ho gaya.")
                return
            selection = (selection_message.text or "").strip()
            await selection_message.delete(True)
            await selection_prompt.delete()

            selected = _select_batches(batches, selection)
            if not selected:
                await message.reply_text(
                    "❌ Batch selection samajh nahi aayi. Batch ID ya `all` bhejein."
                )
                return

            output_lines: list[str] = []
            failures: list[str] = []
            seen_lines: set[str] = set()
            successful_batches = 0
            topic_count = 0
            concept_count = 0
            video_count = 0
            pdf_count = 0
            current_batch = selected[0]["title"]

            def progress_text(
                batch_name: str,
                subject_name: str = "",
                topic_name: str = "",
            ) -> str:
                parts = [batch_name]
                if subject_name:
                    parts.append(subject_name)
                if topic_name:
                    parts.append(topic_name)
                return format_extraction_progress(*parts)

            status = await message.reply_text(
                progress_text(current_batch),
                parse_mode=ParseMode.HTML,
            )
            progress_reporter = ProgressReporter(
                status, logger=log, parse_mode=ParseMode.HTML
            )
            progress_reporter.start()
            try:
                for index, batch in enumerate(selected):
                    current_batch = batch["title"]
                    await progress_reporter.update(progress_text(current_batch))
                    try:
                        subjects = await _fetch_subjects(
                            session, semaphore, batch["id"], token
                        )
                        output_lines.append(f"batch_name={batch['title']}")
                        successful_batches += 1
                        for subject_index, subject in enumerate(subjects, 1):
                            subject_name = _item_name(
                                subject,
                                ("name", "title", "subject_name", "subjectName"),
                                f"Subject {subject_index}",
                            )
                            await progress_reporter.update(
                                progress_text(current_batch, subject_name)
                            )
                            subject_id = _item_id(
                                subject,
                                (
                                    "id",
                                    "_id",
                                    "subject_id",
                                    "subjectId",
                                    "subjectid",
                                ),
                            )
                            if not subject_id:
                                failures.append(
                                    f"{batch['title']} / {subject_name}: "
                                    "subject ID missing"
                                )
                                continue
                            try:
                                topics = await _fetch_topics(
                                    session,
                                    semaphore,
                                    batch["id"],
                                    subject_id,
                                    token,
                                )
                                topic_count += len(topics)
                                for topic_index, topic in enumerate(topics, 1):
                                    topic_name = _item_name(
                                        topic,
                                        (
                                            "name",
                                            "title",
                                            "topic_name",
                                            "topicName",
                                        ),
                                        f"Topic {topic_index}",
                                    )
                                    await progress_reporter.update(
                                        progress_text(
                                            current_batch,
                                            subject_name,
                                            topic_name,
                                        )
                                    )
                                    topic_id = _item_id(
                                        topic,
                                        (
                                            "id",
                                            "_id",
                                            "topic_id",
                                            "topicId",
                                            "topicid",
                                        ),
                                    )
                                    if not topic_id:
                                        failures.append(
                                            f"{batch['title']} / {subject_name} / "
                                            f"{topic_name}: topic ID missing"
                                        )
                                        continue
                                    try:
                                        concepts = await _fetch_concepts(
                                            session,
                                            semaphore,
                                            batch["id"],
                                            subject_id,
                                            topic_id,
                                            token,
                                        )
                                        concept_count += len(concepts)
                                        for concept_index, concept in enumerate(
                                            concepts, 1
                                        ):
                                            concept_id = _item_id(
                                                concept,
                                                (
                                                    "id",
                                                    "_id",
                                                    "concept_id",
                                                    "conceptId",
                                                    "conceptid",
                                                ),
                                            )
                                            if not concept_id:
                                                concept_name = _item_name(
                                                    concept,
                                                    (
                                                        "name",
                                                        "title",
                                                        "concept_name",
                                                        "conceptName",
                                                    ),
                                                    f"Concept {concept_index}",
                                                )
                                                failures.append(
                                                    f"{batch['title']} / "
                                                    f"{subject_name} / {topic_name} / "
                                                    f"{concept_name}: concept ID missing"
                                                )
                                                continue
                                            try:
                                                videos = await _fetch_videos(
                                                    session,
                                                    semaphore,
                                                    batch["id"],
                                                    subject_id,
                                                    topic_id,
                                                    concept_id,
                                                    token,
                                                )
                                                video_count += len(videos)
                                                for video in videos:
                                                    if not isinstance(video, dict):
                                                        continue
                                                    video_id = _item_id(
                                                        video,
                                                        (
                                                            "Lectureid",
                                                            "lectureid",
                                                            "lecture_id",
                                                            "lectureId",
                                                            "video_id",
                                                            "videoId",
                                                            "id",
                                                            "_id",
                                                        ),
                                                    )
                                                    if not video_id:
                                                        failures.append(
                                                            f"{batch['title']} / "
                                                            f"{subject_name} / "
                                                            f"{topic_name}: video ID missing"
                                                        )
                                                    lines = _format_video_lines(
                                                        video,
                                                        subject_name,
                                                        topic_name,
                                                        batch["id"],
                                                    )
                                                    for line in lines:
                                                        if line not in seen_lines:
                                                            seen_lines.add(line)
                                                            output_lines.append(line)
                                                    if _select_video_pdf(video):
                                                        pdf_count += 1
                                            except (RuntimeError, ValueError) as error:
                                                concept_name = _item_name(
                                                    concept,
                                                    (
                                                        "name",
                                                        "title",
                                                        "concept_name",
                                                        "conceptName",
                                                    ),
                                                    f"Concept {concept_index}",
                                                )
                                                failures.append(
                                                    f"{batch['title']} / "
                                                    f"{subject_name} / {topic_name} / "
                                                    f"{concept_name} (ID: {concept_id}): "
                                                    f"{error}"
                                                )
                                    except (RuntimeError, ValueError) as error:
                                        failures.append(
                                            f"{batch['title']} / "
                                            f"{subject_name} / "
                                            f"{topic_name} (ID: {topic_id}): {error}"
                                        )
                            except (RuntimeError, ValueError) as error:
                                failures.append(
                                    f"{batch['title']} / {subject_name} (ID: {subject_id}): {error}"
                                )
                    except (RuntimeError, ValueError) as error:
                        failures.append(f"{batch['title']} (ID: {batch['id']}): {error}")
                    if index + 1 < len(selected):
                        await asyncio.sleep(0.2)
            finally:
                await progress_reporter.close()
                try:
                    await status.delete()
                except Exception as error:
                    log.warning("Could not remove RWA Pro progress message: %s", error)

            if not any(line.startswith("[") for line in output_lines):
                await message.reply_text(
                    "❌ Kisi bhi selected batch ke subjects fetch nahi hue."
                )
                return

            output_lines = _append_batch_thumbnails(output_lines, selected)
            output = BytesIO(("\n".join(output_lines) + "\n").encode("utf-8"))
            output.name = _rwa_output_filename(selected)
            caption = _build_rwa_caption(
                selected,
                video_count,
                pdf_count,
            )
            await message.reply_document(
                document=output,
                file_name=output.name,
                caption=caption,
                parse_mode=ParseMode.HTML,
            )
            for failure in failures:
                log.warning("RWA Pro partial extraction: %s", failure)
            if failures:
                failure_text = "\n".join(failures[:20])
                if len(failures) > 20:
                    failure_text += f"\n...and {len(failures) - 20} more."
                await message.reply_text(
                    f"⚠️ <b>Partial extraction:</b>\n"
                    f"<code>{html.escape(failure_text)}</code>",
                    parse_mode=ParseMode.HTML,
                )
            try:
                output.seek(0)
                await bot.send_document(
                    chat_id=PREMIUM_LOGS,
                    document=output,
                    file_name=output.name,
                    caption=caption,
                    parse_mode=ParseMode.HTML,
                )
            except Exception as error:
                log.warning("Could not forward RWA Pro subjects to premium logs: %s", error)
        except Exception as error:
            log.exception("RWA Pro extraction failed")
            await message.reply_text(
                f"❌ <b>RWA Pro error:</b> <code>{html.escape(str(error))}</code>",
                parse_mode=ParseMode.HTML,
            )
