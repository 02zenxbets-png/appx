"""PW Max batch search and content extractor."""

import asyncio
from html import escape
import json
import logging
import os
import re
import tempfile

import aiohttp
from pyrogram.enums import ParseMode

from Extractor.modules.PwPro import (
    BASE_URL,
    MAX_INDEX_PAGES,
    PwProAPIError,
    TokenState,
    _api_get,
    _get_chapter_schedule_content,
    _ensure_token,
)
from Extractor.modules.pw_format import format_content_line
from Extractor.modules.progress import ProgressReporter, format_extraction_progress

log = logging.getLogger(__name__)

API_BASE_URL = "https://pw.studybear.study/api"
API_TIMEOUT = aiohttp.ClientTimeout(total=30)
MAX_PAGES = 1000
MAX_CONTENT_CONCURRENCY = 4
_API_HEADERS = {
    "Accept": "application/json",
    "Referer": "https://pw.studybear.study/",
    "User-Agent": (
        "Mozilla/5.0 (Linux; Android 12; Pixel 6) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Mobile Safari/537.36"
    ),
}


class PwMaxAPIError(RuntimeError):
    """Raised when a PW Max API response cannot be used."""


async def _request_json(session, endpoint: str, params: dict) -> dict:
    url = f"{API_BASE_URL}/{endpoint}"
    try:
        async with session.get(
            url,
            params=params,
            headers=_API_HEADERS,
            timeout=API_TIMEOUT,
        ) as response:
            status = response.status
            payload = await response.json(content_type=None)
    except (aiohttp.ClientError, asyncio.TimeoutError, json.JSONDecodeError) as exc:
        raise PwMaxAPIError(
            f"PW Max {endpoint} request failed: {type(exc).__name__}."
        ) from exc

    if not isinstance(payload, dict):
        raise PwMaxAPIError(f"PW Max {endpoint} returned an invalid response.")
    if status < 200 or status >= 300 or payload.get("success") is False:
        detail = payload.get("message") or f"HTTP {status}"
        raise PwMaxAPIError(f"PW Max {endpoint} failed: {detail}.")
    return payload


def _items(payload: dict) -> list:
    data = payload.get("data")
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in ("results", "items", "batches", "subjects", "topics", "list"):
            nested = data.get(key)
            if isinstance(nested, list):
                return nested
    for key in ("results", "items", "batches", "subjects", "topics", "list"):
        nested = payload.get(key)
        if isinstance(nested, list):
            return nested
    return []


def _page_count(payload: dict, current_page: int) -> int | None:
    data = payload.get("data")
    for source in (payload, data if isinstance(data, dict) else {}):
        for key in ("totalPages", "total_pages", "pageCount"):
            value = source.get(key)
            if isinstance(value, int) and value >= current_page:
                return value
    return None


def _pdf_records(payload: dict) -> list[dict]:
    data = payload.get("data")
    if isinstance(data, dict):
        return [data]
    if isinstance(data, list):
        return [item for item in data if isinstance(item, dict)]
    return []


def _pdf_url(record: dict) -> str:
    for key in ("url", "downloadUrl", "pdfUrl", "link"):
        value = record.get(key)
        if isinstance(value, str) and value.startswith(("http://", "https://")):
            return value
    base = record.get("baseUrl") or ""
    key = record.get("key") or ""
    if isinstance(base, str) and isinstance(key, str) and key:
        if key.startswith(("http://", "https://")):
            return key
        if base:
            return f"{base.rstrip('/')}/{key.lstrip('/')}"
    return ""


async def _listen_text(client, message, prompt: str) -> str | None:
    from Extractor.modules.PwPro import ListenerTimeout

    prompt_message = await message.reply_text(prompt)
    try:
        reply = await client.listen(message.chat.id, timeout=300)
    except ListenerTimeout:
        await prompt_message.delete()
        await message.reply_text("⏰ Timeout. Dobara try karein.")
        return None

    text = reply.text.strip() if reply.text else ""
    await reply.delete()
    await prompt_message.delete()
    return text


def _format_search_results(batches: list, page: int, total_pages: int) -> str:
    lines = [
        f"<b>🔍 PW Max Search — Page {page}/{total_pages}</b>",
        "",
        "<b>BATCH ID ➤ BATCH NAME</b>",
        "",
    ]
    batch_ids = []
    for batch in batches:
        name = escape(str(batch.get("batchName") or batch.get("name") or "Unknown batch"))
        raw_batch_id = str(batch.get("batchId") or batch.get("_id") or "")
        batch_id = escape(raw_batch_id)
        if raw_batch_id:
            batch_ids.append(raw_batch_id)
        price = batch.get("batchPrice")
        price_text = f" ✳️ ₹{escape(str(price))}" if price is not None else ""
        lines.append(f"<code>{batch_id}</code> - <b>{name}</b>{price_text}")
    if batch_ids:
        lines.extend(("", f"<code>{escape(','.join(batch_ids))}</code>"))
    return "\n\n".join(lines)


async def _select_batch(client, message, session) -> dict | None:
    keyword = await _listen_text(
        client, message, "PW Max batch ka naam bhejein (jaise: Arjuna JEE)."
    )
    if not keyword:
        return None

    page = 1
    while True:
        payload = await _request_json(
            session, "searchBatch", {"name": keyword, "page": page}
        )
        batches = _items(payload)
        if not batches:
            keyword = await _listen_text(
                client,
                message,
                "Is page par koi batch nahi mila. Naya search bhejein, ya cancel likhein.",
            )
            if not keyword or keyword.lower() == "cancel":
                return None
            page = 1
            continue

        page_count = _page_count(payload, page) or page
        await message.reply_text(
            _format_search_results(batches, page, page_count),
            parse_mode=ParseMode.HTML,
        )
        options = ["Batch ID bhejein."]
        if page < page_count:
            options.append("'next' agla page dikhayega.")
        if page > 1:
            options.append("'prev' pichhla page dikhayega.")
        options.append("'search <naam>' naya search karega.")
        selection = await _listen_text(client, message, " ".join(options))
        if not selection:
            return None
        lowered = selection.lower()
        if lowered == "cancel":
            return None
        if lowered == "next" and page < page_count:
            page += 1
            continue
        if lowered == "prev" and page > 1:
            page -= 1
            continue
        if lowered.startswith("search "):
            keyword = selection[7:].strip()
            if not keyword:
                continue
            page = 1
            continue

        for batch in batches:
            if selection == str(batch.get("batchId") or batch.get("_id") or ""):
                return batch
        await message.reply_text(
            "❌ Is page ka valid Batch ID bhejein."
        )


async def _fetch_all_items(session, endpoint: str, params: dict) -> list:
    items = []
    page = 1
    while page <= MAX_PAGES:
        payload = await _request_json(
            session, endpoint, {**params, "page": page}
        )
        page_items = _items(payload)
        items.extend(page_items)
        page_count = _page_count(payload, page)
        if page_count is not None:
            if page >= page_count:
                return items
        elif not page_items:
            return items
        page += 1
    raise PwMaxAPIError(f"PW Max {endpoint} exceeded {MAX_PAGES} pages.")


async def _get_penpencil_batch(
    session, batch_id: str, token_state: TokenState
) -> dict:
    status, payload = await _api_get(
        session, f"{BASE_URL}/v3/batches/{batch_id}/details", token_state
    )
    if status < 200 or status >= 300:
        raise PwMaxAPIError(
            f"PW Pro batch details failed (HTTP {status}): "
            f"{payload.get('message') or 'PW API error.'}"
        )
    batch = payload.get("data")
    if not isinstance(batch, dict):
        raise PwMaxAPIError("PW Pro batch details response format invalid hai.")
    return batch


async def _get_penpencil_subjects(
    session, batch_id: str, token_state: TokenState
) -> list[dict]:
    subjects = []
    seen_ids = set()
    previous_page_ids = None
    page = 1
    while page <= MAX_INDEX_PAGES:
        status, payload = await _api_get(
            session,
            f"{BASE_URL}/v1/batches/{batch_id}/subjects?page={page}",
            token_state,
        )
        if status < 200 or status >= 300:
            raise PwMaxAPIError(
                f"PW Pro subjects failed (HTTP {status}): "
                f"{payload.get('message') or 'PW API error.'}"
            )
        items = payload.get("data")
        if not isinstance(items, list):
            raise PwMaxAPIError("PW Pro subjects response format invalid hai.")
        if not items:
            break

        page_ids = []
        for item in items:
            if not isinstance(item, dict):
                raise PwMaxAPIError("PW Pro subjects response mein invalid entry hai.")
            entry_id = str(item.get("_id") or "").strip()
            subject_data = item.get("subjectId")
            subject_data = subject_data if isinstance(subject_data, dict) else {}
            if not entry_id:
                continue
            page_ids.append(entry_id)
            if entry_id in seen_ids:
                continue
            seen_ids.add(entry_id)
            subjects.append({
                "id": entry_id,
                "name": str(
                    subject_data.get("name")
                    or item.get("subject")
                    or item.get("subjectName")
                    or "Unknown"
                ),
                "topic_info_id": str(subject_data.get("_id") or ""),
                "slug": str(item.get("slug") or subject_data.get("slug") or ""),
            })

        current_page_ids = tuple(page_ids)
        if current_page_ids and current_page_ids == previous_page_ids:
            raise PwMaxAPIError(
                f"PW Pro subjects pagination repeated page {page}."
            )
        previous_page_ids = current_page_ids
        page += 1
    else:
        raise PwMaxAPIError(
            f"PW Pro subjects pagination exceeded {MAX_INDEX_PAGES} pages."
        )

    if not subjects:
        raise PwMaxAPIError("PW Pro API ne is batch ke liye koi subject nahi diya.")
    return subjects


async def _get_penpencil_topics(
    session, batch_id: str, subject_id: str, token_state: TokenState
) -> list[dict]:
    topics = []
    seen_ids = set()
    previous_page_ids = None
    page = 1
    while page <= MAX_INDEX_PAGES:
        status, payload = await _api_get(
            session,
            f"{BASE_URL}/v2/batches/{batch_id}/subject/{subject_id}"
            f"/topics?page={page}",
            token_state,
        )
        if status < 200 or status >= 300:
            raise PwMaxAPIError(
                f"PW Pro chapters failed (HTTP {status}): "
                f"{payload.get('message') or 'PW API error.'}"
            )
        items = payload.get("data")
        if not isinstance(items, list):
            raise PwMaxAPIError("PW Pro chapters response format invalid hai.")
        if not items:
            break

        page_ids = []
        for item in items:
            if not isinstance(item, dict):
                raise PwMaxAPIError("PW Pro chapters response mein invalid entry hai.")
            topic_id = str(item.get("_id") or "").strip()
            if not topic_id:
                continue
            page_ids.append(topic_id)
            if topic_id in seen_ids:
                continue
            seen_ids.add(topic_id)
            topics.append({
                "id": topic_id,
                "name": str(item.get("name") or topic_id).strip(),
                "slug": str(item.get("slug") or ""),
            })

        current_page_ids = tuple(page_ids)
        if current_page_ids and current_page_ids == previous_page_ids:
            raise PwMaxAPIError(
                f"PW Pro chapters pagination repeated page {page}."
            )
        previous_page_ids = current_page_ids
        page += 1
    else:
        raise PwMaxAPIError(
            f"PW Pro chapters pagination exceeded {MAX_INDEX_PAGES} pages."
        )
    return topics


async def _fetch_pdf(session, batch_id: str, subject_id: str, item: dict) -> list[dict]:
    pdf_id = item.get("_id") or item.get("id")
    if not pdf_id:
        raise PwMaxAPIError("PW Max notes response mein PDF ID nahi mila.")
    payload = await _request_json(
        session,
        "GetPdf",
        {"BatchId": batch_id, "SubjectId": subject_id, "PdfId": str(pdf_id)},
    )
    return _pdf_records(payload)


async def _extract_batch(
    session, batch: dict, token_state: TokenState, progress
) -> tuple[str, int, int, str]:
    batch_id = str(batch.get("batchId") or batch.get("_id") or "").strip()
    if not batch_id:
        raise PwMaxAPIError("Search response mein selected batch ka ID nahi mila.")

    details = await _get_penpencil_batch(session, batch_id, token_state)
    batch_name = str(
        details.get("name") or details.get("batchName")
        or batch.get("batchName") or batch.get("name") or batch_id
    ).strip()
    fee = details.get("fee")
    fee = fee if isinstance(fee, dict) else {}
    price = fee.get("total")
    if price is None:
        price = fee.get("price")
    if price is None:
        price = batch.get("batchPrice")
    try:
        numeric_price = float(price)
        batch_price = f"₹{int(numeric_price)}" if numeric_price else "Free"
    except (TypeError, ValueError):
        batch_price = "N/A"

    subjects = await _get_penpencil_subjects(session, batch_id, token_state)
    detail_subjects = details.get("subjects")
    detail_subjects = detail_subjects if isinstance(detail_subjects, list) else []
    detail_subjects_by_id = {}
    detail_subjects_by_name = {}
    for item in detail_subjects:
        if not isinstance(item, dict):
            continue
        detail_id = str(item.get("_id") or "")
        if detail_id:
            detail_subjects_by_id[detail_id] = item
        subject_id = item.get("subjectId")
        if isinstance(subject_id, dict):
            subject_id = subject_id.get("_id")
        if subject_id:
            detail_subjects_by_id[str(subject_id)] = item
        subject_name = str(item.get("subject") or item.get("name") or "").strip().casefold()
        if subject_name:
            detail_subjects_by_name[subject_name] = item

    lines = [f"batch_name={batch_name}"]
    seen_urls = set()
    video_count = 0
    pdf_count = 0
    content_sem = asyncio.Semaphore(MAX_CONTENT_CONCURRENCY)

    async def add_video(item: dict, subject_name: str, topic_name: str) -> None:
        nonlocal video_count
        title = str(item.get("name") or item.get("topic") or topic_name or "Video").strip()
        url = str(item.get("url") or "").strip()
        if not url:
            raise PwMaxAPIError(f"PW Pro se video URL nahi mila: {title}.")
        child_id = str(item.get("child_id") or "")
        if ".mpd" in url and child_id:
            subject_param = str(item.get("subject_id") or "")
            url = f"{url}?&childId={child_id}&parentId={batch_id}"
            if subject_param:
                url += f"&subjectId={subject_param}"
        if url in seen_urls:
            return
        seen_urls.add(url)
        lines.append(format_content_line(subject_name, topic_name, title, url))
        video_count += 1

    async def add_pdfs(
        items: list[dict], subject_id: str, subject_name: str, topic_name: str
    ) -> None:
        nonlocal pdf_count

        async def resolve(item: dict) -> list[dict]:
            async with content_sem:
                return await _fetch_pdf(session, batch_id, subject_id, item)

        resolved = await asyncio.gather(*(resolve(item) for item in items))
        for item, records in zip(items, resolved):
            if not records:
                raise PwMaxAPIError(
                    f"PW Max GetPdf se PDF details nahi mili: {item.get('_id') or item.get('id')}."
                )
            for record in records:
                url = _pdf_url(record)
                if not url:
                    raise PwMaxAPIError(
                        f"PW Max GetPdf response mein download URL nahi mila: "
                        f"{item.get('_id') or item.get('id')}."
                    )
                if url in seen_urls:
                    continue
                seen_urls.add(url)
                title = str(record.get("name") or item.get("topic") or topic_name or "PDF")
                lines.append(format_content_line(subject_name, topic_name, title, url))
                pdf_count += 1

    for subject in subjects:
        if not isinstance(subject, dict):
            continue
        subject_id = str(subject.get("id") or "").strip()
        subject_name = str(subject.get("name") or subject_id)
        if not subject_id:
            log.warning("PW Max skipped a subject without an ID: %s", subject_name)
            continue

        detail_subject = (
            detail_subjects_by_id.get(subject_id)
            or detail_subjects_by_id.get(subject.get("topic_info_id") or "")
            or detail_subjects_by_name.get(subject_name.casefold())
            or {}
        )
        subject_slug = str(
            detail_subject.get("slug") or subject.get("slug") or ""
        ).strip()
        if not subject_slug:
            raise PwMaxAPIError(
                f"{subject_name} ka PW Max notes subject ID nahi mila."
            )

        await progress.update(format_extraction_progress(batch_name, subject_name))
        topics = await _get_penpencil_topics(
            session, batch_id, subject_id, token_state
        )
        for topic in topics:
            if not isinstance(topic, dict):
                continue
            topic_id = str(topic.get("id") or "").strip()
            topic_name = str(topic.get("name") or topic_id)
            if not topic_id:
                continue
            await progress.update(
                format_extraction_progress(batch_name, subject_name, topic_name)
            )
            try:
                sections, incomplete = await _get_chapter_schedule_content(
                    session,
                    batch_id,
                    subject_id,
                    topic_id,
                    token_state,
                    sem=token_state.api_sem,
                    content_types=("videos",),
                )
            except PwProAPIError as exc:
                raise PwMaxAPIError(
                    f"PW Pro {topic_name} videos fetch nahi kar saka: {exc}"
                ) from exc
            if incomplete:
                raise PwMaxAPIError(
                    f"PW Pro {topic_name} videos poore fetch nahi kar saka."
                )
            for item in sections["videos"]:
                item["subject_id"] = subject.get("topic_info_id") or ""
                await add_video(item, subject_name, topic_name)

            topic_slug = str(topic.get("slug") or "").strip()
            if not topic_slug:
                log.info(
                    "PW Max notes skipped because PW Pro topic has no slug: %s/%s",
                    subject_name,
                    topic_name,
                )
                continue
            for content_type in ("notes", "DppNotes"):
                items = await _fetch_all_items(
                    session,
                    "TopicInfo",
                    {
                        "BatchId": batch_id,
                        "SubjectId": subject_slug,
                        "TopicId": topic_slug,
                        "ContentType": content_type,
                    },
                )
                await add_pdfs(items, subject_slug, subject_name, topic_name)

    return "\n".join(lines) + "\n", video_count, pdf_count, batch_price


async def process_pwmax(client, message, user_id: int) -> None:
    output_path = None
    progress = None
    progress_reporter = None
    try:
        async with aiohttp.ClientSession() as session:
            access_token, refresh_token = await _ensure_token(
                session, client, message, user_id, product_name="PW Max"
            )
            if not access_token:
                return
            token_state = TokenState(access_token, refresh_token)
            batch = await _select_batch(client, message, session)
            if not batch:
                return

            name = escape(str(batch.get("batchName") or batch.get("name") or "batch"))
            batch_id = str(batch.get("batchId") or batch.get("_id") or "")
            progress = await message.reply_text(
                format_extraction_progress(batch_id),
                parse_mode=ParseMode.HTML,
            )
            await progress.edit_text(
                format_extraction_progress(batch_id),
                parse_mode=ParseMode.HTML,
            )
            progress_reporter = ProgressReporter(
                progress, logger=log, parse_mode=ParseMode.HTML
            )
            progress_reporter.start()

            class Progress:
                async def update(self, text: str) -> None:
                    await progress_reporter.update(text)

            text, video_count, pdf_count, batch_price = await _extract_batch(
                session, batch, token_state, Progress()
            )
            await progress_reporter.close()
            if video_count == 0 and pdf_count == 0:
                await progress.edit_text(
                    f"⚠️ <b>{name}</b> mein videos ya PDFs nahi mile.",
                    parse_mode=ParseMode.HTML,
                )
                return

            original_name = str(
                batch.get("batchName") or batch.get("name") or "PW Max"
            )
            safe_name = re.sub(r'[\\/\r\n]+', "", original_name).strip() or "PW Max"
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", suffix=".txt",
                prefix="pwmax_", delete=False,
            ) as output:
                output.write(text)
                output_path = output.name

            await progress.delete()
            progress = None
            batch_id = str(batch.get("batchId") or batch.get("_id") or "")
            await client.send_document(
                message.chat.id,
                document=output_path,
                file_name=f"{safe_name}.txt",
                caption=(
                    f"<code>PW Max - {escape(safe_name)}</code>\n\n"
                    f"🆔 Batch ID : <code>{escape(batch_id)}</code>\n\n"
                    f"💸 Price : <code>{escape(batch_price)}</code>\n\n"
                    f"🎬 Videos: {video_count} | 📁 Docs: {pdf_count}"
                ),
                parse_mode=ParseMode.HTML,
            )
    except PwMaxAPIError as exc:
        log.warning("PW Max extraction failed: %s", exc)
        if progress_reporter:
            await progress_reporter.close()
        if progress:
            await progress.edit_text(
                f"❌ PW Max: {escape(str(exc))}",
                parse_mode=ParseMode.HTML,
            )
        else:
            await message.reply_text(
                f"❌ PW Max: {escape(str(exc))}",
                parse_mode=ParseMode.HTML,
            )
    except Exception:
        log.exception("Unexpected PW Max extraction failure.")
        if progress_reporter:
            await progress_reporter.close()
        if progress:
            await progress.edit_text(
                "❌ PW Max extraction mein unexpected error aaya. Dobara try karein."
            )
        else:
            await message.reply_text(
                "❌ PW Max extraction mein unexpected error aaya. Dobara try karein."
            )
    finally:
        if output_path and os.path.exists(output_path):
            try:
                os.unlink(output_path)
            except FileNotFoundError:
                pass
