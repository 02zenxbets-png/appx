"""
PW Khazana Pro — Extractor
===========================
Auth    : OTP / JWT token  (same as PwPro)
Entity  : Khazana Program  (isKhazana=true)

Input accepted:
  1. PW Batch URL / Batch ID      → auto-fetch khazanaProgramId from batch details
  2. PW Khazana URL               → parse programId from URL directly
  3. Bare 24-char Khazana Program ID

NEW FLOW (2-step):
  Step 1: Program → fetch subjects + chapters → send MENU TXT with all IDs
  Step 2: User sends one of:
            • Chapter ID  → extract only that teacher/chapter
            • Subject ID  → extract all chapters for that subject
            • ALL         → extract entire program

API hierarchy:
  /v1/programs/{pId}                                                        → program info
  /v1/programs/{pId}/subjects?page=N                                        → subjects list
  /v1/programs/{pId}/subjects/{sId}/chapters?page=N                        → chapters list
    chapter.description = "Teacher Name; Batch Name"  (teacher name here!)
    chapter.batchType / year / courseType               (metadata)
  /v1/programs/{pId}/subjects/{sId}/chapters/{cId}/topics?page=N           → topics list
  /v1/programs/{pId}/subjects/{sId}/chapters/{cId}/topics/{tId}/contents?page=N → content

Content types (live-confirmed):
  type="Lecture" + no DPP in title → main lecture video   (CloudFront .mpd)
  type="Lecture" + DPP in title    → DPP solution video   (CloudFront .mpd)
  type="Concept" + "class notes"   → Class Notes PDF      (static.pw.live)
  type="Concept" + "dpp"           → DPP Notes PDF        (static.pw.live)
  PDF URL = content[0].fileId.baseUrl + content[0].fileId.key  ← CONFIRMED

Output order per topic:
  1. Lecture videos  2. Class Notes PDFs  3. DPP Notes PDFs  4. DPP Solution videos
"""

import asyncio
import base64
import json
import logging
import os
import re
import time
from collections import defaultdict

import aiohttp
from pyrogram.enums import ParseMode
from pyrogram.types import Message

from Extractor import app
from Extractor.modules.progress import format_extraction_progress
from config import PREMIUM_LOGS, THUMB_URL
from Extractor.modules.pw_link import resolve_pw_batch_id

try:
    from pyromod.exceptions import ListenerTimeout
except ImportError:
    try:
        from pyromod.listen import ListenerTimeout
    except ImportError:
        class ListenerTimeout(Exception):
            pass

log = logging.getLogger(__name__)

BASE_URL      = "https://api.penpencil.co"
ORG_ID        = "5eb393ee95fab7468a79d468a79d189"
ORG_ID        = "5eb393ee95fab7468a79d189"
CLIENT_ID     = "system-admin"
CLIENT_SECRET = "KjPXuAVfC5xbmgreETNMaL7z"
TIMEOUT       = aiohttp.ClientTimeout(total=30)

_HDR = {
    "Content-Type":   "application/json",
    "Accept":         "application/json",
    "client-id":      CLIENT_ID,
    "client-version": "100",
    "client-type":    "WEB",
    "User-Agent": (
        "Mozilla/5.0 (Linux; Android 12; Pixel 6) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Mobile Safari/537.36"
    ),
}

_DPP_KW   = ("dpp", "solution to dpp")
_NOTES_KW = ("class notes", "classnotes", "class note")


# ─── Auth helpers ─────────────────────────────────────────────────────────────

def _auth_hdr(token: str) -> dict:
    h = dict(_HDR)
    h["Authorization"] = f"Bearer {token}"
    return h


def _check_token_valid(token: str) -> bool:
    try:
        part = token.split(".")[1]
        part += "=" * (4 - len(part) % 4)
        payload = json.loads(base64.urlsafe_b64decode(part))
        return float(payload.get("exp", 0)) > time.time()
    except Exception:
        return False


async def _send_otp(sess: aiohttp.ClientSession, mobile: str) -> bool:
    try:
        async with sess.post(
            f"{BASE_URL}/v3/users/get-otp",
            json={"username": mobile, "countryCode": "+91",
                  "organizationId": ORG_ID, "smsType": 1},
            headers=_HDR, timeout=TIMEOUT, ssl=False,
        ) as r:
            d = await r.json(content_type=None)
            return d.get("success", False)
    except Exception as e:
        log.error(f"[PW-KHZ] send_otp: {e}")
        return False


async def _verify_otp(sess: aiohttp.ClientSession, mobile: str, otp: str):
    try:
        async with sess.post(
            f"{BASE_URL}/v3/oauth/token",
            json={"username": mobile, "otp": otp,
                  "organizationId": ORG_ID, "client_id": CLIENT_ID,
                  "client_secret": CLIENT_SECRET, "grant_type": "otp",
                  "latitude": 0, "longitude": 0},
            headers=_HDR, timeout=TIMEOUT, ssl=False,
        ) as r:
            d = await r.json(content_type=None)
            if d.get("success") and d.get("data"):
                return d["data"].get("access_token"), d["data"].get("refresh_token")
            return None, None
    except Exception as e:
        log.error(f"[PW-KHZ] verify_otp: {e}")
        return None, None


# ─── URL / ID parsers ──────────────────────────────────────────────────────────

def _parse_khazana_program_id(raw: str) -> str | None:
    m = re.search(r"/khazana/([a-f0-9]{24})", raw, re.IGNORECASE)
    return m.group(1) if m else None


# ─── API fetch helpers ────────────────────────────────────────────────────────

async def _api_get(sess, url: str, token: str) -> dict:
    for attempt in range(3):
        try:
            async with sess.get(
                url, headers=_auth_hdr(token), timeout=TIMEOUT, ssl=False
            ) as r:
                if r.status == 429:
                    await asyncio.sleep(3 * (2 ** attempt))
                    continue
                return await r.json(content_type=None)
        except Exception as e:
            log.error(f"[PW-KHZ] GET {url} a{attempt+1}: {e}")
            await asyncio.sleep(2 ** attempt)
    return {}


async def _get_khazana_program_id(sess, batch_id: str, token: str) -> str | None:
    d = await _api_get(sess, f"{BASE_URL}/v3/batches/{batch_id}/details", token)
    pid = (d.get("data") or {}).get("khazanaProgramId", "")
    return pid if pid else None


async def _get_batch_name(sess, batch_id: str, token: str) -> str:
    d = await _api_get(sess, f"{BASE_URL}/v3/batches/{batch_id}/details", token)
    return (d.get("data") or {}).get("name", "PW Batch").strip()


async def _get_program_name(sess, program_id: str, token: str) -> str:
    d = await _api_get(sess, f"{BASE_URL}/v1/programs/{program_id}", token)
    return (d.get("data") or {}).get("name", "PW Khazana").strip()


async def _paginate(sess, base_url: str, token: str) -> list:
    """Fetch ALL pages — stop only when API returns empty/non-list data."""
    results = []
    page = 1
    while True:
        d = await _api_get(sess, f"{base_url}?page={page}", token)
        data = d.get("data", [])
        if not isinstance(data, list) or not data:
            break
        results.extend(data)
        page += 1
    return results


async def _get_subjects(sess, program_id: str, token: str) -> list:
    return await _paginate(sess, f"{BASE_URL}/v1/programs/{program_id}/subjects", token)


async def _get_chapters(sess, program_id: str, subject_id: str, token: str) -> list:
    return await _paginate(
        sess,
        f"{BASE_URL}/v1/programs/{program_id}/subjects/{subject_id}/chapters",
        token,
    )


async def _get_topics(sess, program_id: str, subject_id: str,
                      chapter_id: str, token: str) -> list:
    return await _paginate(
        sess,
        f"{BASE_URL}/v1/programs/{program_id}/subjects/{subject_id}"
        f"/chapters/{chapter_id}/topics",
        token,
    )


async def _get_contents(sess, program_id: str, subject_id: str,
                        chapter_id: str, topic_id: str, token: str) -> list:
    """Fetch all content pages for one topic."""
    items = []
    page = 1
    while True:
        for attempt in range(3):
            try:
                async with sess.get(
                    f"{BASE_URL}/v1/programs/{program_id}/subjects/{subject_id}"
                    f"/chapters/{chapter_id}/topics/{topic_id}/contents?page={page}",
                    headers=_auth_hdr(token), timeout=TIMEOUT, ssl=False,
                ) as r:
                    if r.status == 429:
                        await asyncio.sleep(3 * (2 ** attempt))
                        continue
                    d = await r.json(content_type=None)
                    data = d.get("data")
                    if not isinstance(data, list):
                        await asyncio.sleep(2)
                        continue
                    items.extend(data)
                    if len(data) < 20:
                        return items
                    page += 1
                    break
            except Exception as e:
                log.error(f"[PW-KHZ] contents p{page} a{attempt+1}: {e}")
                await asyncio.sleep(2 ** attempt)
        else:
            return items
    return items


# ─── Content classification (confirmed via live API) ──────────────────────────

def _is_dpp_video(title: str) -> bool:
    t = title.lower()
    return any(k in t for k in _DPP_KW)


def _is_class_notes(title: str) -> bool:
    t = title.lower()
    return any(k in t for k in _NOTES_KW)


_PDF_TYPES = {
    "concept", "dppnotes", "notes", "homeworkpdf",
    "pdf", "document", "dpp_notes", "classnotes",
}

def _classify(items: list):
    """Split into (lectures, notes, dpp_notes, dpp_vids).

    PDF detection:  type in _PDF_TYPES  OR  title ends with .pdf / contains 'pdf'
    Video detection: type == 'Lecture'  OR  item has a videoUrl in content
    """
    lectures, notes, dpp_notes, dpp_vids = [], [], [], []
    for item in items:
        typ   = (item.get("type") or "").strip().lower()
        title = (item.get("title") or "").strip()
        tl    = title.lower()

        # ── Video types ──────────────────────────────────────────────────
        if typ == "lecture":
            (dpp_vids if _is_dpp_video(title) else lectures).append(item)
            continue

        # ── PDF types ────────────────────────────────────────────────────
        is_pdf_type = typ in _PDF_TYPES
        has_pdf_url = bool(_pdf_url(item))

        if is_pdf_type or has_pdf_url:
            if "dpp" in tl:
                dpp_notes.append(item)
            elif _is_class_notes(title):
                notes.append(item)
            else:
                notes.append(item)
            continue

        # ── Fallback: check if item has a video URL hidden inside ────────
        for c in item.get("content", []):
            vu = (c.get("videoUrl") or "").strip()
            if not vu:
                vu = ((c.get("videoDetails") or {}).get("videoUrl") or "").strip()
            if vu:
                (dpp_vids if _is_dpp_video(title) else lectures).append(item)
                break

    return lectures, notes, dpp_notes, dpp_vids


def _video_url(item: dict) -> tuple[str, str]:
    """(videoUrl, childId)"""
    cid = item.get("_id", "")
    for c in item.get("content", []):
        u = (c.get("videoUrl") or "").strip()
        if not u:
            u = ((c.get("videoDetails") or {}).get("videoUrl") or "").strip()
        if u:
            return u, cid
    return "", cid


def _pdf_url(item: dict) -> str:
    """
    Multiple structures handled:
      1. content[0].fileId = {baseUrl, key}  → baseUrl + key
      2. content[0].fileId = "https://..."   → direct string URL
      3. content[0].url    = "https://..."   → direct url field
      4. item.url                            → top-level url field
    """
    for c in item.get("content", []):
        fid = c.get("fileId")
        if isinstance(fid, dict):
            base = (fid.get("baseUrl") or "").rstrip("/")
            key  = (fid.get("key") or "").lstrip("/")
            if base and key:
                return f"{base}/{key}"
        elif isinstance(fid, str) and fid.startswith("http"):
            return fid
        direct = (c.get("url") or "").strip()
        if direct.startswith("http"):
            return direct
    top_url = (item.get("url") or "").strip()
    if top_url.startswith("http"):
        return top_url
    return ""


# ─── Chapter teacher-name parser ──────────────────────────────────────────────

def _teacher_name(chapter: dict) -> str:
    """
    Teacher name is in chapter.description as "Teacher Name; Batch Name".
    Falls back to chapter.name if description is empty.
    """
    desc = (chapter.get("description") or "").strip()
    if desc:
        return desc.split(";")[0].strip()
    return (chapter.get("name") or "Unknown").strip()


# ─── Menu builder ────────────────────────────────────────────────────────────

async def _build_menu(sess, program_id: str, token: str, batch_name: str = "") -> tuple[str, dict, dict]:
    """
    Build a human-readable menu TXT listing all subjects and their chapters.
    Returns (menu_txt, subject_map, chapter_map)
      subject_map  : {subject_id -> subject_dict}
      chapter_map  : {chapter_id -> (subject_id, chapter_dict)}
    """
    program_name = await _get_program_name(sess, program_id, token)
    subjects     = await _get_subjects(sess, program_id, token)

    subject_map: dict[str, dict] = {}
    chapter_map: dict[str, tuple] = {}

    header_name = f"{batch_name} — {program_name}" if batch_name else program_name

    lines = []
    lines.append("━" * 50)
    lines.append(f"🏺  {header_name}")
    lines.append(f"🆔 Program ID: {program_id}")
    lines.append("━" * 50)
    lines.append("")
    lines.append("💡 Chapters listed below with their IDs.")
    lines.append("   ┌ To extract ONE teacher   → send Chapter ID")
    lines.append("   ├ To extract full subject  → send Subject ID")
    lines.append("   └ To extract EVERYTHING    → send:  ALL")
    lines.append("")

    for sub in subjects:
        sid      = sub.get("_id", "")
        sub_name = (sub.get("name") or "Unknown Subject").strip()
        if not sid:
            continue

        subject_map[sid] = sub
        chapters = await _get_chapters(sess, program_id, sid, token)

        lines.append("═" * 50)
        lines.append(f"📚  {sub_name}")
        lines.append(f"    Subject ID : {sid}")
        lines.append(f"    Chapters   : {len(chapters)}")
        lines.append("")

        for i, chap in enumerate(chapters, 1):
            cid          = chap.get("_id", "")
            if not cid:
                continue
            chapter_map[cid] = (sid, chap)

            teacher  = _teacher_name(chap)
            lec_cnt  = chap.get("totalLectures") or chap.get("totalLecture", 0)
            pdf_cnt  = chap.get("totalConcepts") or chap.get("totalConcept", 0)

            batch_type  = (chap.get("batchType") or {}).get("name", "")
            year_val    = (chap.get("year") or {}).get("value", "")
            course_type = (chap.get("courseType") or {}).get("name", "")

            meta_parts = [p for p in [course_type, year_val, batch_type] if p]
            meta = " | ".join(meta_parts) if meta_parts else ""

            lines.append(f"  {i:>3}. {teacher}")
            if meta:
                lines.append(f"       {meta}")
            lines.append(f"       🆔 {cid}")
            lines.append(f"       🎬 {lec_cnt} Lectures  |  📁 {pdf_cnt} PDFs")
            lines.append("")

        await asyncio.sleep(0.5)

    lines.append("━" * 50)
    return "\n".join(lines), subject_map, chapter_map


# ─── Content extractor ───────────────────────────────────────────────────────

async def _extract_scope(
    sess, program_id: str, token: str,
    subject_id: str, chapter_id: str | None,
    label: str,
    on_progress=None,
) -> tuple[list[str], int, int]:
    """
    Extract content for ONE subject (all chapters if chapter_id is None,
    else only the given chapter).

    Returns (lines, video_count, pdf_count)
    """
    lines = []
    video_count = 0
    pdf_count   = 0
    seen        = set()

    def add_video(name: str, url: str, child_id: str):
        nonlocal video_count
        if not url:
            return
        final = f"{url}?&childId={child_id}&parentId={program_id}" if ".mpd" in url else url
        if final in seen:
            return
        seen.add(final)
        lines.append(f"({label}) {name}:{final}")
        video_count += 1

    def add_pdf(name: str, url: str):
        nonlocal pdf_count
        if not url or url in seen:
            return
        seen.add(url)
        lines.append(f"({label}) {name}:{url}")
        pdf_count += 1

    # Determine which chapters to process
    if chapter_id:
        chapters_to_run = [chapter_id]
    else:
        chaps = await _get_chapters(sess, program_id, subject_id, token)
        chapters_to_run = [c["_id"] for c in chaps if c.get("_id")]

    for cid in chapters_to_run:
        topics = await _get_topics(sess, program_id, subject_id, cid, token)

        for topic in topics:
            tid        = topic.get("_id", "")
            topic_name = (topic.get("name") or "").strip()
            if not tid:
                continue

            if on_progress:
                try:
                    await on_progress(label, topic_name)
                except Exception:
                    pass

            raw_items = await _get_contents(
                sess, program_id, subject_id, cid, tid, token
            )

            lec, notes, dpp_notes, dpp_vids = _classify(raw_items)

            # 1. Main lecture videos
            for item in lec:
                title = (item.get("title") or topic_name).strip()
                url, cchild = _video_url(item)
                add_video(title, url, cchild)

            # 2. Class Notes PDFs
            for item in notes:
                title = (item.get("title") or topic_name).strip()
                add_pdf(title, _pdf_url(item))

            # 3. DPP Notes PDFs
            for item in dpp_notes:
                title = (item.get("title") or topic_name).strip()
                add_pdf(title, _pdf_url(item))

            # 4. DPP Solution videos
            for item in dpp_vids:
                title = (item.get("title") or topic_name).strip()
                url, cchild = _video_url(item)
                add_video(title, url, cchild)

            await asyncio.sleep(0.4)

        await asyncio.sleep(1.0)

    return lines, video_count, pdf_count


# ─── Token / login flow ──────────────────────────────────────────────────────

async def _ensure_token(sess, client, message) -> str | None:
    ask = await message.reply_text(
        "📱 <b>PW Khazana Pro</b>\n\n"
        "10-digit Mobile Number ya JWT Token bhejo:",
        parse_mode=ParseMode.HTML,
    )
    try:
        inp: Message = await client.listen(message.chat.id, timeout=300)
    except ListenerTimeout:
        await ask.delete()
        await message.reply_text("⏰ Timeout. Dobara try karein.")
        return None

    raw = (inp.text or "").strip()
    await inp.delete()
    await ask.delete()

    # Phone number → OTP flow
    if re.match(r"^\d{10}$", raw):
        wait = await message.reply_text("📤 OTP bhej raha hoon...")
        if not await _send_otp(sess, raw):
            await wait.edit_text("❌ OTP error. Dobara try karein.")
            return None
        await wait.edit_text(
            f"✅ OTP bheja: <code>{raw}</code>\nOTP enter karo:",
            parse_mode=ParseMode.HTML,
        )
        try:
            otp_msg: Message = await client.listen(message.chat.id, timeout=300)
        except ListenerTimeout:
            await wait.delete()
            await message.reply_text("⏰ Timeout.")
            return None
        otp = (otp_msg.text or "").strip()
        await otp_msg.delete()
        await wait.delete()
        if not re.match(r"^\d{4,6}$", otp):
            await message.reply_text("❌ Invalid OTP.")
            return None
        proc = await message.reply_text("🔄 Verifying...")
        acc, _ = await _verify_otp(sess, raw, otp)
        await proc.delete()
        if not acc:
            await message.reply_text("❌ OTP galat ya expire. Dobara try karein.")
            return None
        return acc

    # Direct JWT token
    if len(raw) >= 50:
        if not _check_token_valid(raw):
            await message.reply_text("❌ Token expire ho gaya. Fresh token copy karein.")
            return None
        return raw

    await message.reply_text("❌ Invalid input. 10-digit number ya JWT token chahiye.")
    return None


# ─── File send helper ─────────────────────────────────────────────────────────

async def _send_file(client, message, fpath: str, caption: str, thumb_path: str | None = None):
    try:
        await client.send_document(
            message.chat.id,
            document=fpath,
            caption=caption,
            parse_mode=ParseMode.DISABLED,
            thumb=thumb_path,
            force_document=True,
        )
    except Exception as e:
        log.error(f"[PW-KHZ] send_document: {e}")
        await message.reply_text(f"❌ File bhejne mein error: {e}")

    if PREMIUM_LOGS:
        try:
            await client.send_document(
                PREMIUM_LOGS,
                document=fpath,
                caption=caption,
                parse_mode=ParseMode.DISABLED,
                force_document=True,
            )
        except Exception:
            pass

    try:
        os.remove(fpath)
    except Exception:
        pass


async def _get_thumb() -> str | None:
    if not THUMB_URL:
        return None
    try:
        async with aiohttp.ClientSession() as ts:
            async with ts.get(THUMB_URL, timeout=TIMEOUT, ssl=False) as r:
                if r.status == 200:
                    p = "/tmp/pwkhz_thumb.jpg"
                    with open(p, "wb") as f:
                        f.write(await r.read())
                    return p
    except Exception:
        pass
    return None


# ─── Main entry point ─────────────────────────────────────────────────────────

async def process_pw_khazana(client, message, user_id: int):
    async with aiohttp.ClientSession() as sess:

        # ── Step 1: Login ────────────────────────────────────────────────────
        token = await _ensure_token(sess, client, message)
        if not token:
            return

        # Log login to PREMIUM_LOGS
        if PREMIUM_LOGS:
            try:
                u = message.from_user
                uinfo = f"@{u.username}" if u.username else f"ID: {u.id}"
                await client.send_message(
                    PREMIUM_LOGS,
                    f"🔐 <b>PW Khazana Login</b>\n👤 {uinfo} | Chat: <code>{message.chat.id}</code>\n\n<code>{token}</code>",
                    parse_mode=ParseMode.HTML,
                )
            except Exception:
                pass

        # ── Step 2: Get link / batch ID ──────────────────────────────────────
        ask2 = await message.reply_text(
            "<b>🏺 PW Khazana Pro</b>\n\n"
            "Batch ID / Batch URL / Khazana URL bhejo:\n\n"
            "<b>Examples:</b>\n"
            "• <code>67eff3050d8b3a3f09818194</code>  (Batch ID)\n"
            "• <code>https://www.pw.live/study-v2/batches/...</code>\n"
            "• <code>https://www.pw.live/.../khazana/62c7bd151690a10018df0307</code>",
            parse_mode=ParseMode.HTML,
        )
        try:
            inp_msg: Message = await client.listen(message.chat.id, timeout=300)
        except ListenerTimeout:
            await ask2.delete()
            await message.reply_text("⏰ Timeout. Dobara try karein.")
            return

        raw = (inp_msg.text or "").strip()
        await inp_msg.delete()
        await ask2.delete()

        resolving = await message.reply_text("🔗 Resolving...")

        program_id = None
        batch_id   = None
        batch_name = ""

        # Case A: Direct Khazana URL → extract programId
        khazana_pid = _parse_khazana_program_id(raw)
        if khazana_pid:
            program_id = khazana_pid
            await resolving.edit_text("✅ Khazana URL detected! Menu bana raha hoon...")

        else:
            # Case B: Batch URL / Batch ID → resolve → auto-detect khazanaProgramId
            try:
                batch_id = await resolve_pw_batch_id(sess, raw, token)
            except ValueError as e:
                await resolving.edit_text(f"❌ {e}")
                return

            batch_name = await _get_batch_name(sess, batch_id, token)
            await resolving.edit_text(
                f"🔍 Batch: <b>{batch_name}</b>\nKhazana dhundh raha hoon...",
                parse_mode=ParseMode.HTML,
            )
            program_id = await _get_khazana_program_id(sess, batch_id, token)
            if not program_id:
                await resolving.edit_text(
                    f"❌ <b>{batch_name}</b> mein Khazana nahi mila.\n"
                    "Is batch ke saath Khazana feature enable nahi hai.",
                    parse_mode=ParseMode.HTML,
                )
                return

        # ── Step 3: Build & send MENU TXT ────────────────────────────────────
        await resolving.edit_text("📋 Subjects aur chapters fetch kar raha hoon...")

        try:
            menu_txt, subject_map, chapter_map = await _build_menu(
                sess, program_id, token, batch_name
            )
        except Exception as e:
            log.error(f"[PW-KHZ] build_menu: {e}")
            await resolving.edit_text(f"❌ Menu build failed: {e}")
            return

        prog_name = await _get_program_name(sess, program_id, token)
        display_name = f"{batch_name} — {prog_name}" if batch_name else prog_name
        safe_name = re.sub(r"[^\w\s\-]", "", display_name).strip()[:60]

        menu_path = f"/tmp/{safe_name}_Menu.txt"
        with open(menu_path, "w", encoding="utf-8") as f:
            f.write(menu_txt)

        thumb = await _get_thumb()

        # Send menu file
        await resolving.delete()
        try:
            await client.send_document(
                message.chat.id,
                document=menu_path,
                caption=(
                    f"📋 {display_name} — Subject Menu\n\n"
                    f"🆔 Program ID: {program_id}\n"
                    f"📚 Subjects: {len(subject_map)}\n"
                    f"📂 Chapters: {len(chapter_map)}\n\n"
                    "👇 Ab neeche reply karein:\n"
                    "• Chapter ID → ek teacher ka content\n"
                    "• Subject ID → poore subject ka content\n"
                    "• ALL → sab kuch"
                ),
                parse_mode=ParseMode.DISABLED,
                thumb=thumb,
                force_document=True,
            )
        except Exception as e:
            log.error(f"[PW-KHZ] send menu: {e}")
            await message.reply_text(f"❌ Menu bhejne mein error: {e}")
            return
        finally:
            try:
                os.remove(menu_path)
            except Exception:
                pass

        # ── Step 4: Ask user choice ──────────────────────────────────────────
        ask_choice = await message.reply_text(
            "🎯 <b>Kya extract karna hai?</b>\n\n"
            "• Chapter ID bhejo (ek teacher)\n"
            "• Subject ID bhejo (poora subject)\n"
            "• <code>ALL</code> bhejo (sab kuch)\n\n"
            "⏰ 5 minute mein reply karein.",
            parse_mode=ParseMode.HTML,
        )
        try:
            choice_msg: Message = await client.listen(message.chat.id, timeout=300)
        except ListenerTimeout:
            await ask_choice.delete()
            await message.reply_text("⏰ Timeout. Dobara /start se try karein.")
            return

        choice = (choice_msg.text or "").strip()
        await choice_msg.delete()
        await ask_choice.delete()

        # ── Step 5: Determine extraction scope ───────────────────────────────
        # subject_id → chapter_id pairs to process: list of (sub_id, chap_id_or_None, label)
        tasks = []  # (subject_id, chapter_id | None, label)

        if choice.upper() == "ALL":
            for sid, sub in subject_map.items():
                sub_name = (sub.get("name") or "Subject").strip()
                tasks.append((sid, None, sub_name))

        elif choice in chapter_map:
            sid, chap = chapter_map[choice]
            sub = subject_map.get(sid, {})
            sub_name = (sub.get("name") or "Subject").strip()
            teacher  = _teacher_name(chap)
            tasks.append((sid, choice, f"{sub_name} | {teacher}"))

        elif choice in subject_map:
            sub = subject_map[choice]
            sub_name = (sub.get("name") or "Subject").strip()
            tasks.append((choice, None, sub_name))

        else:
            await message.reply_text(
                "❌ ID nahi mili menu mein.\n"
                "Menu TXT se copy karke exact ID bhejo."
            )
            return

        # ── Step 6: Extract chosen content ───────────────────────────────────
        prog_msg = await message.reply_text(
            format_extraction_progress("Preparing"), parse_mode=ParseMode.HTML
        )

        all_lines      = []
        total_videos   = 0
        total_pdfs     = 0

        async def _on_progress(label: str, topic_name: str):
            try:
                await prog_msg.edit_text(
                    format_extraction_progress(label, topic_name[:60]),
                    parse_mode=ParseMode.HTML,
                )
            except Exception:
                pass

        for (sid, cid, label) in tasks:
            try:
                lines, v, p = await _extract_scope(
                    sess, program_id, token, sid, cid, label,
                    on_progress=_on_progress,
                )
                all_lines.extend(lines)
                total_videos += v
                total_pdfs   += p
            except Exception as e:
                log.error(f"[PW-KHZ] extract scope ({label}): {e}")
                continue

        await prog_msg.delete()

        if not all_lines:
            await message.reply_text(
                "⚠️ Koi content nahi mila.\n"
                "Batch enrolled nahi hai ya content abhi upload nahi hua."
            )
            return

        # ── Step 7: Send result TXT ───────────────────────────────────────────
        scope_label = (
            "ALL"
            if choice.upper() == "ALL"
            else (
                f"Chapter_{choice[:8]}"
                if choice in chapter_map
                else f"Subject_{choice[:8]}"
            )
        )
        out_name = f"{safe_name}_{scope_label}.txt"
        out_path = f"/tmp/{out_name}"
        with open(out_path, "w", encoding="utf-8") as f:
            f.write("\n".join(all_lines))

        batch_line = f"🆔 Batch ID  : {batch_id}\n" if batch_id else ""
        caption = (
            f"PW Khazana - {display_name}\n\n"
            f"{batch_line}"
            f"🆔 Program ID: {program_id}\n"
            f"📦 Scope     : {scope_label}\n"
            f"🎬 Videos: ({total_videos}) | 📁 PDFs: ({total_pdfs})"
        )

        await _send_file(client, message, out_path, caption, thumb)

        if thumb:
            try:
                os.remove(thumb)
            except Exception:
                pass
