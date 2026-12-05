"""Public batch-list extractor for the Apna College library."""

import asyncio
import html
import json
import logging
import re
from html.parser import HTMLParser
from io import BytesIO
from urllib.parse import urlparse

import aiohttp
from pyrogram import Client, filters
from pyrogram.enums import ParseMode
from pyrogram.errors import FloodWait
from pyrogram.types import Message

from config import PREMIUM_LOGS
from Extractor.modules.next_topper_pro import _fetch_document_thumbnail

try:
    from pyromod.exceptions import ListenerTimeout
except ImportError:
    try:
        from pyromod.listen import ListenerTimeout
    except ImportError:
        class ListenerTimeout(Exception):
            pass

log = logging.getLogger(__name__)
BASE_URL = "https://coursaa-main.vercel.app"
TIMEOUT = aiohttp.ClientTimeout(total=60, connect=15)
MAX_CONCURRENT_REQUESTS = 8
BATCH_SEND_INTERVAL_SECONDS = 10


class _PageLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []
        self._href = None
        self._text = []
        self._title = []
        self._in_title = False
        self._thumbnail = ""

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "a":
            self._href = attrs.get("href")
            self._text = []
            self._title = []
            self._thumbnail = ""
        elif self._href and tag in ("h2", "h3"):
            self._in_title = True
        elif self._href and tag == "img":
            self._thumbnail = attrs.get("src") or attrs.get("data-src") or ""

    def handle_data(self, data):
        if self._href:
            self._text.append(data)
            if self._in_title:
                self._title.append(data)

    def handle_endtag(self, tag):
        if tag in ("h2", "h3"):
            self._in_title = False
        elif tag == "a" and self._href:
            title = " ".join(" ".join(self._title or self._text).split())
            self.links.append((self._href, title, self._thumbnail))
            self._href = None
            self._in_title = False


class _ScriptCollector(HTMLParser):
    def __init__(self):
        super().__init__()
        self._in_script = False
        self._parts = []
        self.scripts = []

    def handle_starttag(self, tag, attrs):
        if tag == "script":
            self._in_script = True
            self._parts = []

    def handle_data(self, data):
        if self._in_script:
            self._parts.append(data)

    def handle_endtag(self, tag):
        if tag == "script" and self._in_script:
            self.scripts.append("".join(self._parts))
            self._in_script = False


def _internal_path(href: str) -> str:
    parsed = urlparse(href or "")
    if parsed.netloc and parsed.netloc.lower() != "coursaa-main.vercel.app":
        return ""
    return parsed.path.rstrip("/")


def _parse_coursaa_course_content(page: str) -> dict[str, dict[str, str]]:
    parser = _ScriptCollector()
    parser.feed(page)
    decoder = json.JSONDecoder()

    for script in parser.scripts:
        match = re.search(r"self\.__next_f\.push\((\[.*\])\)", script, re.S)
        if not match:
            continue
        try:
            payload = json.loads(match.group(1))
        except json.JSONDecodeError:
            continue
        if len(payload) < 2 or not isinstance(payload[1], str):
            continue

        serialized = payload[1]
        content_index = serialized.find('"content":')
        if content_index < 0:
            continue
        try:
            content, _ = decoder.raw_decode(
                serialized[content_index + len('"content":'):]
            )
        except json.JSONDecodeError:
            continue
        sections = content.get("sections") if isinstance(content, dict) else None
        if not isinstance(sections, list):
            continue

        lectures = {}
        for section in sections:
            if not isinstance(section, dict):
                continue
            heading = str(section.get("title") or "").strip()
            lessons = section.get("lessons") or []
            if not heading or not isinstance(lessons, list):
                continue
            for lesson in lessons:
                if not isinstance(lesson, dict) or lesson.get("type") != "video":
                    continue
                lesson_id = str(lesson.get("id") or "").strip()
                title = str(lesson.get("title") or "").strip()
                url = str(lesson.get("url") or "").strip()
                if urlparse(url).hostname == "fast.wistia.com":
                    url = re.sub(r"\.m3u8m(?=([?#]|$))", ".m3u8", url, flags=re.I)
                if lesson_id and title and url:
                    lectures[lesson_id] = {
                        "heading": heading,
                        "title": title,
                        "url": url,
                    }
        return lectures
    raise ValueError("Could not find course lesson data on the Coursaa page.")


async def _get_coursaa_lectures(
    session: aiohttp.ClientSession,
    batch: dict,
) -> dict[str, dict[str, str]]:
    slug = str(batch.get("slug") or batch.get("id") or "").strip()
    if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", slug):
        raise ValueError(f"Invalid Coursaa course slug: {slug}")
    page = await _get_text(session, f"{BASE_URL}/courses/{slug}")
    return _parse_coursaa_course_content(page)


async def _get_text(session: aiohttp.ClientSession, url: str) -> str:
    async with session.get(url, timeout=TIMEOUT) as response:
        if response.status != 200:
            raise RuntimeError(f"Request failed with HTTP {response.status}: {url}")
        return await response.text()


async def _send_document_with_flood_wait(send_document, *args, **kwargs):
    while True:
        document = kwargs.get("document")
        if hasattr(document, "seek"):
            document.seek(0)
        thumbnail = kwargs.get("thumb")
        if hasattr(thumbnail, "seek"):
            thumbnail.seek(0)
        try:
            return await send_document(*args, **kwargs)
        except FloodWait as error:
            wait_seconds = max(1, error.value)
            log.warning("Telegram FloodWait while sending Apna College TXT: %s seconds", wait_seconds)
            await asyncio.sleep(wait_seconds)


async def fetch_apna_batches(session: aiohttp.ClientSession) -> list[dict]:
    root = await _get_text(session, f"{BASE_URL}/")
    root_links = _PageLinks()
    root_links.feed(root)
    category_slugs = sorted({
        match.group(1)
        for href, _, _ in root_links.links
        if (match := re.fullmatch(r"/category/([a-z0-9-]+)", _internal_path(href)))
    })
    if not category_slugs:
        raise RuntimeError("Could not find categories on the Coursaa homepage.")

    semaphore = asyncio.Semaphore(MAX_CONCURRENT_REQUESTS)

    async def get_category_courses(category_slug):
        async with semaphore:
            page = await _get_text(session, f"{BASE_URL}/category/{category_slug}")
        links = _PageLinks()
        links.feed(page)
        courses = []
        for href, title, thumbnail in links.links:
            path = _internal_path(href)
            match = re.fullmatch(r"/(?:courses|batches)/([a-z0-9-]+)", path)
            if not match:
                continue
            slug = match.group(1)
            courses.append({
                "id": slug,
                "slug": slug,
                "name": title or slug.replace("-", " ").title(),
                "categories": [category_slug],
                "thumbnail": thumbnail,
                "originalPrice": "N/A",
            })
        return courses

    category_courses = await asyncio.gather(
        *(get_category_courses(slug) for slug in category_slugs),
        return_exceptions=True,
    )
    batches = {}
    for category_slug, courses in zip(category_slugs, category_courses):
        if isinstance(courses, Exception):
            log.warning(
                "Could not fetch Coursaa category %s: %s", category_slug, courses
            )
            continue
        for course in courses:
            existing = batches.get(course["id"])
            if existing:
                if not existing.get("thumbnail") and course.get("thumbnail"):
                    existing["thumbnail"] = course["thumbnail"]
                existing["categories"].extend(
                    category for category in course["categories"]
                    if category not in existing["categories"]
                )
            else:
                batches[course["id"]] = course
    if not batches:
        raise RuntimeError("Coursaa categories did not contain any courses.")
    return list(batches.values())


def _batch_categories(batch: dict) -> list[str]:
    return list(batch.get("categories") or [])


def _parse_selection(selection: str, batches: list[dict]) -> list[dict]:
    selection = selection.strip().lower()
    if selection == "all":
        selected = []
        seen = set()
        for batch in batches:
            batch_id = str(batch["id"])
            if batch_id not in seen:
                selected.append(batch)
                seen.add(batch_id)
        return selected

    selected = []
    seen = set()
    for token in re.split(r"[\s,]+", selection):
        if not token:
            continue
        match = None
        if token.isdigit():
            index = int(token) - 1
            if 0 <= index < len(batches):
                match = batches[index]
        if match is None:
            match = next(
                (
                    batch
                    for batch in batches
                    if str(batch["id"]).casefold() == token.casefold()
                ),
                None,
            )
        matches = [match] if match else [
            batch for batch in batches
            if token.casefold() in {
                category.casefold() for category in _batch_categories(batch)
            }
        ]
        for batch in matches:
            if str(batch["id"]) not in seen:
                selected.append(batch)
                seen.add(str(batch["id"]))
    return selected


def _format_batch_content(
    batch: dict,
    course_lectures: dict[str, dict[str, str]],
) -> tuple[list[str], int, int, int]:
    lines = []
    current_heading = None
    heading_lecture_count = 0

    for lecture in course_lectures.values():
        heading = lecture["heading"]
        if heading != current_heading:
            current_heading = heading
            heading_lecture_count = 0
        heading_lecture_count += 1
        title = lecture["title"]
        lines.append(
            f"[ {heading} ] ( {title} ) {title} "
            f"Lecture {heading_lecture_count} : {lecture['url']}"
        )
    video_count = len(lines)
    thumbnail = str(batch.get("thumbnail") or "").strip()
    if thumbnail:
        lines.append(f"batch thumbnail: {thumbnail}")
    return lines, video_count, 0, 0


def _output_filename(batch_name: str) -> str:
    safe_name = re.sub(r'[<>:"/\\|?*]', "_", batch_name).strip()
    return f"Apna College - {safe_name or 'batch'}.txt"


def _format_caption(
    batch: dict, video_count: int, pdf_count: int, thumbnail_url: str = ""
) -> str:
    batch_name = html.escape(str(batch["name"]))
    batch_id = html.escape(str(batch["id"]))
    batch_price = html.escape(str(batch.get("originalPrice", "N/A")))
    thumbnail_link = (
        f' | <a href="{html.escape(thumbnail_url, quote=True)}">🖼</a>'
        if thumbnail_url.startswith(("http://", "https://"))
        else ""
    )
    return (
        f"<code>Apna College - {batch_name}</code>\n\n"
        f"🆔 Batch ID : <code>{batch_id}</code>\n\n"
        f"💸 Price : <code>{batch_price}</code>\n\n"
        f"🎬 Videos: {video_count} | 📁 Docs: {pdf_count}{thumbnail_link}"
    )


async def process_apnacollege(bot: Client, message: Message, user_id: int):
    async with aiohttp.ClientSession(
        connector=aiohttp.TCPConnector(limit=MAX_CONCURRENT_REQUESTS)
    ) as session:
        progress = await message.reply_text(
            "⏳ <b>Apna College — public batch list fetch ho rahi hai...</b>",
            parse_mode=ParseMode.HTML,
        )
        try:
            batches = await fetch_apna_batches(session)
            if not batches:
                raise RuntimeError("The public batch list is empty.")

            list_lines = [
                "Coursaa — Apna College Courses",
                "",
                "CATEGORY ➤ COURSE SLUG ➤ COURSE NAME",
                "",
            ]
            for index, batch in enumerate(batches, start=1):
                categories = ", ".join(batch.get("categories") or [])
                list_lines.append(
                    f"{index}. {categories} - {batch['id']} - {batch['name']}"
                )
                list_lines.append("")
            list_lines.extend(
                ["For All Extraction - ", ",".join(batch["id"] for batch in batches)]
            )
            batch_list = BytesIO("\n".join(list_lines).encode("utf-8"))
            batch_list.name = "All Apna College Batches.txt"

            await progress.delete()
            await message.reply_document(
                document=batch_list,
                file_name=batch_list.name,
                caption=(
                    f"{len(batches)} courses from Coursaa categories. Send category "
                    "slug, course number/slug, or <code>all</code>."
                ),
                parse_mode=ParseMode.HTML,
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
                await message.reply_text("⏰ <b>Timeout!</b>", parse_mode=ParseMode.HTML)
                return

            selected = _parse_selection(selection, batches)
            if not selected:
                await message.reply_text(
                    "❌ <b>Invalid selection.</b> Batch number ya ID bhejo.",
                    parse_mode=ParseMode.HTML,
                )
                return

            for batch_index, batch in enumerate(selected):
                course_lectures = await _get_coursaa_lectures(session, batch)
                lines, video_count, pdf_count, skipped_count = _format_batch_content(
                    batch,
                    course_lectures,
                )
                batch_name = html.escape(str(batch["name"]))
                batch_id = html.escape(str(batch["id"]))
                if not lines:
                    await message.reply_text(
                        f"⚠️ <b>No linked lectures or PDFs found:</b> "
                        f"<code>{batch_name}</code>",
                        parse_mode=ParseMode.HTML,
                    )
                    continue

                filename = _output_filename(str(batch["name"]))
                output = BytesIO("\n".join(lines).encode("utf-8"))
                output.name = filename
                batch_thumbnail_url = str(batch.get("thumbnail") or "").strip()
                caption = _format_caption(
                    batch, video_count, pdf_count, batch_thumbnail_url
                )
                batch_thumbnail = await _fetch_document_thumbnail(
                    session,
                    asyncio.Semaphore(1),
                    batch_thumbnail_url,
                )
                await _send_document_with_flood_wait(
                    message.reply_document,
                    document=output,
                    file_name=output.name,
                    caption=caption,
                    parse_mode=ParseMode.HTML,
                    thumb=batch_thumbnail,
                )
                if PREMIUM_LOGS:
                    await _send_document_with_flood_wait(
                        bot.send_document,
                        PREMIUM_LOGS,
                        document=output,
                        file_name=output.name,
                        caption=caption,
                        parse_mode=ParseMode.HTML,
                        force_document=True,
                        thumb=batch_thumbnail,
                    )
                if batch_index < len(selected) - 1:
                    await asyncio.sleep(BATCH_SEND_INTERVAL_SECONDS)
        except Exception as error:
            log.exception("Apna College extraction failed")
            await message.reply_text(
                f"❌ <b>Apna College error:</b> "
                f"<code>{html.escape(str(error))}</code>",
                parse_mode=ParseMode.HTML,
            )
        finally:
            try:
                await progress.delete()
            except Exception:
                log.debug("Could not delete Apna College progress message.")
