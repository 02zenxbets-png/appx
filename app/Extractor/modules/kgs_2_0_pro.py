import asyncio
import html
import logging
import re
from io import BytesIO
from typing import Any

import aiohttp
from pyrogram import Client, filters
from pyrogram.enums import ParseMode
from pyrogram.types import Message

from Extractor.modules.next_topper_pro import (
    HEADERS,
    TIMEOUT,
    ListenerTimeout,
    _fetch_document_thumbnail,
    _get_json,
    _select_batches,
)
from config import PREMIUM_LOGS

log = logging.getLogger(__name__)

KGS_BATCHES_URL = "https://sunnyji7256.github.io/kgs_batch_list/New_Sunny.json"
KGS_API = "https://kgs-gamma.vercel.app/api"
KGS_FALLBACK_API = "https://studyapkmodkgs.vercel.app/api"
KGS_REQUEST_LIMIT = 3
BATCH_PAUSE_SECONDS = 5


class PrimaryKGSApiError(RuntimeError):
    pass


def _normalize_kgs_batches(payload: Any) -> list[dict[str, str]]:
    if not isinstance(payload, list):
        raise RuntimeError("KGS batch API returned an unexpected response")

    batches: list[dict[str, str]] = []
    seen_ids: set[str] = set()
    for item in payload:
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
                "thumbnail": str(item.get("image_large") or item.get("image_thumb") or ""),
                "started": str(item.get("start_at") or "").strip(),
            }
        )
    return batches


def _format_kgs_batch_list(batches: list[dict[str, str]]) -> list[str]:
    lines = ["KGS 2.0 Pro", "", "BATCH ID ➤ BATCH NAME", ""]
    lines.extend(f"{batch['id']} - {batch['title']}" for batch in batches)
    lines.extend(
        [
            "",
            "Sab batches ke liye `all` bhejein.",
            "",
            "ALL BATCH IDS (comma-separated):",
            ",".join(batch["id"] for batch in batches),
        ]
    )
    return lines


async def _fetch_json(
    session: aiohttp.ClientSession,
    semaphore: asyncio.Semaphore,
    path: str,
    *,
    api_base: str = KGS_API,
) -> Any:
    try:
        payload = await _get_json(session, semaphore, f"{api_base}{path}")
    except RuntimeError as error:
        if api_base == KGS_API:
            raise PrimaryKGSApiError(str(error)) from error
        raise

    if not _is_valid_api_payload(path, payload):
        error = f"KGS API returned invalid data for {path}"
        if api_base == KGS_API:
            raise PrimaryKGSApiError(error)
        raise RuntimeError(error)
    return payload


def _is_valid_api_payload(path: str, payload: Any) -> bool:
    if not isinstance(payload, dict):
        return False
    if path.startswith("/classroom/"):
        return isinstance(payload.get("classroom"), list)
    if path.startswith("/lesson/"):
        return any(isinstance(payload.get(key), list) for key in ("videos", "notes"))
    if path.startswith("/video/"):
        return any(
            key in payload
            for key in (
                "video_url",
                "hd_video_url",
                "m3u8_url",
                "mp4_url",
                "yt_url",
                "pdfs",
            )
        )
    return True


def _preferred_video_url(detail: dict[str, Any]) -> str:
    for key in ("m3u8_url", "mp4_url", "yt_url", "video_url", "hd_video_url"):
        url = str(detail.get(key) or "").strip()
        if url.startswith(("http://", "https://")):
            return url
    return ""


def _youtube_video_url(detail: dict[str, Any]) -> str:
    for key in ("yt_url", "hd_video_url"):
        url = str(detail.get(key) or "").strip()
        if url.startswith(("http://", "https://")):
            return url
    return ""


async def _fetch_classrooms(
    session: aiohttp.ClientSession,
    semaphore: asyncio.Semaphore,
    batch_id: str,
    *,
    api_base: str = KGS_API,
) -> list[dict[str, Any]]:
    payload = await _fetch_json(
        session, semaphore, f"/classroom/{batch_id}", api_base=api_base
    )
    classrooms = payload.get("classroom") if isinstance(payload, dict) else None
    if not isinstance(classrooms, list):
        raise RuntimeError("KGS classroom API returned an unexpected response")
    return classrooms


def _pdf_entries(payload: Any) -> list[dict[str, str]]:
    if not isinstance(payload, list):
        return []
    entries = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "").strip()
        if not url.startswith(("http://", "https://")):
            continue
        entries.append(
            {
                "title": str(item.get("title") or item.get("name") or "PDF").strip(),
                "url": url,
            }
        )
    return entries


def _append_batch_thumbnail(lines: list[str], thumbnail_url: str) -> list[str]:
    output_lines = list(lines)
    if thumbnail_url:
        output_lines.append(f"batch thumbnail: {thumbnail_url}")
    return output_lines


def _build_caption(
    batch_title: str,
    batch_id: str,
    started: str,
    video_count: int,
    pdf_count: int,
    thumbnail_url: str,
) -> str:
    image_link = (
        f' | <a href="{html.escape(thumbnail_url, quote=True)}">🖼</a>'
        if thumbnail_url.startswith(("http://", "https://"))
        else ""
    )
    return (
        f"<code>KGS Pro - {html.escape(batch_title)}</code>\n\n"
        f"🆔 Batch ID : <code>{html.escape(batch_id)}</code>\n\n"
        f"💫 Started : <code>{html.escape(started or 'N/A')}</code>\n\n"
        f"🎬 Videos: {video_count} | 📁 Docs: {pdf_count}{image_link}"
    )


async def _extract_batch_lines(
    session: aiohttp.ClientSession,
    semaphore: asyncio.Semaphore,
    batch_id: str,
    on_subject=None,
    *,
    api_base: str = KGS_API,
) -> tuple[list[str], int, int]:
    classrooms = await _fetch_classrooms(
        session, semaphore, batch_id, api_base=api_base
    )

    async def fetch_lesson(classroom: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        classroom_id = str(classroom.get("id") or "").strip()
        if not classroom_id:
            return classroom, {}
        payload = await _fetch_json(
            session,
            semaphore,
            f"/lesson/{classroom_id}",
            api_base=api_base,
        )
        if not isinstance(payload, dict):
            raise RuntimeError(f"KGS lesson API returned invalid data for {classroom_id}")
        return classroom, payload

    lesson_results = await asyncio.gather(
        *(fetch_lesson(room) for room in classrooms if isinstance(room, dict)),
        return_exceptions=True,
    )
    lesson_pairs = []
    for result in lesson_results:
        if isinstance(result, Exception):
            if isinstance(result, PrimaryKGSApiError):
                raise result
            log.warning("Could not fetch a KGS classroom lesson: %s", result)
            continue
        lesson_pairs.append(result)

    subject_lock = asyncio.Lock()

    async def fetch_detail(item: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        item_id = str(item.get("id") or "").strip()
        if not item_id:
            return item, {}
        payload = await _fetch_json(
            session, semaphore, f"/video/{item_id}", api_base=api_base
        )
        if not isinstance(payload, dict):
            raise RuntimeError(f"KGS video API returned invalid data for {item_id}")
        return item, payload

    async def extract_lesson(
        classroom: dict[str, Any],
        lesson: dict[str, Any],
    ) -> list[tuple[str, bool, str | None]]:
        subject = str(classroom.get("name") or lesson.get("name") or "Class").strip()
        if on_subject:
            async with subject_lock:
                await on_subject(subject)

        videos = lesson.get("videos")
        videos = videos if isinstance(videos, list) else []
        videos = list(
            reversed([item for item in videos if isinstance(item, dict)])
        )
        notes = lesson.get("notes")
        notes = (
            [item for item in notes if isinstance(item, dict)]
            if isinstance(notes, list)
            else []
        )
        requests = [("video", item) for item in videos] + [
            ("note", item) for item in notes
        ]
        details = await asyncio.gather(
            *(fetch_detail(item) for _, item in requests),
            return_exceptions=True,
        )
        records: list[tuple[str, bool, str | None]] = []
        for (kind, item), result in zip(requests, details):
            if isinstance(result, Exception):
                if isinstance(result, PrimaryKGSApiError):
                    raise result
                log.warning(
                    "Could not fetch KGS %s details: %s",
                    "lecture" if kind == "video" else "PDF",
                    result,
                )
                continue
            _, detail = result
            if kind == "video":
                title = str(item.get("name") or "Lecture").strip()
                video_url = _preferred_video_url(detail)
                if video_url:
                    youtube_url = _youtube_video_url(detail)
                    urls = [video_url]
                    if youtube_url and youtube_url not in urls:
                        urls.append(youtube_url)
                    records.append(
                        (f"[{subject}] {title} : {' & '.join(urls)}", True, None)
                    )

                pdfs = _pdf_entries(detail.get("pdfs"))
                if not pdfs:
                    pdfs = _pdf_entries(item.get("pdfs"))
                records.extend(
                    (
                        f"[{subject}] {pdf['title']}: {pdf['url']}",
                        False,
                        pdf["url"],
                    )
                    for pdf in pdfs
                )
                continue

            note_url = _preferred_video_url(detail)
            if not note_url:
                continue
            title = str(item.get("name") or "PDF").strip()
            records.append((f"[{subject}] {title}: {note_url}", False, note_url))
        return records

    lesson_records = await asyncio.gather(
        *(extract_lesson(classroom, lesson) for classroom, lesson in lesson_pairs),
        return_exceptions=True,
    )
    output: list[str] = []
    video_count = 0
    pdf_count = 0
    seen_pdf_urls: set[str] = set()
    for result in lesson_records:
        if isinstance(result, Exception):
            raise result
        for line, is_video, pdf_url in result:
            if pdf_url and pdf_url in seen_pdf_urls:
                continue
            if pdf_url:
                seen_pdf_urls.add(pdf_url)
            output.append(line)
            if is_video:
                video_count += 1
            else:
                pdf_count += 1

    return output, video_count, pdf_count


async def _extract_batch_with_fallback(
    session: aiohttp.ClientSession,
    semaphore: asyncio.Semaphore,
    batch_id: str,
    on_subject=None,
) -> tuple[list[str], int, int]:
    try:
        return await _extract_batch_lines(
            session, semaphore, batch_id, on_subject, api_base=KGS_API
        )
    except PrimaryKGSApiError as error:
        log.warning(
            "Primary KGS API failed during batch %s; restarting the full batch "
            "with fallback API: %s",
            batch_id,
            error,
        )
        return await _extract_batch_lines(
            session, semaphore, batch_id, on_subject, api_base=KGS_FALLBACK_API
        )


async def process_kgs_2_0_pro(
    bot: Client,
    message: Message,
    user_id: int,
):
    connector = aiohttp.TCPConnector(limit=KGS_REQUEST_LIMIT)
    semaphore = asyncio.Semaphore(KGS_REQUEST_LIMIT)
    headers = {
        **HEADERS,
        "Referer": "https://kgs-gamma.vercel.app/",
        "Origin": "https://kgs-gamma.vercel.app",
    }
    async with aiohttp.ClientSession(
        connector=connector, headers=headers, timeout=TIMEOUT
    ) as session:
        status = None
        try:
            status = await message.reply_text(
                "⏳ <b>KGS 2.0 Pro — batches fetch ho rahi hain...</b>",
                parse_mode=ParseMode.HTML,
            )
            async with semaphore:
                async with session.get(KGS_BATCHES_URL) as response:
                    if response.status != 200:
                        raise RuntimeError(
                            f"KGS batch list returned HTTP {response.status}"
                        )
                    batches = _normalize_kgs_batches(
                        await response.json(content_type=None)
                    )
            if not batches:
                await status.edit_text("❌ <b>Koi KGS batch nahi mila.</b>")
                return

            batch_lines = _format_kgs_batch_list(batches)
            batch_file = BytesIO("\n".join(batch_lines).encode("utf-8"))
            batch_file.name = "All KGS Batches.txt"
            await status.delete()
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

            selected = _select_batches(batches, selection)
            if not selected:
                await message.reply_text(
                    "❌ <b>Selection samajh nahi aayi.</b> Batch ID, number, ya "
                    "<code>all</code> bhejein.",
                    parse_mode=ParseMode.HTML,
                )
                return

            for index, batch in enumerate(selected, 1):
                batch_title = batch["title"]
                batch_id = batch["id"]
                status = await message.reply_text(
                    f"<b>Extracting From:</b> "
                    f"<i>{html.escape(batch_title)} 📥</i>",
                    parse_mode=ParseMode.HTML,
                )

                try:
                    lines, video_count, pdf_count = await _extract_batch_with_fallback(
                        session, semaphore, batch_id
                    )
                    if not lines:
                        await message.reply_text(
                            f"⚠️ <b>Koi video/PDF nahi mila:</b> "
                            f"<code>{html.escape(batch_title)}</code>",
                            parse_mode=ParseMode.HTML,
                        )
                        continue

                    thumbnail_url = batch.get("thumbnail", "")
                    output_lines = _append_batch_thumbnail(
                        lines, thumbnail_url
                    )
                    output = BytesIO("\n".join(output_lines).encode("utf-8"))
                    safe_title = re.sub(r'[<>:"/\\|?*]', "_", batch_title).strip()
                    filename = f"KGS - {safe_title or batch_id}.txt"
                    output.name = filename
                    thumbnail = (
                        await _fetch_document_thumbnail(
                            session, semaphore, thumbnail_url
                        )
                        if thumbnail_url.startswith(("http://", "https://"))
                        else None
                    )
                    caption = _build_caption(
                        batch_title,
                        batch_id,
                        batch.get("started", ""),
                        video_count,
                        pdf_count,
                        thumbnail_url,
                    )
                    await message.reply_document(
                        document=output,
                        file_name=filename,
                        caption=caption,
                        thumb=thumbnail,
                        parse_mode=ParseMode.HTML,
                    )
                    try:
                        output.seek(0)
                        if thumbnail:
                            thumbnail.seek(0)
                        await bot.send_document(
                            chat_id=PREMIUM_LOGS,
                            document=output,
                            file_name=filename,
                            caption=caption,
                            thumb=thumbnail,
                            parse_mode=ParseMode.HTML,
                        )
                    except Exception as error:
                        log.warning(
                            "Could not forward KGS 2.0 batch %s to premium logs: %s",
                            batch_id,
                            error,
                        )
                except Exception as error:
                    log.exception("KGS 2.0 batch %s extraction failed", batch_id)
                    await message.reply_text(
                        f"❌ <b>{html.escape(batch_title)} extract nahi hua:</b> "
                        f"<code>{html.escape(str(error))}</code>",
                        parse_mode=ParseMode.HTML,
                    )
                finally:
                    try:
                        await status.delete()
                    except Exception as error:
                        log.debug("Could not remove KGS status message: %s", error)
                if index < len(selected):
                    await asyncio.sleep(BATCH_PAUSE_SECONDS)

        except Exception as error:
            log.exception("KGS 2.0 Pro extraction failed")
            error_message = (
                f"❌ <b>KGS 2.0 Pro API error:</b> "
                f"<code>{html.escape(str(error))}</code>"
            )
            if status:
                try:
                    await status.edit_text(error_message, parse_mode=ParseMode.HTML)
                except Exception:
                    await message.reply_text(error_message, parse_mode=ParseMode.HTML)
            else:
                await message.reply_text(error_message, parse_mode=ParseMode.HTML)
