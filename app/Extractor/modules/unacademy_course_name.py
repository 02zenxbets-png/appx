import asyncio
import html
import logging
import re
from io import BytesIO
from typing import Any
from urllib.parse import parse_qs, urlencode, urljoin, urlparse

import aiohttp
from pyrogram import Client, filters
from pyrogram.enums import ParseMode
from pyrogram.types import Message

from Extractor.modules.next_topper_pro import ListenerTimeout, _get_json

log = logging.getLogger(__name__)

API_URL = "https://unc.studyace.in/api/unc"
SITE_URL = "https://unc.studyace.in/"
REQUEST_LIMIT = 4
MAX_PAGES = 100
TIMEOUT = aiohttp.ClientTimeout(total=20, connect=8, sock_read=15)
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Mobile Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Referer": SITE_URL,
    "Origin": "https://unc.studyace.in",
    "X-Requested-With": "XMLHttpRequest",
}

GOALS = {
    "KSCGY": "UPSC Civil Services (IAS)",
    "TMUVD": "JEE Main & Advanced",
    "YOTUH": "NEET UG",
    "VLEMN": "SSC Exams",
    "MAFGF": "GRE",
    "XNDUS": "CAT",
    "TEWDQ": "NTA UGC NET",
    "RTPSX": "Bank Exams",
    "BBKWG": "CA (Chartered Accountancy)",
    "MRZFY": "Law Entrance Exams",
    "DZVHL": "IELTS",
    "GWDPV": "MP PSC",
    "GNFFE": "Maharashtra PSC",
    "FHWHO": "Punjab PSC",
    "QJEJG": "Railway Exams",
    "SCANJ": "Rajasthan PSC",
    "XCTVJ": "UP PSC / UPSSSC",
    "EWFJR": "English Language",
    "NJHPJ": "Campus Placements",
    "SUVLV": "Class 9",
    "GSZGO": "Class 10",
    "GWDPZ": "Class 11",
    "DOZGI": "Personal Development",
    "ZISFF": "Tamil Nadu PSC",
    "TUNWK": "CDS / AFCAT / CAPF",
    "LGQVU": "GMAT",
    "PESHE": "GATE",
    "LVECA": "Karnataka PSC",
    "QKHZF": "AP PSC / Telangana PSC",
    "NVLIA": "GATE - CSIT, DSAI",
    "ZIUBD": "Kerala PSC",
    "RJVOD": "Gujarat PSC",
    "UQCMN": "West Bengal PSC",
    "JJTHM": "DSSSB",
    "BIZXQ": "CSIR UGC NET",
    "QOIVT": "BPSC",
    "GMXMZ": "TET",
    "IFKUZ": "UPTET",
    "PLWCX": "Class 12 Board",
    "XTKHH": "OPSC",
    "ZKXEQ": "Haryana PSC",
    "EGKYI": "Jammu & Kashmir PSC",
    "SIFWL": "IIT JAM",
    "SDDOC": "NEET PG",
    "WXKBF": "MP TET",
    "AELON": "Jharkhand PSC",
    "DOKOV": "Programming",
    "MCRYW": "Company Secretary",
    "SWBEI": "Rajasthan TET",
    "WJWZU": "Haryana TET",
    "DANNJ": "NDA / Airforce X-Y / Navy",
    "JXGKD": "HPPSC",
    "QFJOA": "Engineering Services Exam",
    "TPSBK": "Foundation NTSE",
}


async def _fetch_pages(
    session: aiohttp.ClientSession,
    semaphore: asyncio.Semaphore,
    action: str,
    **params: str,
) -> list[dict[str, Any]]:
    offset = 0
    results: list[dict[str, Any]] = []
    seen_offsets: set[int] = set()

    for _ in range(MAX_PAGES):
        query = urlencode({"action": action, **params, "offset": offset})
        payload = await _get_json(session, semaphore, f"{API_URL}?{query}")
        if not isinstance(payload, dict) or not isinstance(
            payload.get("results"), list
        ):
            raise RuntimeError(f"Unacademy {action} API returned an unexpected response")

        page_results = [
            item for item in payload["results"] if isinstance(item, dict)
        ]
        results.extend(page_results)
        next_page = payload.get("next")
        if not next_page:
            return results

        next_query = parse_qs(urlparse(str(next_page)).query)
        try:
            next_offset = int(next_query["offset"][0])
        except (KeyError, IndexError, ValueError) as error:
            raise RuntimeError(
                f"Unacademy {action} API returned an invalid pagination link"
            ) from error
        if next_offset <= offset or next_offset in seen_offsets:
            raise RuntimeError(f"Unacademy {action} API pagination did not advance")
        seen_offsets.add(offset)
        offset = next_offset

    raise RuntimeError(f"Unacademy {action} API exceeded the page limit")


def _normalize_teachers(payload: list[dict[str, Any]]) -> list[dict[str, str]]:
    teachers = []
    seen_usernames: set[str] = set()
    for item in payload:
        username = str(item.get("username") or "").strip()
        if not username or username.lower() in seen_usernames:
            continue
        seen_usernames.add(username.lower())
        name = " ".join(
            part
            for part in (
                str(item.get("first_name") or "").strip(),
                str(item.get("last_name") or "").strip(),
            )
            if part
        )
        teachers.append(
            {
                "username": username,
                "name": name or username,
                "topic": str(item.get("topics_display") or item.get("topic") or "").strip(),
            }
        )
    return teachers


def _normalize_courses(payload: list[dict[str, Any]]) -> list[dict[str, str]]:
    courses = []
    seen_uids: set[str] = set()
    for item in payload:
        uid = str(item.get("uid") or "").strip()
        name = str(item.get("name") or "").strip()
        if not uid or not name or uid in seen_uids:
            continue
        seen_uids.add(uid)
        courses.append(
            {
                "uid": uid,
                "name": name,
                "url": str(item.get("permalink") or "").strip(),
            }
        )
    return courses


def _course_from_url(selection: str) -> dict[str, str] | None:
    parsed = urlparse(selection.strip())
    if (
        parsed.scheme != "https"
        or (parsed.hostname or "").lower() not in {"unacademy.com", "www.unacademy.com"}
    ):
        return None

    path_parts = [part for part in parsed.path.split("/") if part]
    if (
        len(path_parts) != 3
        or path_parts[0].lower() != "course"
        or not re.fullmatch(r"[A-Za-z0-9]{6,32}", path_parts[2])
    ):
        return None

    slug = re.sub(r"-\d+$", "", path_parts[1])
    name = slug.replace("-", " ").strip().title()
    if not name:
        return None
    return {"uid": path_parts[2], "name": name, "url": selection.strip()}


def _select_item(
    items: list[dict[str, str]], selection: str, key: str
) -> dict[str, str] | None:
    value = selection.strip()
    if not value:
        return None

    for item in items:
        if value.casefold() in {
            item[key].casefold(),
            item.get("name", "").casefold(),
        }:
            return item
    try:
        index = int(value) - 1
    except ValueError:
        return None
    return items[index] if 0 <= index < len(items) else None


def _select_items(
    items: list[dict[str, str]], selection: str, key: str
) -> list[dict[str, str]] | None:
    values = [value.strip() for value in selection.split(",")]
    if not values or any(not value for value in values):
        return None

    selected: list[dict[str, str]] = []
    seen: set[str] = set()
    for value in values:
        item = _select_item(items, value, key)
        if not item:
            return None
        identifier = item[key].casefold()
        if identifier not in seen:
            seen.add(identifier)
            selected.append(item)
    return selected


def _selection_file(
    title: str, items: list[dict[str, str]], key: str, filename: str
) -> BytesIO:
    lines = [title, ""]
    lines.extend(
        f"{index}. {item['name']} — {item[key]}"
        for index, item in enumerate(items, 1)
    )
    output = BytesIO("\n".join(lines).encode("utf-8"))
    output.name = filename
    return output


def _official_lesson_url(value: dict[str, Any]) -> str:
    relative_link = str(value.get("relative_link") or "").strip()
    if relative_link.startswith("/"):
        return urljoin("https://unacademy.com", relative_link)

    permalink = str(value.get("permalink") or "").strip()
    if urlparse(permalink).hostname == "unacademy.com":
        return permalink
    return ""


def _normalise_urls(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        cleaned = value.strip()
        return [cleaned] if cleaned else []
    if isinstance(value, (list, tuple, set)):
        urls: list[str] = []
        for item in value:
            urls.extend(_normalise_urls(item))
        return urls
    if isinstance(value, dict):
        urls: list[str] = []
        for item in value.values():
            urls.extend(_normalise_urls(item))
        return urls
    return []


def _video_player_url(live_class: dict[str, Any]) -> str:
    if not isinstance(live_class, dict):
        return ""

    for key in ("video_url", "videoUrl"):
        for candidate in _normalise_urls(live_class.get(key)):
            parsed = urlparse(candidate)
            if (
                parsed.hostname == "player.uacdn.net"
                and parsed.path.startswith("/liveweb/")
            ):
                return candidate
    return ""


def _video_webm_url(live_class: dict[str, Any]) -> str:
    if not isinstance(live_class, dict):
        return ""

    for key in ("video_url", "videoUrl"):
        for candidate in _normalise_urls(live_class.get(key)):
            parsed = urlparse(candidate)
            if (
                parsed.hostname != "player.uacdn.net"
                or not parsed.path.startswith("/liveweb/")
            ):
                continue
            recording_uids = parse_qs(parsed.query).get("uid", [])
            for recording_uid in recording_uids:
                if re.fullmatch(r"[A-Z0-9]{20}", recording_uid):
                    return (
                        "https://uamedia.uacdn.net/lesson-raw/"
                        f"{recording_uid}/output.webm"
                    )
    return ""


def _direct_pdf_urls(live_class: dict[str, Any]) -> list[str]:
    if not isinstance(live_class, dict):
        return []

    urls: list[str] = []
    for key in (
        "slides_pdf",
        "slidesPdf",
        "pdf_url",
        "pdfUrl",
        "notes_url",
        "notesUrl",
        "no_annotation",
        "with_annotation",
    ):
        for candidate in _normalise_urls(live_class.get(key)):
            lower = candidate.lower()
            if ".pdf" in lower or "/slides_pdf/" in lower:
                urls.append(candidate)

    seen: set[str] = set()
    result: list[str] = []
    for url in urls:
        if url not in seen:
            seen.add(url)
            result.append(url)
    return result


def _course_lines(
    payload: list[dict[str, Any]],
    teacher_name: str,
    course_name: str,
) -> tuple[list[str], int, int]:
    lines: list[str] = []
    video_count = 0
    notes_count = 0
    for item in payload:
        value = item.get("value")
        if not isinstance(value, dict):
            continue
        if value.get("is_public") is False:
            continue

        title = str(value.get("title") or "Lesson").strip()
        lesson_url = _official_lesson_url(value)
        live_class = value.get("live_class")
        if isinstance(live_class, dict):
            video_url = (
                _video_webm_url(live_class)
                or _video_player_url(live_class)
                or lesson_url
            )
            if video_url:
                lines.append(
                    f"[ {teacher_name} ] ({course_name}) video {title}: {video_url}"
                )
                video_count += 1

            pdf_urls = _direct_pdf_urls(live_class)
            if pdf_urls:
                for pdf_url in pdf_urls:
                    lines.append(
                        f"[ {teacher_name} ] ({course_name}) "
                        f"Class Notes {title}: {pdf_url}"
                    )
                notes_count += len(pdf_urls)
            else:
                slides = live_class.get("slides_pdf")
                if lesson_url and isinstance(slides, dict) and (
                    slides.get("no_annotation") or slides.get("with_annotation")
                ):
                    lines.append(
                        f"[ {teacher_name} ] ({course_name}) "
                        f"Class Notes {title}: {lesson_url}"
                    )
                    notes_count += 1

    return lines, video_count, notes_count


async def _ask_selection(
    bot: Client,
    message: Message,
    user_id: int,
    output: BytesIO,
    prompt: str,
) -> str | None:
    await message.reply_document(
        document=output,
        file_name=output.name,
        caption=prompt,
    )
    try:
        selection_message = await bot.listen(
            chat_id=message.chat.id,
            filters=filters.user(user_id),
            timeout=300,
        )
    except ListenerTimeout:
        await message.reply_text("⏰ <b>Selection timeout ho gaya.</b>")
        return None

    selection = (selection_message.text or "").strip()
    try:
        await selection_message.delete(True)
    except Exception as error:
        log.debug("Could not remove Unacademy selection message: %s", error)
    return selection


async def process_unacademy_course_name(
    bot: Client,
    message: Message,
    user_id: int,
) -> None:
    connector = aiohttp.TCPConnector(limit=REQUEST_LIMIT)
    semaphore = asyncio.Semaphore(REQUEST_LIMIT)
    status: Message | None = None
    try:
        async with aiohttp.ClientSession(
            connector=connector,
            headers=HEADERS,
            timeout=TIMEOUT,
        ) as session:
            status = await message.reply_text(
                "⏳ <b>Unacademy goals load ho rahe hain...</b>",
                parse_mode=ParseMode.HTML,
            )
            goals = [
                {"uid": uid, "name": name} for uid, name in GOALS.items()
            ]
            goal_file = _selection_file(
                "Unacademy Goals", goals, "uid", "Unacademy Goals.txt"
            )
            await status.delete()
            selection = await _ask_selection(
                bot,
                message,
                user_id,
                goal_file,
                "Goal number/UID ya direct Unacademy course URL bhejein.",
            )
            if selection is None:
                return
            direct_course = _course_from_url(selection)
            if direct_course:
                goal_name = "Direct URL"
                teacher_name = "Unacademy"
                selected_courses = [direct_course]
            else:
                goal = _select_item(goals, selection, "uid")
                if not goal:
                    await message.reply_text("❌ Goal selection samajh nahi aayi.")
                    return

                goal_name = goal["name"]
                status = await message.reply_text(
                    f"⏳ <b>{html.escape(goal_name)} ke teachers fetch ho rahe hain...</b>",
                    parse_mode=ParseMode.HTML,
                )
                teacher_results = await _fetch_pages(
                    session,
                    semaphore,
                    "teachers",
                    goal_uid=goal["uid"],
                )
                teachers = _normalize_teachers(teacher_results)
                if not teachers:
                    await status.edit_text("❌ Is goal ke liye koi teacher nahi mila.")
                    return
                teacher_file = _selection_file(
                    "Unacademy Teachers",
                    teachers,
                    "username",
                    "Unacademy Teachers.txt",
                )
                await status.delete()
                selection = await _ask_selection(
                    bot,
                    message,
                    user_id,
                    teacher_file,
                    "Teacher number ya username bhejein.",
                )
                if selection is None:
                    return
                teacher = _select_item(teachers, selection, "username")
                if not teacher:
                    await message.reply_text("❌ Teacher selection samajh nahi aayi.")
                    return
                teacher_name = teacher["name"]

                status = await message.reply_text(
                    f"⏳ <b>{html.escape(teacher_name)} ke courses fetch ho rahe hain...</b>",
                    parse_mode=ParseMode.HTML,
                )
                course_results = await _fetch_pages(
                    session,
                    semaphore,
                    "courses",
                    username=teacher["username"],
                    type="popular",
                )
                courses = _normalize_courses(course_results)
                if not courses:
                    await status.edit_text("❌ Is teacher ke courses nahi mile.")
                    return
                course_file = _selection_file(
                    "Unacademy Courses",
                    courses,
                    "uid",
                    "Unacademy Courses.txt",
                )
                await status.delete()
                selection = await _ask_selection(
                    bot,
                    message,
                    user_id,
                    course_file,
                    "Course number/UID bhejein. Multiple courses ke liye "
                    "numbers comma se likhein, jaise: 1,2,4,6.",
                )
                if selection is None:
                    return
                selected_courses = _select_items(courses, selection, "uid")
                if not selected_courses:
                    await message.reply_text("❌ Course selection samajh nahi aayi.")
                    return

            status = await message.reply_text(
                f"⏳ <b>{len(selected_courses)} course(s) ke lectures/notes "
                "check ho rahe hain...</b>",
                parse_mode=ParseMode.HTML,
            )
            lines: list[str] = []
            video_count = 0
            notes_count = 0
            for course in selected_courses:
                lectures = await _fetch_pages(
                    session,
                    semaphore,
                    "lectures",
                    uid=course["uid"],
                )
                course_lines, course_video_count, course_notes_count = _course_lines(
                    lectures,
                    teacher_name,
                    course["name"],
                )
                lines.extend(course_lines)
                video_count += course_video_count
                notes_count += course_notes_count

            if not lines:
                message_text = (
                    "⚠️ Selected course(s) mein koi public lecture ya class "
                    "notes nahi mile."
                )
                course_url = selected_courses[0]["url"]
                if course_url.startswith(("https://", "http://")):
                    message_text += (
                        f'\n<a href="{html.escape(course_url, quote=True)}">'
                        "Official Unacademy course page</a>"
                    )
                await status.edit_text(
                    message_text,
                    parse_mode=ParseMode.HTML,
                    disable_web_page_preview=True,
                )
                return

            output = BytesIO(
                "\n".join(
                    [
                        "Unacademy — "
                        + ", ".join(course["name"] for course in selected_courses),
                        f"Goal: {goal_name}",
                        f"Teacher: {teacher_name}",
                        "",
                        *lines,
                    ]
                ).encode("utf-8")
            )
            first_course = selected_courses[0]
            safe_name = re.sub(
                r'[<>:"/\\|?*]', "_", first_course["name"]
            ).strip()
            suffix = (
                f" (+{len(selected_courses) - 1} more)"
                if len(selected_courses) > 1
                else ""
            )
            filename = (
                f"Unacademy - {safe_name or first_course['uid']}{suffix}.txt"
            )
            output.name = filename
            await status.delete()
            await message.reply_document(
                document=output,
                file_name=filename,
                caption=(
                    f"<code>Unacademy - {html.escape(first_course['name'])}</code>\n\n"
                    f"📚 Courses: {len(selected_courses)}\n"
                    f"🎬 Videos: {video_count} | 📁 Docs: {notes_count}"
                ),
                parse_mode=ParseMode.HTML,
            )
    except Exception as error:
        log.exception("Unacademy Course Name extraction failed")
        error_message = (
            "❌ <b>Unacademy API error:</b> "
            f"<code>{html.escape(str(error))}</code>"
        )
        if status:
            try:
                await status.edit_text(error_message, parse_mode=ParseMode.HTML)
            except Exception:
                await message.reply_text(error_message, parse_mode=ParseMode.HTML)
        else:
            await message.reply_text(error_message, parse_mode=ParseMode.HTML)
