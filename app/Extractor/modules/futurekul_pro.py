import asyncio
import html
import json
import logging
import re
from collections import defaultdict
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

log = logging.getLogger(__name__)

COURSE_URLS = (
    "https://www.futurekul.com/admin/api/course/135/0/",
    "https://www.futurekul.com/admin/api/course/135/1/",
)
TOPIC_URL = "https://www.futurekul.com/admin/api/getCourseDataByTopic-v2/{course_id}/"
TIMEOUT = aiohttp.ClientTimeout(total=30, connect=10, sock_read=20)


async def _get_json(
    session: aiohttp.ClientSession,
    url: str,
) -> Any:
    async with session.get(url) as response:
        if response.status != 200:
            raise RuntimeError(f"API returned HTTP {response.status}")
        try:
            payload = await response.json(content_type=None)
        except (aiohttp.ContentTypeError, json.JSONDecodeError, UnicodeDecodeError) as error:
            raise RuntimeError("FutureKul API returned invalid JSON") from error

    if not isinstance(payload, dict) or payload.get("state") != 200:
        message = payload.get("msg", "unexpected response") if isinstance(payload, dict) else "unexpected response"
        raise RuntimeError(f"FutureKul API error: {message}")
    return payload


def _clean_text(value: Any) -> str:
    text = html.unescape(str(value or ""))
    text = re.sub(r"<[^>]*>", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _normalize_batches(payloads: list[Any]) -> list[dict[str, str]]:
    batches: list[dict[str, str]] = []
    seen_ids: set[str] = set()
    for payload in payloads:
        rows = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(rows, list):
            raise RuntimeError("FutureKul course API returned an unexpected data list")
        for row in rows:
            if not isinstance(row, dict):
                continue
            batch_id = str(row.get("id") or "").strip()
            title = _clean_text(row.get("title"))
            if batch_id and title and batch_id not in seen_ids:
                batches.append({"id": batch_id, "title": title})
                seen_ids.add(batch_id)
    return batches


def _select_batches(
    batches: list[dict[str, str]], selection: str
) -> list[dict[str, str]]:
    if selection.strip().lower() == "all":
        return batches

    by_id = {batch["id"]: batch for batch in batches}
    selected: list[dict[str, str]] = []
    seen_ids: set[str] = set()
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
        if batch and batch["id"] not in seen_ids:
            selected.append(batch)
            seen_ids.add(batch["id"])
    return selected


def _course_classes(payload: Any) -> list[dict[str, str]]:
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        raise RuntimeError("FutureKul topic API returned an unexpected data object")

    classes: list[dict[str, str]] = []
    free_classes = data.get("free_class")
    if isinstance(free_classes, list):
        classes.extend(row for row in free_classes if isinstance(row, dict))
    paid_groups = data.get("paid_class")
    if isinstance(paid_groups, list):
        for group in paid_groups:
            if not isinstance(group, dict):
                continue
            group_classes = group.get("class")
            if isinstance(group_classes, list):
                classes.extend(row for row in group_classes if isinstance(row, dict))

    grouped: dict[str, list[dict[str, str]]] = defaultdict(list)
    teacher_names: dict[str, str] = {}
    seen_classes: set[str] = set()
    for item in classes:
        url = str(item.get("link") or "").strip()
        if not url.startswith(("https://", "http://")):
            continue
        teacher = _clean_text(item.get("teacher_name")) or "Unknown Teacher"
        tag = _clean_text(item.get("custom_tag_1")) or "General"
        title = _clean_text(item.get("class_name") or item.get("description"))
        if not title:
            continue
        class_id = str(item.get("class_id") or item.get("id") or "").strip()
        dedupe_key = class_id or f"{teacher.casefold()}|{tag.casefold()}|{title}|{url}"
        if dedupe_key in seen_classes:
            continue
        seen_classes.add(dedupe_key)
        teacher_key = teacher.casefold()
        teacher_names.setdefault(teacher_key, teacher)
        grouped[teacher_key].append(
            {"tag": tag, "title": title, "url": url}
        )

    lines: list[str] = []
    for teacher_key, teacher_classes in grouped.items():
        teacher = teacher_names[teacher_key]
        for item in teacher_classes:
            lines.append(
                f"[ {teacher} ] ( {item['tag']} ) {item['title']} : {item['url']}"
            )
    return lines


def _safe_filename(value: str) -> str:
    filename = re.sub(r'[<>:"/\\|?*]', "_", value).strip()
    return filename or "FutureKul Pro"


async def process_futurekul_pro(
    bot: Client,
    message: Message,
    user_id: int,
) -> None:
    async with aiohttp.ClientSession(timeout=TIMEOUT) as session:
        editable = await message.reply_text(
            "⏳ <b>FutureKul Pro — batches fetch ho rahi hain...</b>",
            parse_mode=ParseMode.HTML,
        )
        try:
            payloads = await asyncio.gather(
                *(_get_json(session, url) for url in COURSE_URLS)
            )
            batches = _normalize_batches(payloads)
            if not batches:
                await editable.edit(
                    "❌ <b>Koi FutureKul Pro batch nahi mila.</b>",
                    parse_mode=ParseMode.HTML,
                )
                return

            batch_lines = ["FutureKul Pro", "", "BATCH ID ➤ BATCH NAME", ""]
            for batch in batches:
                batch_lines.extend([f"{batch['id']} - {batch['title']}", ""])
            batch_lines.extend(
                ["For All Extraction -", ",".join(batch["id"] for batch in batches)]
            )
            batch_file = BytesIO("\n".join(batch_lines).encode("utf-8"))
            batch_file.name = "All FutureKul Pro Batches.txt"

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

            for index, batch in enumerate(selected, 1):
                batch_id = batch["id"]
                title = batch["title"]
                status_message = await message.reply_text(
                    f"<b>Extracting From:</b> <i>{html.escape(title)} 📥</i>",
                    parse_mode=ParseMode.HTML,
                )
                try:
                    payload = await _get_json(
                        session, TOPIC_URL.format(course_id=batch_id)
                    )
                    lines = _course_classes(payload)
                    if not lines:
                        await message.reply_text(
                            f"⚠️ <b>No classes with video URLs found:</b> "
                            f"<code>{html.escape(title)}</code>",
                            parse_mode=ParseMode.HTML,
                        )
                        continue

                    output = BytesIO("\n".join(lines).encode("utf-8"))
                    output_name = f"FutureKul Pro - {_safe_filename(title)}.txt"
                    output.name = output_name
                    caption = (
                        f"<code>FutureKul Pro - {html.escape(title)}</code>\n\n"
                        f"🆔 Batch ID: <code>{html.escape(batch_id)}</code>\n\n"
                        f"🎬 Classes: {len(lines)}"
                    )
                    await message.reply_document(
                        document=output,
                        file_name=output_name,
                        caption=caption,
                        parse_mode=ParseMode.HTML,
                    )
                    if PREMIUM_LOGS:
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
                                "Could not forward FutureKul Pro batch %s to premium logs",
                                batch_id,
                            )
                except Exception as error:
                    log.exception("FutureKul Pro batch %s extraction failed", batch_id)
                    await message.reply_text(
                        f"❌ <b>{html.escape(title)} extract nahi hua:</b> "
                        f"<code>{html.escape(str(error))}</code>",
                        parse_mode=ParseMode.HTML,
                    )
                finally:
                    try:
                        await status_message.delete()
                    except Exception:
                        log.debug("Could not remove FutureKul Pro status message")
                if index < len(selected):
                    await asyncio.sleep(1)
        except Exception as error:
            log.exception("FutureKul Pro extraction failed")
            error_message = (
                "❌ <b>FutureKul Pro API error:</b> "
                f"<code>{html.escape(str(error))}</code>"
            )
            try:
                await editable.edit(error_message, parse_mode=ParseMode.HTML)
            except Exception:
                await message.reply_text(error_message, parse_mode=ParseMode.HTML)
