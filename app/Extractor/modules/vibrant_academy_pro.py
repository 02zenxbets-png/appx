import asyncio
import base64
import html
import logging
import re
import time
from io import BytesIO
from typing import Any
from urllib.parse import urlencode, urlsplit

import aiohttp
from Crypto.Cipher import AES
from Crypto.Util.Padding import unpad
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

VB_API = "https://api.learnbyakp.site"
VB_VIDEO_URL = "https://learnbyakp.onrender.com/video"
VB_REQUEST_LIMIT = 2
VB_MIN_REQUEST_INTERVAL = 0.35
VB_COURSE_PAUSE_SECONDS = 2
VB_PDF_KEY = b"638udh3829162018"
VB_PDF_IV = b"fedcba9876543210"
_VB_REQUEST_LOCK = asyncio.Lock()
_VB_LAST_REQUEST_AT = 0.0

VB_COURSES = [
    {
        "id": "8",
        "title": "JEE 2028: 11th Class OG KOTA BATCH",
        "class_level": "11",
        "thumbnail": (
            "https://appx-content-v2.classx.co.in/paid_course3/"
            "2026-03-20-0_7755858005992874.jpeg"
        ),
    },
    {
        "id": "10",
        "title": "JEE 2027: 12th Class OG KOTA Batch",
        "class_level": "12",
        "thumbnail": (
            "https://appx-content-v2.classx.co.in/paid_course3/"
            "2026-03-20-0_1711192735086824.jpeg"
        ),
    },
    {
        "id": "35",
        "title": "JEE 2028: 11th Class P2 Batch",
        "class_level": "11",
        "thumbnail": (
            "https://appx-content-v2.classx.co.in/paid_course3/"
            "2026-06-28-0_5171654847118846.png"
        ),
    },
    {
        "id": "36",
        "title": "JEE 2027: 12th Class A2 Batch",
        "class_level": "12",
        "thumbnail": (
            "https://appx-content-v2.classx.co.in/paid_course3/"
            "2026-06-10-0_5680222141996314.png"
        ),
    },
    {
        "id": "7",
        "title": "Free Resources",
        "class_level": "11",
        "thumbnail": (
            "https://appx-content-v2.classx.co.in/paid_course3/"
            "2026-03-15-0_9931362198126962.jpeg"
        ),
    },
]


def _format_course_list(courses: list[dict[str, str]]) -> list[str]:
    lines = ["Vibrant Academy Pro", "", "COURSE ID ➤ COURSE NAME", ""]
    lines.extend(f"{course['id']} - {course['title']}" for course in courses)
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
    url: str,
) -> Any:
    global _VB_LAST_REQUEST_AT
    async with _VB_REQUEST_LOCK:
        now = time.monotonic()
        delay = VB_MIN_REQUEST_INTERVAL - (now - _VB_LAST_REQUEST_AT)
        if delay > 0:
            await asyncio.sleep(delay)
        _VB_LAST_REQUEST_AT = time.monotonic()
    return await _get_json(session, semaphore, url)


async def _fetch_folder_page(
    session: aiohttp.ClientSession,
    semaphore: asyncio.Semaphore,
    course: dict[str, str],
    parent_id: str,
    start: int,
) -> tuple[list[dict[str, Any]], int]:
    query = urlencode(
        {
            "course_id": course["id"],
            "parent_id": parent_id,
            "start": str(start),
        }
    )
    url = (
        f"{VB_API}/vb/{course['class_level']}/get/folder_contentsv3?"
        f"{query}"
    )
    payload = await _fetch_json(session, semaphore, url)
    if not isinstance(payload, dict) or payload.get("status") != 200:
        raise RuntimeError(
            f"Vibrant Academy folder API failed for parent {parent_id}"
        )
    data = payload.get("data")
    if not isinstance(data, list):
        raise RuntimeError(
            f"Vibrant Academy folder API returned invalid data for {parent_id}"
        )
    total = payload.get("total")
    if not isinstance(total, int) or total < 0:
        total = len(data)
    return [item for item in data if isinstance(item, dict)], total


async def _fetch_folder_contents(
    session: aiohttp.ClientSession,
    semaphore: asyncio.Semaphore,
    course: dict[str, str],
    parent_id: str,
) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    start = 0

    while True:
        page, remaining_total = await _fetch_folder_page(
            session, semaphore, course, parent_id, start
        )
        if not page:
            break
        for item in page:
            item_id = str(item.get("id") or "").strip()
            if item_id and item_id in seen_ids:
                continue
            if item_id:
                seen_ids.add(item_id)
            entries.append(item)
        if len(page) >= remaining_total:
            break
        start += len(page)

    return entries


def _http_url(value: Any) -> str:
    url = str(value or "").strip()
    return url if url.startswith(("http://", "https://")) else ""


def _decrypt_pdf_url(value: Any) -> str:
    encrypted = str(value or "").strip()
    if not encrypted:
        return ""
    if _http_url(encrypted):
        return encrypted
    encoded = encrypted.split(":", 1)[0].strip()
    try:
        ciphertext = base64.b64decode(encoded, validate=True)
        cipher = AES.new(VB_PDF_KEY, AES.MODE_CBC, VB_PDF_IV)
        plaintext = unpad(cipher.decrypt(ciphertext), AES.block_size)
        return plaintext.decode("utf-8").strip()
    except (ValueError, UnicodeDecodeError) as error:
        raise RuntimeError("Could not decode a Vibrant Academy PDF URL") from error


def _pdf_urls(item: dict[str, Any], fields: tuple[str, ...]) -> list[str]:
    urls: list[str] = []
    for key in fields:
        encrypted_link = str(item.get(key) or "").strip()
        if not encrypted_link:
            continue
        decoded_link = _decrypt_pdf_url(encrypted_link)
        if not _http_url(decoded_link):
            continue
        try:
            if urlsplit(decoded_link).path.lower().endswith(".pdf"):
                if decoded_link not in urls:
                    urls.append(decoded_link)
        except ValueError:
            continue
    return urls


def _pdf_url(item: dict[str, Any]) -> str:
    urls = _pdf_urls(item, ("file_link", "pdf_link", "pdf_link2"))
    return urls[0] if urls else ""


def _video_url(course: dict[str, str], item: dict[str, Any]) -> str:
    content_id = str(item.get("id") or "").strip()
    if not content_id:
        return ""
    return (
        f"{VB_VIDEO_URL}/{course['id']}/{content_id}/"
        f"{course['class_level']}"
    )


def _class_notes_api_url(course: dict[str, str], parent_id: str) -> str:
    query = urlencode(
        {
            "course_id": course["id"],
            "parent_id": parent_id,
            "start": "0",
        }
    )
    return (
        f"{VB_API}/vb/{course['class_level']}/get/folder_contentsv3?"
        f"{query}"
    )


def _format_folder_prefix(folder_path: tuple[str, ...]) -> str:
    if not folder_path:
        return ""
    display_path = tuple(
        name.replace("N Avasthi Sir (PC)", "N Avasthi (PC)")
        for name in folder_path
    )
    if len(display_path) == 1:
        return f"[{display_path[0]}] "
    ancestors = " - ".join(display_path[:-1])
    return f"[{ancestors}] ( {display_path[-1]}) "


def _append_course_thumbnail(
    lines: list[str], thumbnail_url: str
) -> list[str]:
    output = list(lines)
    if thumbnail_url:
        output.append(f"batch thumbnail: {thumbnail_url}")
    return output


async def _extract_course_lines(
    session: aiohttp.ClientSession,
    semaphore: asyncio.Semaphore,
    course: dict[str, str],
) -> tuple[list[str], int, int]:
    visited_folders: set[str] = set()
    seen_class_notes_urls: set[str] = set()

    async def walk(
        parent_id: str,
        folder_path: tuple[str, ...],
    ) -> tuple[list[str], int, int]:
        if parent_id in visited_folders:
            return [], 0, 0
        visited_folders.add(parent_id)
        entries = await _fetch_folder_contents(
            session, semaphore, course, parent_id
        )
        child_folders = [
            item
            for item in entries
            if str(item.get("material_type") or "").strip().upper()
            == "FOLDER"
        ]
        child_lines_by_id = {}
        for folder in child_folders:
            folder_id = str(folder.get("id") or "").strip()
            if not folder_id:
                continue
            child_lines_by_id[folder_id] = await walk(
                folder_id,
                (*folder_path, str(folder.get("Title") or "Folder").strip()),
            )

        lines: list[str] = []
        video_count = 0
        pdf_count = 0

        for item in entries:
            item_type = str(item.get("material_type") or "").strip().upper()
            title = str(item.get("Title") or "Untitled").strip()
            if item_type == "FOLDER":
                nested = child_lines_by_id.get(str(item.get("id") or "").strip())
                if nested:
                    nested_lines, nested_videos, nested_pdfs = nested
                    lines.extend(nested_lines)
                    video_count += nested_videos
                    pdf_count += nested_pdfs
                continue

            prefix = _format_folder_prefix(folder_path)
            if item_type == "VIDEO":
                url = _video_url(course, item)
                if url:
                    lines.append(f"{prefix}{title} : {url}")
                    video_count += 1
                if _pdf_urls(item, ("pdf_link", "pdf_link2")):
                    class_notes_url = _class_notes_api_url(course, parent_id)
                    if class_notes_url not in seen_class_notes_urls:
                        seen_class_notes_urls.add(class_notes_url)
                        lines.append(
                            f"{prefix}Class Notes : {class_notes_url}"
                        )
                        pdf_count += 1
            elif item_type == "PDF":
                pdf_url = _pdf_url(item)
                if pdf_url:
                    api_url = _class_notes_api_url(course, parent_id)
                    lines.append(f"{prefix}{title} : {api_url}")
                    pdf_count += 1

        return lines, video_count, pdf_count

    return await walk("-1", ())


async def process_vibrant_academy_pro(
    bot: Client,
    message: Message,
    user_id: int,
):
    connector = aiohttp.TCPConnector(limit=VB_REQUEST_LIMIT)
    semaphore = asyncio.Semaphore(VB_REQUEST_LIMIT)
    headers = {
        "Accept": "application/json",
        "User-Agent": HEADERS["User-Agent"],
        "Referer": "https://vbstudyhulk.vercel.app/",
    }
    async with aiohttp.ClientSession(
        connector=connector, headers=headers, timeout=TIMEOUT
    ) as session:
        status = None
        try:
            status = await message.reply_text(
                "⏳ <b>Vibrant Academy Pro — courses fetch ho rahe hain...</b>",
                parse_mode=ParseMode.HTML,
            )
            courses = VB_COURSES
            course_file = BytesIO(
                "\n".join(_format_course_list(courses)).encode("utf-8")
            )
            course_file.name = "All Vibrant Academy Pro Courses.txt"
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
                title = course["title"]
                status = await message.reply_text(
                    f"<b>Extracting:</b> <i>{html.escape(title)} 📥</i>",
                    parse_mode=ParseMode.HTML,
                )
                try:
                    lines, video_count, pdf_count = await _extract_course_lines(
                        session, semaphore, course
                    )
                    if not lines:
                        await message.reply_text(
                            f"⚠️ <b>Koi lecture/PDF nahi mila:</b> "
                            f"<code>{html.escape(title)}</code>",
                            parse_mode=ParseMode.HTML,
                        )
                        continue

                    output_lines = _append_course_thumbnail(
                        lines, course["thumbnail"]
                    )
                    output = BytesIO(
                        ("\n".join(output_lines) + "\n").encode("utf-8")
                    )
                    safe_title = re.sub(r'[<>:"/\\|?*]', "_", title).strip()
                    filename = f"Vibrant Academy - {safe_title or course_id}.txt"
                    output.name = filename
                    caption = (
                        f"<code>Vibrant Academy Pro - {html.escape(title)}</code>\n\n"
                        f"🎬 Videos: {video_count} | 📄 PDFs: {pdf_count}"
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
                            "Could not forward Vibrant Academy course %s to premium logs: %s",
                            course_id,
                            error,
                        )
                except Exception as error:
                    log.exception(
                        "Vibrant Academy course %s extraction failed", course_id
                    )
                    await message.reply_text(
                        f"❌ <b>{html.escape(title)} extract nahi hua:</b> "
                        f"<code>{html.escape(str(error))}</code>",
                        parse_mode=ParseMode.HTML,
                    )
                finally:
                    try:
                        await status.delete()
                    except Exception as error:
                        log.debug(
                            "Could not remove Vibrant Academy status message: %s",
                            error,
                        )
                if index < len(selected):
                    await asyncio.sleep(VB_COURSE_PAUSE_SECONDS)
        except Exception as error:
            log.exception("Vibrant Academy Pro extraction failed")
            error_message = (
                f"❌ <b>Vibrant Academy Pro API error:</b> "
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
