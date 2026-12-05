"""
KD Live Pro — Login + All-Batches Fetch + Batch Extractor
===========================================================
Backend : KD Campus (web.kdcampus.live)
Auth    : ID*Password (SHA-512 hashed) OR a direct connection_key token.

Flow:
  1. User sends login → ID*Password or Token.
  2. Bot fetches ALL batches available on that account and lists them.
  3. User sends a Batch ID (or multiple, comma separated).
  4. Bot fetches every subject → video/PDF for the batch(es) and sends a TXT.

Data flow per batch:
  GET Dashboard/get_mycourse_data_renew_new/{token}/{userid}/4   → batch list
  GET Dashboard/course_subject/{token}/{userid}/{cid}/{bid}      → subjects
  Per subject:
    GET Dashboard/course_details_video/{token}/{userid}/{cid}/{bid}/0/{sid}/0 → videos
    GET Dashboard/course_details_pdf/{token}/{userid}/{cid}/{bid}/0/{sid}/0   → PDFs

Video URL   = "https://" + jwplayer_id
PDF URL     = "https://kdcampus.live/uploaded/content_data/" + file_name
Thumbnail   = "http://kdcampus.live/uploaded/landing_images/" + banner_image_name

RELIABILITY:
  All GET/POST calls go through `_api_call`, which retries on network
  errors / 5xx / malformed responses with a fixed short pause instead of
  giving up — mirrors the approach used in PW Pro so content isn't silently
  dropped due to a transient hiccup.
"""

import asyncio
import hashlib
import logging
import os
import re

import aiohttp
from pyrogram.enums import ParseMode
from pyrogram.types import Message

from config import PREMIUM_LOGS, THUMB_URL
from Extractor.modules.progress import ProgressReporter, format_extraction_progress

try:
    from pyromod.exceptions import ListenerTimeout
except ImportError:
    try:
        from pyromod.listen import ListenerTimeout
    except ImportError:
        class ListenerTimeout(Exception):
            pass

log = logging.getLogger(__name__)

BASE_URL     = "https://web.kdcampus.live/android"
CONTENT_BASE = "https://kdcampus.live/uploaded/content_data/"
THUMB_BASE   = "http://kdcampus.live/uploaded/landing_images/"
API_KEY      = "kdc123"

TIMEOUT = aiohttp.ClientTimeout(total=30)

_HDR = {
    "User-Agent": "okhttp/4.10.0",
    "Accept-Encoding": "gzip",
    "Content-Type": "application/json; charset=UTF-8",
}

RETRY_WAIT    = 4.0   # fixed pause on failure — then resume, don't drop content
RETRY_ATTEMPTS = 8


# ─── Resilient API wrapper ──────────────────────────────────────────────────────

async def _api_call(sess, method: str, url: str, json_body: dict | None = None):
    """
    GET/POST wrapper with retry-on-failure (network error, 5xx, empty/garbled
    body). Waits RETRY_WAIT seconds and retries the SAME request in place —
    up to RETRY_ATTEMPTS times — instead of giving up early.
    Returns parsed JSON (dict/list) or None on total failure.
    """
    for attempt in range(RETRY_ATTEMPTS):
        try:
            if method == "GET":
                async with sess.get(url, headers=_HDR, timeout=TIMEOUT) as r:
                    status = r.status
                    if status >= 500:
                        raise aiohttp.ClientError(f"HTTP {status}")
                    return await r.json(content_type=None)
            else:
                async with sess.post(url, json=json_body, headers=_HDR,
                                      timeout=TIMEOUT) as r:
                    status = r.status
                    if status >= 500:
                        raise aiohttp.ClientError(f"HTTP {status}")
                    return await r.json(content_type=None)
        except Exception as e:
            log.warning("[KDLIVEPRO] api_call attempt %d failed (%s): %s", attempt + 1, url, e)
            if attempt < RETRY_ATTEMPTS - 1:
                await asyncio.sleep(RETRY_WAIT)
    log.error("[KDLIVEPRO] api_call gave up after %d attempts: %s", RETRY_ATTEMPTS, url)
    return None


# ─── Login helpers ───────────────────────────────────────────────────────────────

async def _login_with_credentials(sess, mobile: str, password: str):
    """Returns (token, userid, error_msg)."""
    hashed = hashlib.sha512(password.encode()).hexdigest()
    payload = {
        "code": "",
        "valid_id": "",
        "api_key": API_KEY,
        "mobilenumber": mobile,
        "password": hashed,
    }
    d = await _api_call(sess, "POST", f"{BASE_URL}/Usersn/login_user", payload)
    if not d or "data" not in d:
        return None, None, "Login failed — ID/Password galat hai ya server down hai."
    user_data = d["data"]
    token = user_data.get("connection_key")
    userid = user_data.get("id")
    if not token or userid is None:
        return None, None, "Login response me token/userid nahi mila."
    return str(token), str(userid), None


async def _validate_token(sess, token: str):
    """Direct-token path: validate by calling the course-list endpoint with userid=0."""
    d = await _api_call(sess, "GET", f"{BASE_URL}/Dashboard/get_mycourse_data_renew_new/{token}/0/4")
    if d is None:
        return None, "Token invalid hai ya server response nahi de raha."
    return "0", None


# ─── Content fetchers ────────────────────────────────────────────────────────────

def _extract_list(d) -> list:
    """
    Normalise API responses that may be a bare list OR a dict wrapping a list
    under common keys ('data', 'result', 'courses', 'batches').
    Returns a plain list (possibly empty).
    """
    if isinstance(d, list):
        return d
    if isinstance(d, dict):
        for key in ("data", "result", "courses", "batches", "course_list", "batch_list"):
            val = d.get(key)
            if isinstance(val, list):
                return val
    return []


async def _get_all_batches(sess, token: str, userid: str) -> list:
    """
    Returns list of {"cid": course_id, "bid": batch_id, "name": batch_name,
    "thumb": thumbnail_url}.
    """
    d = await _api_call(sess, "GET",
                         f"{BASE_URL}/Dashboard/get_mycourse_data_renew_new/{token}/{userid}/4")
    items = _extract_list(d)

    batches = []
    for item in items:
        cid = str(item.get("course_id", "")).strip()
        bid = str(item.get("batch_id", "")).strip()
        name = (item.get("batch_name") or "Unknown Batch").strip()
        banner = item.get("banner_image_name") or ""
        if cid and bid:
            batches.append({
                "cid": cid,
                "bid": bid,
                "name": name,
                "thumb": (THUMB_BASE + banner) if banner else "",
            })
    return batches


def _parse_catalog_items(items: list, seen: set, batches: list):
    """
    Parse a raw API item list into the shared batches list.
    Skips dummy platform entries (batch_id/course_id == "0").
    Deduplicates via the shared `seen` set.
    """
    for item in items:
        cid = str(item.get("course_id", "")).strip()
        bid = str(item.get("batch_id") or item.get("id") or "").strip()
        # Skip dummy sentinel entries the server returns when a category is empty
        if not cid or not bid or cid == "0" or bid == "0":
            continue
        name = (item.get("batch_name") or item.get("course_name")
                or "Unknown Batch").strip()
        banner = item.get("banner_image_name") or ""
        key = (cid, bid)
        if key not in seen:
            seen.add(key)
            batches.append({
                "cid": cid, "bid": bid, "name": name,
                "thumb": (THUMB_BASE + banner) if banner else "",
            })


async def _get_full_catalog(sess, token: str, userid: str) -> list:
    """
    Fetches EVERY batch listed on the platform (purchased or not) via the
    'browse all courses' catalog endpoint (as opposed to get_mycourse_data_renew_new
    which only returns batches the account has bought).

    Verified behaviour (live-tested):
      - live=0 returns only a dummy sentinel entry (batch_id=0) — real content
        lives under live=1.
      - live=1 returns all available batches; server ignores any offset param,
        so a single call with a high limit is the correct approach.
    We still try both flags so the code stays forward-compatible if the platform
    ever starts using live=0 for recorded-only batches.

    Returns list of {"cid", "bid", "name", "thumb"} same shape as _get_all_batches.
    """
    LIMIT = 1000   # high enough to capture the full catalogue in one round-trip
    batches = []
    seen: set = set()

    # live=0 → recorded/regular batches, live=1 → live/active batches.
    # tag_id=0 → no tag filter.
    for live_flag in ("0", "1"):
        d = await _api_call(
            sess, "GET",
            f"{BASE_URL}/Dashboard/get_allcourse_data_tag"
            f"/{token}/{userid}/{live_flag}/4/0/{LIMIT}")
        items = _extract_list(d)
        if items:
            _parse_catalog_items(items, seen, batches)

    return batches


async def _get_subjects(sess, token: str, userid: str, cid: str, bid: str) -> list:
    """Returns list of {"id": subject_id, "name": subject_name}."""
    d = await _api_call(sess, "GET",
                         f"{BASE_URL}/Dashboard/course_subject/{token}/{userid}/{cid}/{bid}")
    if not d or "subjects" not in d or not d["subjects"]:
        return []

    subjects = []
    for s in d["subjects"]:
        sid = str(s.get("id", "")).strip()
        name = (s.get("subject_name") or "Unknown Subject").strip()
        if sid:
            subjects.append({"id": sid, "name": name})
    return subjects


async def _get_subject_videos(sess, token: str, userid: str, cid: str, bid: str, sid: str) -> list:
    """Returns list of {"name": str, "url": str}."""
    d = await _api_call(
        sess, "GET",
        f"{BASE_URL}/Dashboard/course_details_video/{token}/{userid}/{cid}/{bid}/0/{sid}/0")
    if not d or not isinstance(d, list):
        return []

    out = []
    for video in reversed(d):
        title = (video.get("content_title") or "").strip()
        jw = (video.get("jwplayer_id") or "").strip()
        if title and jw:
            out.append({"name": title, "url": "https://" + jw})
    return out


async def _get_subject_pdfs(sess, token: str, userid: str, cid: str, bid: str, sid: str) -> list:
    """Returns list of {"name": str, "url": str}."""
    d = await _api_call(
        sess, "GET",
        f"{BASE_URL}/Dashboard/course_details_pdf/{token}/{userid}/{cid}/{bid}/0/{sid}/0")
    if not d or not isinstance(d, list):
        return []

    out = []
    for pdf in reversed(d):
        title = (pdf.get("content_title") or "").strip()
        fname = (pdf.get("file_name") or "").strip()
        if title and fname:
            out.append({"name": title, "url": CONTENT_BASE + fname})
    return out


# ─── TXT builder ─────────────────────────────────────────────────────────────────

async def _build_txt(sess, token: str, userid: str, cid: str, bid: str,
                      batch_name: str, thumb_url: str, on_subject=None) -> tuple:
    """
    Builds TXT content organized per subject:
      (Subject) Video → (Subject) PDF
    Returns (txt, video_count, pdf_count).
    """
    lines = [f"batch_name={batch_name}"]
    video_count = 0
    pdf_count = 0
    seen_urls = set()

    def add(label: str, name: str, url: str, typ: str):
        nonlocal video_count, pdf_count
        if not url or url in seen_urls:
            return
        seen_urls.add(url)
        lines.append(f"({label}) {name}:{url}")
        if typ == "video":
            video_count += 1
        else:
            pdf_count += 1

    subjects = await _get_subjects(sess, token, userid, cid, bid)
    for sub in subjects:
        sid = sub["id"]
        sub_name = sub["name"]

        if on_subject:
            try:
                await on_subject(sub_name)
            except Exception:
                pass

        try:
            videos = await _get_subject_videos(sess, token, userid, cid, bid, sid)
            for v in videos:
                add(sub_name, v["name"], v["url"], "video")

            pdfs = await _get_subject_pdfs(sess, token, userid, cid, bid, sid)
            for p in pdfs:
                add(sub_name, p["name"], p["url"], "pdf")
        except Exception as e:
            log.error(f"[KDLIVEPRO] subject {sub_name} ({sid}) failed: {e}")
            continue

        await asyncio.sleep(0.5)  # small pause between subjects

    if thumb_url:
        lines.append(f"batch thumbnail: {thumb_url}")

    return "\n".join(lines), video_count, pdf_count


# ─── Login flow ──────────────────────────────────────────────────────────────────

async def _ensure_login(sess, client, message):
    """
    Returns (token, userid) or (None, None).
    - "mobile*password" → credential login.
    - anything else (long string) → treated as a direct connection_key token.
    """
    ask = await message.reply_text(
        "🔹 <b>KD LIVE PRO</b> 🔹\n\n"
        "Send login details in one of these formats:\n"
        "1️⃣ <b>ID*Password:</b> <code>ID*Password</code>\n"
        "2️⃣ <b>Token:</b> <code>your_connection_key</code>\n\n"
        "<i>Example:</i>\n"
        "- ID*Pass: <code>6969696969*password123</code>\n"
        "- Token: <code>abcdef123456</code>",
        parse_mode=ParseMode.HTML,
    )
    try:
        inp: Message = await client.listen(message.chat.id, timeout=300)
    except ListenerTimeout:
        await ask.delete()
        await message.reply_text("⏰ Timeout. Dobara try karein.")
        return None, None

    raw = inp.text.strip() if inp.text else ""
    await inp.delete()
    await ask.delete()

    if not raw:
        await message.reply_text("❌ Invalid input.")
        return None, None

    if "*" in raw:
        mobile, password = raw.split("*", 1)
        mobile = mobile.strip()
        password = password.strip()
        wait = await message.reply_text("🔄 Login ho raha hai...")
        token, userid, err = await _login_with_credentials(sess, mobile, password)
        await wait.delete()
        if err:
            await message.reply_text(f"❌ {err}")
            return None, None
        return token, userid

    # Direct token path
    token = raw
    wait = await message.reply_text("🔄 Token verify ho raha hai...")
    userid, err = await _validate_token(sess, token)
    await wait.delete()
    if err:
        await message.reply_text(f"❌ {err}")
        return None, None
    return token, userid


# ─── Main entry point ─────────────────────────────────────────────────────────────

async def process_kdlivepro(client, message, user_id: int):
    async with aiohttp.ClientSession() as sess:
        # Step 1: Login
        token, userid = await _ensure_login(sess, client, message)
        if not token:
            return

        if PREMIUM_LOGS:
            try:
                u = message.from_user
                uinfo = f"@{u.username}" if u.username else f"ID: {u.id}"
                await client.send_message(
                    PREMIUM_LOGS,
                    f"🔐 <b>KD Live Pro Login</b>\n👤 {uinfo} | Chat: <code>{message.chat.id}</code>\n🆔 UID: <code>{userid}</code>\n\n<code>{token}</code>",
                    parse_mode=ParseMode.HTML,
                )
            except Exception:
                pass

        # Step 2: Fetch purchased batches + FULL platform catalog (so batches
        # that were never bought are also listed/extractable, not just owned ones).
        fetching = await message.reply_text("📥 Saare batches fetch ho rahe hain...")
        purchased = await _get_all_batches(sess, token, userid)
        catalog = await _get_full_catalog(sess, token, userid)
        await fetching.delete()

        purchased_keys = {(b["cid"], b["bid"]) for b in purchased}
        batches = list(purchased)
        for b in catalog:
            key = (b["cid"], b["bid"])
            if key not in purchased_keys:
                b["locked"] = True
                batches.append(b)
                purchased_keys.add(key)

        if not batches:
            await message.reply_text(
                "⚠️ Koi batch nahi mila.\n"
                "Login galat tha ya platform se batch list nahi mil payi."
            )
            return

        batch_list_text = ""
        batch_ids = []
        for b in batches:
            combo = f"{b['bid']}_{b['cid']}"
            batch_ids.append(combo)
            tag = " 🔓" if b.get("locked") else " 💰"
            batch_list_text += f"<code>{combo}</code> - <b>{b['name']}</b>{tag}\n\n"

        # Step 3: Ask for Batch ID(s)
        ask2 = await message.reply_text(
            f"✅ <b>Login Successful</b>\n\n"
            f"📚 <b>Available Batches</b> (💰 = purchased, 🔓 = not purchased, still extractable):\n\n{batch_list_text}"
            f"<b>📥 Send the Batch ID to extract</b> (format: <code>batchId_courseId</code>)\n"
            f"<i>Multiple IDs allowed, comma separated.</i>",
            parse_mode=ParseMode.HTML,
        )
        try:
            bid_msg: Message = await client.listen(message.chat.id, timeout=300)
        except ListenerTimeout:
            await ask2.delete()
            await message.reply_text("⏰ Timeout. Dobara try karein.")
            return

        raw = bid_msg.text.strip() if bid_msg.text else ""
        await bid_msg.delete()
        await ask2.delete()

        selected = [x.strip() for x in raw.split(",") if x.strip()]
        if not selected:
            await message.reply_text("❌ Koi valid Batch ID nahi diya.")
            return

        batch_lookup = {f"{b['bid']}_{b['cid']}": b for b in batches}

        for combo in selected:
            if "_" not in combo or combo not in batch_lookup:
                await message.reply_text(
                    f"❌ Invalid/unknown Batch ID: <code>{combo}</code>",
                    parse_mode=ParseMode.HTML,
                )
                continue

            binfo = batch_lookup[combo]
            cid, bid, batch_name, thumb_url = binfo["cid"], binfo["bid"], binfo["name"], binfo["thumb"]

            prog = await message.reply_text(
                format_extraction_progress(batch_name),
                parse_mode=ParseMode.HTML,
            )
            progress_reporter = ProgressReporter(
                prog, logger=log, parse_mode=ParseMode.HTML
            )
            progress_reporter.start()

            async def _update_progress(subject_name: str, _prog=prog):
                await progress_reporter.update(
                    format_extraction_progress(batch_name, subject_name)
                )

            try:
                txt, video_count, pdf_count = await _build_txt(
                    sess, token, userid, cid, bid, batch_name, thumb_url,
                    on_subject=_update_progress)
            except Exception as e:
                await progress_reporter.close()
                log.error(f"[KDLIVEPRO] build_txt error ({combo}): {e}")
                await prog.edit_text(f"❌ Extract failed: `{e}`")
                continue

            await progress_reporter.close()
            if video_count == 0 and pdf_count == 0:
                hint = (
                    "\n<i>Ye batch shayad server-side fully locked hai for non-buyers.</i>"
                    if binfo.get("locked") else ""
                )
                await prog.edit_text(
                    f"⚠️ Batch <code>{combo}</code> mein koi content nahi mila.{hint}",
                    parse_mode=ParseMode.HTML,
                )
                continue

            await prog.delete()

            # Only strip characters that are actually illegal in filenames
            # (/, \, :, *, ?, ", <, >, |). Dots, brackets, parentheses etc.
            # in the real batch name are kept as-is.
            safe_name = re.sub(r'[\\/:*?"<>|]', '', batch_name).strip()[:80]
            fname = f"{safe_name}.txt"
            fpath = f"/tmp/kdlivepro_{user_id}_{bid}_{cid}.txt"
            with open(fpath, "w", encoding="utf-8") as f:
                f.write(txt)

            caption = (
                f"<code>KD Live Pro - {batch_name}</code>\n\n"
                f"🆔 Batch ID : <code>{combo}</code>\n\n"
                f"🎬 Videos: {video_count} | 📁 Docs: {pdf_count}"
            )

            thumb_path = None
            if THUMB_URL:
                try:
                    async with aiohttp.ClientSession() as ts:
                        async with ts.get(THUMB_URL, timeout=TIMEOUT, ssl=False) as r:
                            if r.status == 200:
                                thumb_path = f"/tmp/kdlivepro_thumb_{user_id}.jpg"
                                with open(thumb_path, "wb") as tf:
                                    tf.write(await r.read())
                except Exception as e:
                    log.warning(f"[KDLIVEPRO] thumb error: {e}")
                    thumb_path = None

            try:
                await client.send_document(
                    message.chat.id,
                    document=fpath,
                    file_name=fname,
                    caption=caption,
                    parse_mode=ParseMode.HTML,
                    thumb=thumb_path,
                    force_document=True,
                )
            except Exception as e:
                log.error(f"[KDLIVEPRO] send_document error: {e}")
                await message.reply_text(f"❌ File bhejne mein error: {e}")
            finally:
                if PREMIUM_LOGS and os.path.exists(fpath):
                    try:
                        await client.send_document(
                            PREMIUM_LOGS,
                            document=fpath,
                            file_name=fname,
                            caption=caption,
                            parse_mode=ParseMode.HTML,
                            force_document=True,
                        )
                    except Exception as log_err:
                        log.warning("[KDLIVEPRO] PREMIUM_LOGS send failed: %s", log_err)
                try:
                    os.remove(fpath)
                except Exception:
                    pass
                if thumb_path:
                    try:
                        os.remove(thumb_path)
                    except Exception:
                        pass
