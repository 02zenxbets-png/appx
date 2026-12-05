import asyncio
import html
import json
import logging
import re
import zipfile
from dataclasses import dataclass
from io import BytesIO
from typing import Any
from urllib.parse import urlencode

import aiohttp
from PIL import Image, UnidentifiedImageError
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

from Extractor.modules.progress import ProgressReporter
from Extractor.modules.pw_format import format_content_line
from config import PREMIUM_LOGS

log = logging.getLogger(__name__)

BATCHES_URL = "https://nexttoppers.asmultiverse.in/batches.json"
CONTENT_API = "https://rolexcoderz.com/NT/content/api.php"
PAGE_LIMIT = 50
REQUEST_LIMIT = 5
RETRY_DELAYS = (2.5, 3.0, 3.0)
SUBJECT_PAUSE_SECONDS = 2.5
TIMEOUT = aiohttp.ClientTimeout(total=15, connect=8, sock_read=12)
MAX_THUMBNAIL_BYTES = 200_000
MAX_THUMBNAIL_DOWNLOAD_BYTES = 10 * 1024 * 1024
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Mobile Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Referer": "https://rolexcoderz.com/NT/",
    "Origin": "https://rolexcoderz.com",
    "X-Requested-With": "XMLHttpRequest",
}


def _make_document_thumbnail(image_data: bytes) -> BytesIO | None:
    try:
        with Image.open(BytesIO(image_data)) as image:
            image.thumbnail((320, 320), Image.Resampling.LANCZOS)
            if image.mode not in {"RGB", "L"}:
                image = image.convert("RGB")

            for quality in (85, 75, 65, 55, 45):
                thumbnail = BytesIO()
                image.save(thumbnail, format="JPEG", optimize=True, quality=quality)
                if thumbnail.tell() <= MAX_THUMBNAIL_BYTES:
                    thumbnail.name = "thumbnail.jpg"
                    thumbnail.seek(0)
                    return thumbnail
    except (OSError, UnidentifiedImageError, ValueError):
        log.warning("Batch thumbnail is not a supported image; sending without it")
        return None

    log.warning("Batch thumbnail could not be compressed below Telegram's size limit")
    return None


async def _fetch_document_thumbnail(
    session: aiohttp.ClientSession,
    semaphore: asyncio.Semaphore,
    url: str,
) -> BytesIO | None:
    if not isinstance(url, str) or not url.startswith(("http://", "https://")):
        return None
    try:
        async with semaphore:
            async with session.get(url) as response:
                if response.status != 200:
                    log.warning(
                        "Could not fetch batch thumbnail: HTTP %s", response.status
                    )
                    return None
                image_data = await response.content.read(
                    MAX_THUMBNAIL_DOWNLOAD_BYTES + 1
                )
    except (aiohttp.ClientError, asyncio.TimeoutError) as error:
        log.warning("Could not fetch batch thumbnail: %s", error)
        return None

    if len(image_data) > MAX_THUMBNAIL_DOWNLOAD_BYTES:
        log.warning("Batch thumbnail exceeds the download size limit")
        return None
    return _make_document_thumbnail(image_data)


async def _get_json(
    session: aiohttp.ClientSession,
    semaphore: asyncio.Semaphore,
    url: str,
) -> Any:
    for attempt in range(len(RETRY_DELAYS) + 1):
        try:
            async with semaphore:
                async with session.get(url) as response:
                    if response.status in {408, 425, 429} or response.status >= 500:
                        retry_after = response.headers.get("Retry-After")
                        try:
                            delay = (
                                float(retry_after)
                                if retry_after
                                else RETRY_DELAYS[min(attempt, len(RETRY_DELAYS) - 1)]
                            )
                        except ValueError:
                            delay = RETRY_DELAYS[
                                min(attempt, len(RETRY_DELAYS) - 1)
                            ]
                        error = RuntimeError(
                            f"API returned retryable HTTP {response.status}"
                        )
                    elif response.status != 200:
                        raise RuntimeError(f"API returned HTTP {response.status}")
                    else:
                        try:
                            payload = await response.json(content_type=None)
                        except (
                            aiohttp.ContentTypeError,
                            json.JSONDecodeError,
                            UnicodeDecodeError,
                        ) as error:
                            error = RuntimeError(
                                "API returned an invalid JSON response"
                            )
                            delay = RETRY_DELAYS[
                                min(attempt, len(RETRY_DELAYS) - 1)
                            ]
                        else:
                            if (
                                isinstance(payload, dict)
                                and payload.get("success") is False
                                and payload.get("responseCode")
                                in {408, 425, 429, 500, 502, 503, 504}
                            ):
                                error = RuntimeError(
                                    "API returned retryable response code "
                                    f"{payload.get('responseCode')}"
                                )
                                delay = RETRY_DELAYS[
                                    min(attempt, len(RETRY_DELAYS) - 1)
                                ]
                            else:
                                return payload
        except (aiohttp.ClientError, asyncio.TimeoutError) as request_error:
            error = request_error
            delay = RETRY_DELAYS[min(attempt, len(RETRY_DELAYS) - 1)]

        if attempt == len(RETRY_DELAYS):
            raise RuntimeError(
                f"API request failed after {attempt + 1} attempts: {error}"
            ) from error
        log.debug(
            "API request retry %s/%s in %.1fs after error: %s",
            attempt + 1,
            len(RETRY_DELAYS),
            delay,
            error,
        )
        await asyncio.sleep(delay)
    raise RuntimeError("API request failed without a response")


def _normalize_batches(payload: Any) -> list[dict[str, Any]]:
    if not isinstance(payload, dict):
        raise RuntimeError("Batch API returned an unexpected response")

    batches: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for group in ("new", "old"):
        entries = payload.get(group, [])
        if not isinstance(entries, list):
            continue
        for item in entries:
            if not isinstance(item, dict):
                continue
            batch_id = str(item.get("id") or "").strip()
            title = str(item.get("title") or "").strip()
            if not batch_id or not title or batch_id in seen_ids:
                continue
            seen_ids.add(batch_id)
            batches.append({**item, "id": batch_id, "title": title})
    return batches


def _find_nested_value(payload: Any, key_names: tuple[str, ...]) -> str | None:
    wanted = {name.lower() for name in key_names}
    if isinstance(payload, dict):
        for key, value in payload.items():
            if key.lower() in wanted and value is not None and str(value).strip():
                return str(value).strip()
        for value in payload.values():
            result = _find_nested_value(value, key_names)
            if result:
                return result
    elif isinstance(payload, list):
        for value in payload:
            result = _find_nested_value(value, key_names)
            if result:
                return result
    return None


def _select_batches(
    batches: list[dict[str, Any]], selection: str
) -> list[dict[str, Any]]:
    if selection.strip().lower() == "all":
        return batches

    by_id = {str(batch["id"]): batch for batch in batches}
    selected: list[dict[str, Any]] = []
    seen: set[str] = set()
    for token in re.split(r"[\s,]+", selection.strip()):
        if not token:
            continue
        batch = by_id.get(token)
        if batch is None:
            try:
                index = int(token) - 1
            except ValueError:
                continue
            if 0 <= index < len(batches):
                batch = batches[index]
        if batch is not None and str(batch["id"]) not in seen:
            selected.append(batch)
            seen.add(str(batch["id"]))
    return selected


def _batch_list_filename(app_name: str) -> str:
    list_name = app_name.removesuffix(" 2.0 Pro")
    return f"All {list_name} Batches.txt"


def _content_detail_link(payload: Any) -> tuple[str, str] | None:
    if not isinstance(payload, dict):
        return None
    kind = str(payload.get("type") or "").strip().lower()
    url = str(payload.get("url") or "").strip()
    if not url.startswith(("https://", "http://")):
        return None
    if kind in {"pdf", "document"} or url.lower().split("?", 1)[0].endswith(".pdf"):
        return "pdf", url
    if kind in {"video", "hls", "mp4"}:
        return "video", url
    return None


def _natural_title_key(title: str) -> tuple[tuple[int, int | str], ...]:
    return tuple(
        (0, int(part)) if part.isdigit() else (1, part.casefold())
        for part in re.split(r"(\d+)", title)
        if part
    )


def _chapter_from_title(title: str) -> str:
    chapter = re.sub(
        r"\s*(?:\||-|–|:)?\s*(?:L|Lecture)\s*[-.]?\s*\d+\s*$",
        "",
        title,
        flags=re.IGNORECASE,
    )
    return chapter.strip()


def _chapter_group_key(chapter: str) -> str:
    words = re.findall(r"[a-z0-9]+", chapter.casefold())
    return " ".join(
        word[:-1] if word.endswith("s") and not word.endswith("ss") else word
        for word in words
    )


def _is_empty_media_folder(item: dict[str, Any]) -> bool:
    data = item.get("data")
    if not isinstance(data, dict):
        return False
    counts = data.get("content_counts")
    if not isinstance(counts, dict):
        return False

    def count(section: str, keys: tuple[str, ...]) -> int:
        values = counts.get(section)
        if not isinstance(values, dict):
            return 0
        total = 0
        for key in keys:
            try:
                total += int(values.get(key) or 0)
            except (TypeError, ValueError):
                return 1
        return total

    return (
        count("video", ("free", "paid")) == 0
        and count("pdf", ("free", "paid")) == 0
        and count("test", ("free", "paid")) == 0
        and count("folders", ("total", "direct")) == 0
    )


@dataclass(frozen=True)
class _ContentLink:
    subject: str
    chapter: str
    title: str
    kind: str
    url: str


@dataclass(frozen=True)
class _TestExport:
    test_id: str
    test_name: str
    subject: str
    chapter: str
    html_content: str


def _test_duration_seconds(data: dict[str, Any]) -> int:
    for key in ("duration_seconds", "time_limit_seconds", "test_duration_seconds"):
        value = data.get(key)
        if isinstance(value, (int, float)) and value > 0:
            return int(value)

    for key in (
        "duration_minutes",
        "time_limit_minutes",
        "test_duration_minutes",
    ):
        value = data.get(key)
        if isinstance(value, (int, float)) and value > 0:
            return int(value * 60)

    value = data.get("duration") or data.get("time_limit") or data.get("test_duration")
    if isinstance(value, (int, float)) and value > 0:
        return int(value * 60)
    if isinstance(value, str):
        value = value.strip().lower()
        clock = re.fullmatch(r"(\d{1,2}):(\d{2})(?::(\d{2}))?", value)
        if clock:
            hours, minutes, seconds = (int(part or 0) for part in clock.groups())
            return max(1, hours * 3600 + minutes * 60 + seconds)
        amount = re.search(r"\d+(?:\.\d+)?", value)
        if amount:
            number = float(amount.group())
            if any(unit in value for unit in ("sec", "second")):
                return max(1, int(number))
            if any(unit in value for unit in ("hour", "hr")):
                return max(1, int(number * 3600))
            return max(1, int(number * 60))
    return 60 * 60


def _answer_code(question: dict[str, Any], language: dict[str, Any]) -> str:
    answer = next(
        (
            source[key]
            for source in (question, language)
            for key in ("correct_option", "correct_answer", "answer_key")
            if source.get(key) not in (None, "")
        ),
        "",
    )
    answer_text = str(answer).strip().lower()
    for index, label in enumerate(("a", "b", "c", "d", "e"), 1):
        if answer_text in {label, f"option_{label}", f"option{label}", str(index)}:
            return label.upper()
    return ""


def _render_test_html(
    payload: dict[str, Any],
    subject: str,
    chapter: str,
) -> tuple[str, str]:
    data = payload.get("data")
    if not isinstance(data, dict):
        raise RuntimeError("Test API returned an unexpected data object")
    test_name = str(data.get("test_name") or "Test").strip()
    title = html.escape(test_name)
    safe_subject = html.escape(subject)
    safe_chapter = html.escape(chapter)
    duration_seconds = _test_duration_seconds(data)
    sections = data.get("sections")
    sections = sections if isinstance(sections, list) else []
    section_markup: list[str] = []
    question_number = 0

    def render_questions(questions: Any) -> list[str]:
        nonlocal question_number
        markup: list[str] = []
        if not isinstance(questions, list):
            return markup
        for question in questions:
            if not isinstance(question, dict):
                continue
            question_number += 1
            languages = question.get("languages")
            languages = languages if isinstance(languages, dict) else {}
            language = next(
                (
                    value
                    for value in languages.values()
                    if isinstance(value, dict)
                ),
                {},
            )
            question_text = str(language.get("question_text") or "").strip()
            markup.append(
                f'<article class="question" data-correct="{_answer_code(question, language)}">'
                f'<h3>Question {question_number}</h3>'
                f'<div class="prompt">{html.escape(question_text)}</div>'
            )
            options = []
            for key, label in (
                ("option_a", "A"),
                ("option_b", "B"),
                ("option_c", "C"),
                ("option_d", "D"),
                ("option_e", "E"),
            ):
                option = str(language.get(key) or "").strip()
                if option:
                    options.append(
                        f'<li><label><input type="radio" name="q{question_number}" '
                        f'value="{label}"> <b>{label}.</b> {html.escape(option)}</label></li>'
                    )
            if options:
                markup.append(f"<ol class=\"options\">{''.join(options)}</ol>")
            markup.append("</article>")
        return markup

    def render_section(section: dict[str, Any], nested: bool = False) -> None:
        nonlocal question_number
        section_name = str(section.get("section_name") or "").strip()
        if section_name:
            section_markup.append(
                f"<h2>{html.escape(section_name)}</h2>"
                if not nested
                else f"<h3>{html.escape(section_name)}</h3>"
            )
        section_markup.extend(render_questions(section.get("questions")))
        sub_sections = section.get("sub_sections")
        if isinstance(sub_sections, list):
            for sub_section in sub_sections:
                if isinstance(sub_section, dict):
                    render_section(sub_section, nested=True)

    for section in sections:
        if isinstance(section, dict):
            render_section(section)
    if not question_number:
        raise RuntimeError(f"Test {test_name!r} contains no renderable questions")

    html_content = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>
body {{ font: 16px/1.6 Arial, sans-serif; max-width: 900px; margin: 2rem auto; padding: 0 1rem 5rem; color: #202124; }}
h1 {{ margin-bottom: .25rem; }} .meta {{ color: #5f6368; margin-bottom: 1rem; }}
.toolbar {{ position: sticky; top: 0; z-index: 1; display: flex; justify-content: space-between; align-items: center; gap: 1rem; padding: .8rem 1rem; background: #fff; border: 1px solid #dadce0; }}
#timer {{ font-variant-numeric: tabular-nums; color: #b3261e; }}
.question {{ border-top: 1px solid #dadce0; padding: 1rem 0; }}
.prompt {{ white-space: pre-wrap; }} .options {{ list-style: none; padding: 0; }}
.options li {{ margin: .6rem 0; }} .options label {{ display: block; cursor: pointer; }}
.options input {{ margin-right: .5rem; }}
button {{ border: 0; background: #176b55; color: white; padding: .7rem 1rem; cursor: pointer; font: inherit; }}
button:disabled, input:disabled {{ cursor: default; }} #result {{ font-weight: 700; }}
@media (max-width: 600px) {{ body {{ margin: 1rem auto; }} .toolbar {{ padding: .6rem; }} }}
</style>
</head>
<body>
<h1>{title}</h1>
<div class="meta">{safe_subject}{f" &mdash; {safe_chapter}" if safe_chapter else ""}</div>
<div class="toolbar" data-duration-seconds="{duration_seconds}"><strong>Time left: <span id="timer"></span></strong><span id="progress">0/{question_number} answered</span><button id="submit" type="button">Submit test</button></div>
<p id="result" aria-live="polite"></p>
{''.join(section_markup)}
<script>
(() => {{
    const duration = {duration_seconds};
    const questions = [...document.querySelectorAll('.question')];
    const timer = document.getElementById('timer');
    const progress = document.getElementById('progress');
    const result = document.getElementById('result');
    const submit = document.getElementById('submit');
    let remaining = duration;
    let finished = false;
    const updateProgress = () => {{
        const answered = questions.filter(question => question.querySelector('input:checked')).length;
        progress.textContent = `${{answered}}/${{questions.length}} answered`;
    }};
    const renderTimer = () => {{
        const minutes = Math.floor(remaining / 60);
        const seconds = remaining % 60;
        timer.textContent = `${{String(minutes).padStart(2, '0')}}:${{String(seconds).padStart(2, '0')}}`;
    }};
    const finish = (timedOut = false) => {{
        if (finished) return;
        finished = true;
        clearInterval(interval);
        document.querySelectorAll('input[type="radio"]').forEach(input => input.disabled = true);
        submit.disabled = true;
        const answered = questions.filter(question => question.querySelector('input:checked')).length;
        const keyed = questions.filter(question => question.dataset.correct);
        const correct = questions.filter(question => {{
            const answer = question.querySelector('input:checked');
            return question.dataset.correct && answer && answer.value === question.dataset.correct;
        }}).length;
        result.textContent = (timedOut ? 'Time is up. ' : '') +
            (keyed.length ? `Score: ${{correct}}/${{keyed.length}} | ` : '') +
            `Answered: ${{answered}}/${{questions.length}}`;
    }};
    document.querySelectorAll('input[type="radio"]').forEach(input => input.addEventListener('change', updateProgress));
    submit.addEventListener('click', () => finish());
    renderTimer();
    const interval = setInterval(() => {{
        remaining -= 1;
        renderTimer();
        if (remaining <= 0) finish(true);
    }}, 1000);
}})();
</script>
</body>
</html>
"""
    return test_name, html_content


def _build_tests_zip(
        app_name: str,
        exports: list[tuple[str, _TestExport]],
) -> BytesIO:
        archive = BytesIO()
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zip_file:
                for batch_title, test_export in exports:
                        batch_folder = re.sub(r'[<>:"/\\|?*]', "_", batch_title).strip()
                        test_context = " - ".join(
                                part
                                for part in (
                                        test_export.subject,
                                        test_export.chapter,
                                        test_export.test_name,
                                )
                                if part
                        )
                        safe_test_name = re.sub(r'[<>:"/\\|?*]', "_", test_context).strip()
                        safe_test_id = re.sub(
                            r'[<>:"/\\|?*]', "_", test_export.test_id
                        ).strip()
                        filename = f"{safe_test_name or 'Test'} - {safe_test_id}.html"
                        zip_file.writestr(
                                f"{batch_folder or test_export.test_id}/{filename}",
                                test_export.html_content,
                        )
        safe_app_name = re.sub(r'[<>:"/\\|?*]', "_", app_name).strip()
        archive.name = f"{safe_app_name or 'Tests'} - Tests.zip"
        archive.seek(0)
        return archive


def _content_sort_key(
    item: _ContentLink, subject_order: dict[str, int]
) -> tuple[Any, ...]:
    return (
        subject_order[item.subject],
        _natural_title_key(_chapter_group_key(item.chapter)),
        0 if item.kind == "video" else 1,
        _natural_title_key(item.title),
    )


def _api_url(
    api_base: str,
    params: dict[str, str | int],
    rc: str | None,
) -> str:
    query = dict(params)
    if rc:
        query["rc"] = rc
    return f"{api_base}?{urlencode(query)}"


def _find_course_title(payload: Any, course_id: str) -> str | None:
    if isinstance(payload, dict):
        if str(payload.get("id") or payload.get("course_id") or "") == course_id:
            for key in ("title", "name", "course_name", "batch_name"):
                value = payload.get(key)
                if isinstance(value, str) and value.strip():
                    return value.strip()
        for value in payload.values():
            result = _find_course_title(value, course_id)
            if result:
                return result
    elif isinstance(payload, list):
        for value in payload:
            result = _find_course_title(value, course_id)
            if result:
                return result
    return None


async def _fetch_fixed_batches(
    session: aiohttp.ClientSession,
    semaphore: asyncio.Semaphore,
    course_ids: tuple[str, ...],
    api_base: str,
    rc: str | None,
) -> list[dict[str, Any]]:
    async def fetch(course_id: str) -> dict[str, Any]:
        details = await _fetch_batch_details(
            session, semaphore, course_id, api_base, rc
        )
        title = _find_course_title(details, course_id)
        if not title:
            raise RuntimeError(
                f"Could not find the batch name for course ID {course_id}"
            )
        return {
            "id": course_id,
            "title": title,
            "thumbnail": _find_nested_value(details, ("thumbnail", "image")) or "",
        }

    return list(
        await asyncio.gather(*(fetch(course_id) for course_id in course_ids))
    )


def _ordered_content_rows(
    rows: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    indexed_rows = list(enumerate(rows))

    def sort_key(indexed_item):
        index, item = indexed_item
        item_type = str(item.get("type") or "").lower()
        title = str(item.get("title") or "").strip()
        if item_type == "folder" and title.casefold() == "video":
            return 0, (), index
        if item_type == "folder" and title.casefold() == "pdf":
            return 1, (), index
        if item_type == "file":
            return 2, _natural_title_key(title), index
        return 2, (), index

    return [item for _, item in sorted(indexed_rows, key=sort_key)]


async def _fetch_batches(
    session: aiohttp.ClientSession, semaphore: asyncio.Semaphore
) -> list[dict[str, Any]]:
    return _normalize_batches(await _get_json(session, semaphore, BATCHES_URL))


async def _fetch_batch_details(
    session: aiohttp.ClientSession,
    semaphore: asyncio.Semaphore,
    course_id: str,
    api_base: str = CONTENT_API,
    rc: str | None = "nt",
) -> Any:
    url = _api_url(api_base, {"course_id": course_id, "action": "details"}, rc)
    payload = await _get_json(session, semaphore, url)
    if not isinstance(payload, dict) or payload.get("success") is False:
        raise RuntimeError("Batch details API returned an unsuccessful response")
    return payload


async def _fetch_content_page(
    session: aiohttp.ClientSession,
    semaphore: asyncio.Semaphore,
    course_id: str,
    folder_id: str | None,
    page: int,
    api_base: str = CONTENT_API,
    rc: str | None = "nt",
) -> list[dict[str, Any]]:
    params: dict[str, str | int] = {
        "course_id": course_id,
        "action": "content",
        "page": page,
        "limit": PAGE_LIMIT,
    }
    if folder_id:
        params["folder_id"] = folder_id
    payload = await _get_json(
        session, semaphore, _api_url(api_base, params, rc)
    )
    if not isinstance(payload, dict) or payload.get("success") is False:
        raise RuntimeError("Content API returned an unsuccessful response")
    rows = payload.get("data")
    if rows is None and payload.get("responseCode") == 404:
        return []
    if not isinstance(rows, list):
        raise RuntimeError(
            "Content API returned an unexpected response for "
            f"folder {folder_id or 'root'} page {page}: "
            f"code={payload.get('responseCode')}, "
            f"message={payload.get('message')!r}, data={type(rows).__name__}"
        )
    return [row for row in rows if isinstance(row, dict)]


async def _fetch_all_content(
    session: aiohttp.ClientSession,
    semaphore: asyncio.Semaphore,
    course_id: str,
    folder_id: str | None = None,
    api_base: str = CONTENT_API,
    rc: str | None = "nt",
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    previous_page: tuple[str, ...] | None = None
    page = 1
    while True:
        current = await _fetch_content_page(
            session, semaphore, course_id, folder_id, page, api_base, rc
        )
        signature_items = []
        for item in current:
            data = item.get("data")
            data = data if isinstance(data, dict) else {}
            signature_items.append(
                str(item.get("entity_id") or data.get("id") or "")
            )
        signature = tuple(signature_items)
        if current and signature == previous_page:
            raise RuntimeError("Content API repeated a folder page")
        rows.extend(current)
        if len(current) < PAGE_LIMIT:
            return rows
        previous_page = signature
        page += 1


async def _fetch_content_detail(
    session: aiohttp.ClientSession,
    semaphore: asyncio.Semaphore,
    course_id: str,
    item: dict[str, Any],
    api_base: str = CONTENT_API,
    rc: str | None = "nt",
) -> tuple[str, str] | None:
    item_data = item.get("data")
    item_data = item_data if isinstance(item_data, dict) else {}
    content_id = str(item.get("entity_id") or item_data.get("id") or "").strip()
    if not content_id:
        return None

    params = {
        "action": "content_details",
        "content_id": content_id,
        "course_id": course_id,
    }
    vdc_id = str(item_data.get("vdc_id") or "").strip()
    if vdc_id:
        params["vdc_id"] = vdc_id
    payload = await _get_json(
        session, semaphore, _api_url(api_base, params, rc)
    )
    if not isinstance(payload, dict) or payload.get("success") is False:
        raise RuntimeError(f"Content details API failed for item {content_id}")
    return _content_detail_link(payload)


async def _fetch_test_export(
    session: aiohttp.ClientSession,
    semaphore: asyncio.Semaphore,
    item: dict[str, Any],
    subject: str,
    chapter: str,
    api_base: str = CONTENT_API,
    rc: str | None = "nt",
) -> _TestExport:
    item_data = item.get("data")
    item_data = item_data if isinstance(item_data, dict) else {}
    test_id = str(
        item.get("entity_id") or item_data.get("test_id") or item_data.get("id") or ""
    ).strip()
    if not test_id:
        raise RuntimeError("Test item is missing its test ID")
    payload = await _get_json(
        session,
        semaphore,
        _api_url(api_base, {"action": "get_test_data", "test_id": test_id}, rc),
    )
    if not isinstance(payload, dict) or payload.get("success") is False:
        raise RuntimeError(f"Test API failed for test {test_id}")
    test_name, html_content = _render_test_html(payload, subject, chapter)
    return _TestExport(test_id, test_name, subject, chapter, html_content)


async def _walk_content(
    session: aiohttp.ClientSession,
    semaphore: asyncio.Semaphore,
    course_id: str,
    folder_id: str | None,
    subject_name: str,
    chapter_name: str,
    visited_folders: set[str],
    on_subject=None,
    on_chapter=None,
    api_base: str = CONTENT_API,
    rc: str | None = "nt",
) -> tuple[list[_ContentLink], int, int, int, list[_TestExport]]:
    rows = _ordered_content_rows(
        await _fetch_all_content(
            session, semaphore, course_id, folder_id, api_base, rc
        )
    )
    tasks: list[tuple[str, str, Any]] = []

    for item in rows:
        item_type = str(item.get("type") or "").lower()
        title = str(item.get("title") or "Untitled").strip()
        if item_type == "folder":
            data = item.get("data")
            data = data if isinstance(data, dict) else {}
            child_id = str(item.get("entity_id") or data.get("id") or "").strip()
            if (
                not child_id
                or child_id in visited_folders
                or _is_empty_media_folder(item)
            ):
                continue
            visited_folders.add(child_id)

            next_subject = subject_name
            next_chapter = chapter_name
            if not next_subject:
                next_subject = title
                if on_subject:
                    await on_subject(next_subject)
            elif title.lower() not in {"pdf", "video"}:
                next_chapter = (
                    f"{chapter_name} / {title}" if chapter_name else title
                )
                if on_chapter:
                    await on_chapter(next_subject, next_chapter)

            tasks.append(
                (
                    "folder",
                    title,
                    _walk_content(
                        session,
                        semaphore,
                        course_id,
                        child_id,
                        next_subject,
                        next_chapter,
                        visited_folders,
                        on_subject,
                        on_chapter,
                        api_base,
                        rc,
                    ),
                )
            )
        elif item_type == "file":
            tasks.append(
                (
                    "file",
                    title,
                    _fetch_content_detail(
                        session, semaphore, course_id, item, api_base, rc
                    ),
                )
            )
        elif item_type == "test":
            tasks.append(
                (
                    "test",
                    title,
                    _fetch_test_export(
                        session,
                        semaphore,
                        item,
                        subject_name or "General",
                        chapter_name,
                        api_base,
                        rc,
                    ),
                )
            )

    links: list[_ContentLink] = []
    tests: list[_TestExport] = []
    video_count = 0
    pdf_count = 0
    skipped_count = 0
    results = await asyncio.gather(
        *(task for _, _, task in tasks),
        return_exceptions=True,
    )
    for (task_type, title, _), result in zip(tasks, results):
        if isinstance(result, BaseException):
            if not isinstance(result, Exception):
                raise result
            skipped_count += 1
            log.warning(
                "Skipping failed course content %s %r in course %s, folder %s: %s",
                task_type,
                title,
                course_id,
                folder_id or "root",
                result,
            )
            continue
        if task_type == "folder":
            child_links, child_videos, child_pdfs, child_skipped, child_tests = result
            links.extend(child_links)
            video_count += child_videos
            pdf_count += child_pdfs
            skipped_count += child_skipped
            tests.extend(child_tests)
            continue
        if task_type == "test":
            tests.append(result)
            continue
        if result is None:
            continue
        kind, url = result
        links.append(
            _ContentLink(
                subject=subject_name or "General",
                chapter=chapter_name or _chapter_from_title(title),
                title=title,
                kind=kind,
                url=url,
            )
        )
        if kind == "video":
            video_count += 1
        else:
            pdf_count += 1

    return links, video_count, pdf_count, skipped_count, tests


async def _extract_content(
    session: aiohttp.ClientSession,
    semaphore: asyncio.Semaphore,
    course_id: str,
    on_subject=None,
    on_chapter=None,
    api_base: str = CONTENT_API,
    rc: str | None = "nt",
) -> tuple[list[str], int, int, int, list[_TestExport]]:
    root_rows = _ordered_content_rows(
        await _fetch_all_content(
            session, semaphore, course_id, api_base=api_base, rc=rc
        )
    )
    links: list[_ContentLink] = []
    video_count = 0
    pdf_count = 0
    skipped_count = 0
    tests: list[_TestExport] = []
    visited_folders: set[str] = set()
    root_items = [
        item
        for item in root_rows
        if str(item.get("type") or "").lower() in {"folder", "file", "test"}
    ]

    for index, item in enumerate(root_items):
        item_type = str(item.get("type") or "").lower()
        title = str(item.get("title") or "Untitled").strip()
        if item_type == "folder":
            data = item.get("data")
            data = data if isinstance(data, dict) else {}
            folder_id = str(item.get("entity_id") or data.get("id") or "").strip()
            if (
                not folder_id
                or folder_id in visited_folders
                or _is_empty_media_folder(item)
            ):
                continue
            visited_folders.add(folder_id)
            subject_name = title
            if on_subject:
                await on_subject(subject_name)
            try:
                child_links, child_videos, child_pdfs, child_skipped, child_tests = (
                    await _walk_content(
                        session,
                        semaphore,
                        course_id,
                        folder_id,
                        subject_name,
                        "",
                        visited_folders,
                        on_subject,
                        on_chapter,
                        api_base,
                        rc,
                    )
                )
                links.extend(child_links)
                video_count += child_videos
                pdf_count += child_pdfs
                skipped_count += child_skipped
                tests.extend(child_tests)
            except Exception as error:
                skipped_count += 1
                log.exception(
                    "Subject %r failed for course %s",
                    subject_name,
                    course_id,
                )
        elif item_type == "test":
            try:
                tests.append(
                    await _fetch_test_export(
                        session,
                        semaphore,
                        item,
                        "General",
                        "",
                        api_base,
                        rc,
                    )
                )
            except Exception as error:
                skipped_count += 1
                log.warning(
                    "Root test %r failed for course %s: %s",
                    title,
                    course_id,
                    error,
                )
        else:
            try:
                result = await _fetch_content_detail(
                    session, semaphore, course_id, item, api_base, rc
                )
                if result:
                    kind, url = result
                    links.append(
                        _ContentLink(
                            subject="General",
                            chapter=_chapter_from_title(title),
                            title=title,
                            kind=kind,
                            url=url,
                        )
                    )
                    if kind == "video":
                        video_count += 1
                    else:
                        pdf_count += 1
            except Exception as error:
                skipped_count += 1
                log.warning(
                    "Root content %r failed for course %s: %s",
                    title,
                    course_id,
                    error,
                )

        if index < len(root_items) - 1:
            await asyncio.sleep(SUBJECT_PAUSE_SECONDS)

    subject_order = {
        subject: index
        for index, subject in enumerate(dict.fromkeys(link.subject for link in links))
    }
    chapter_names: dict[tuple[str, str], str] = {}
    for link in links:
        key = (link.subject, _chapter_group_key(link.chapter))
        if key not in chapter_names or link.kind == "video":
            chapter_names[key] = link.chapter
    links = [
        _ContentLink(
            subject=link.subject,
            chapter=chapter_names[(link.subject, _chapter_group_key(link.chapter))],
            title=link.title,
            kind=link.kind,
            url=link.url,
        )
        for link in links
    ]
    links.sort(key=lambda item: _content_sort_key(item, subject_order))
    lines = [
        format_content_line(link.subject, link.chapter, link.title, link.url)
        for link in links
    ]
    return lines, video_count, pdf_count, skipped_count, tests


async def process_next_topper_pro(
    bot: Client,
    message: Message,
    user_id: int,
    *,
    app_name: str = "Next Topper Pro",
    api_base: str = CONTENT_API,
    rc: str | None = "nt",
    fixed_batch_ids: tuple[str, ...] | None = None,
):
    connector = aiohttp.TCPConnector(limit=REQUEST_LIMIT)
    semaphore = asyncio.Semaphore(REQUEST_LIMIT)
    async with aiohttp.ClientSession(
        connector=connector, headers=HEADERS, timeout=TIMEOUT
    ) as session:
        editable = None
        try:
            editable = await message.reply_text(
                f"⏳ <b>{html.escape(app_name)} — batches fetch ho rahi hain...</b>",
                parse_mode=ParseMode.HTML,
            )
            batches = (
                await _fetch_fixed_batches(
                    session, semaphore, fixed_batch_ids, api_base, rc
                )
                if fixed_batch_ids
                else await _fetch_batches(session, semaphore)
            )
            if not batches:
                await editable.edit(
                    f"❌ <b>Koi {html.escape(app_name)} batch nahi mila.</b>",
                    parse_mode=ParseMode.HTML,
                )
                return

            batch_lines = [
                app_name,
                "",
                "BATCH ID ➤ BATCH NAME",
                "",
            ]
            for batch in batches:
                batch_lines.extend(
                    [f"{batch['id']} - {batch['title']}", ""]
                )
            batch_lines.extend(
                ["For All Extraction -", ",".join(b["id"] for b in batches)]
            )

            batch_file = BytesIO("\n".join(batch_lines).encode("utf-8"))
            batch_file.name = _batch_list_filename(app_name)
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

            selected = _select_batches(batches, selection)
            if not selected:
                await message.reply_text(
                    "❌ <b>Selection samajh nahi aayi.</b> Batch ID, number, ya "
                    "<code>all</code> bhejein.",
                    parse_mode=ParseMode.HTML,
                )
                return

            all_test_exports: list[tuple[str, _TestExport]] = []
            for index, batch in enumerate(selected, 1):
                course_id = batch["id"]
                batch_title = batch["title"]
                status_message = await message.reply_text(
                    f"<b>Extracting From:</b> "
                    f"<i>{html.escape(batch_title, quote=False)} 📥</i>",
                    parse_mode=ParseMode.HTML,
                )
                reporter = ProgressReporter(
                    status_message, logger=log, parse_mode=ParseMode.HTML
                )
                reporter.start()
                try:
                    details = await _fetch_batch_details(
                        session, semaphore, course_id, api_base, rc
                    )
                    mrp = _find_nested_value(details, ("mrp",))
                    thumbnail = (
                        _find_nested_value(details, ("thumbnail", "image"))
                        or str(batch.get("thumbnail") or "").strip()
                    )
                    document_thumbnail = (
                        await _fetch_document_thumbnail(
                            session, semaphore, thumbnail
                        )
                        if thumbnail.startswith(("http://", "https://"))
                        else None
                    )

                    async def update_subject(subject: str):
                        await reporter.update(
                            f"<b>Extracting From:</b> "
                            f"<i>{html.escape(batch_title, quote=False)} ➣ "
                            f"{html.escape(subject, quote=False)} 📥</i>"
                        )

                    async def update_chapter(subject: str, chapter: str):
                        await reporter.update(
                            f"<b>Extracting From:</b> "
                            f"<i>{html.escape(batch_title, quote=False)} ➣ "
                            f"{html.escape(subject, quote=False)} ➣ "
                            f"{html.escape(chapter, quote=False)} 📥</i>"
                        )

                    (
                        raw_lines,
                        video_count,
                        pdf_count,
                        skipped_count,
                        test_exports,
                    ) = await _extract_content(
                        session,
                        semaphore,
                        course_id,
                        on_subject=update_subject,
                        on_chapter=update_chapter,
                        api_base=api_base,
                        rc=rc,
                    )
                    if not raw_lines and not test_exports:
                        await message.reply_text(
                            f"⚠️ <b>No video/PDF links or tests found:</b> "
                            f"<code>{html.escape(batch_title)}</code>"
                            + (
                                f"\nAPI errors/skipped folders or files: {skipped_count}"
                                if skipped_count
                                else ""
                            ),
                            parse_mode=ParseMode.HTML,
                        )
                        continue

                    caption = (
                        f"<code>{html.escape(app_name)} - {html.escape(batch_title)}</code>\n\n"
                        f"🆔 Batch ID : <code>{html.escape(course_id)}</code>\n\n"
                        f"💸 Price : <code>₹{html.escape(mrp or 'N/A')}</code>\n\n"
                        f"🎬 Videos: {video_count} | 📁 Docs: {pdf_count}"
                        + (f" | 📝 Tests: {len(test_exports)}" if test_exports else "")
                    )
                    if skipped_count:
                        caption += f"\n⚠️ Skipped API items/folders: {skipped_count}"

                    if raw_lines:
                        output_lines = list(raw_lines)
                        if thumbnail:
                            output_lines.append(f"Batch thumbnail: {thumbnail}")
                        output = BytesIO("\n".join(output_lines).encode("utf-8"))
                        safe_name = re.sub(
                            r'[<>:"/\\|?*]', "_", batch_title
                        ).strip()
                        output_name = f"{app_name} - {safe_name or course_id}.txt"
                        output.name = output_name
                        await message.reply_document(
                            document=output,
                            file_name=output_name,
                            caption=caption,
                            thumb=document_thumbnail,
                            parse_mode=ParseMode.HTML,
                        )
                        try:
                            output.seek(0)
                            if document_thumbnail:
                                document_thumbnail.seek(0)
                            await bot.send_document(
                                chat_id=PREMIUM_LOGS,
                                document=output,
                                file_name=output_name,
                                caption=caption,
                                thumb=document_thumbnail,
                                parse_mode=ParseMode.HTML,
                            )
                        except Exception as error:
                            log.warning(
                                "Could not forward %s batch %s to premium logs: %s",
                                app_name,
                                course_id,
                                error,
                            )

                    all_test_exports.extend(
                        (batch_title, test_export) for test_export in test_exports
                    )
                except Exception as error:
                    log.exception("%s batch %s extraction failed", app_name, course_id)
                    await message.reply_text(
                        f"❌ <b>{html.escape(batch_title)} extract nahi hua:</b> "
                        f"<code>{html.escape(str(error))}</code>",
                        parse_mode=ParseMode.HTML,
                    )
                finally:
                    await reporter.close()
                    try:
                        await status_message.delete()
                    except Exception as error:
                        log.debug("Could not remove extraction status message: %s", error)

                if index < len(selected):
                    await asyncio.sleep(1)

            if all_test_exports:
                tests_archive = _build_tests_zip(app_name, all_test_exports)
                await message.reply_document(
                    document=tests_archive,
                    file_name=tests_archive.name,
                    caption=(
                        f"📝 {len(all_test_exports)} tests HTML me, ek ZIP file ke andar."
                    ),
                )
                try:
                    tests_archive.seek(0)
                    await bot.send_document(
                        chat_id=PREMIUM_LOGS,
                        document=tests_archive,
                        file_name=tests_archive.name,
                        caption=f"{app_name}: {len(all_test_exports)} tests",
                    )
                except Exception as error:
                    log.warning(
                        "Could not forward %s tests ZIP to premium logs: %s",
                        app_name,
                        error,
                    )

        except Exception as error:
            log.exception("%s extraction failed", app_name)
            error_message = (
                f"❌ <b>{html.escape(app_name)} API error:</b> "
                f"<code>{html.escape(str(error))}</code>"
            )
            if editable:
                try:
                    await editable.edit(error_message, parse_mode=ParseMode.HTML)
                except Exception:
                    await message.reply_text(error_message, parse_mode=ParseMode.HTML)
            else:
                await message.reply_text(error_message, parse_mode=ParseMode.HTML)
