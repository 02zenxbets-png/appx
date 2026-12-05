"""
Chandra Academy (VideoCrypt) Pro — Full Extractor
==================================================
Backend : VideoCrypt (chandraacademy.videocrypt.in)
Auth    : Phone + Password (ci_session + CSRF based)

Flow:
  1. Ask phone + password → login
  2. Fetch ALL enrolled courses from /web/Home/index
  3. User picks a course (or "all")
  4. For each course:
     a. Scrape tile_inputs from course page
     b. Process VIDEO tile:
        - Call layer2 per subject → collect UNIQUE topics (deduped by id)
        - Call layer3 per unique topic → get videos
        - Label = topic_title (e.g. "INDIAN GEOGRAPHY (CHANDRA SIR)")
     c. Process PDF tile  → subjects → topics → PDFs
  5. Build TXT → send

Output format:
  (Topic Title) Video Title:URL
  (Subject Title) PDF Title:URL

CSRF rotates after EVERY API call — always read decoded["token"].
"""

import asyncio
import base64
import json
import logging
import os
import re

import aiohttp
from pyrogram.enums import ParseMode
from pyrogram.types import Message

from Extractor import app
from Extractor.modules.progress import format_extraction_progress
from config import PREMIUM_LOGS, THUMB_URL
from Extractor.core.mongo.chandra_db import (
    save_chandra_creds,
    get_chandra_creds,
    delete_chandra_creds,
)

try:
    from pyromod.exceptions import ListenerTimeout
except ImportError:
    try:
        from pyromod.listen import ListenerTimeout
    except ImportError:
        class ListenerTimeout(Exception):
            pass

log = logging.getLogger(__name__)

SUBDOMAIN = "chandraacademy"
BASE_URL  = f"https://{SUBDOMAIN}.videocrypt.in"
TIMEOUT   = aiohttp.ClientTimeout(total=30)

_HDR = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/javascript, */*; q=0.01",
    "X-Requested-With": "XMLHttpRequest",
}


# ─── Helpers ─────────────────────────────────────────────────────────────────

def _decode_vc(raw: dict) -> dict:
    r = raw.get("response", "")
    if not r:
        return raw
    padded = r + "=" * ((4 - len(r) % 4) % 4)
    try:
        return json.loads(base64.b64decode(padded).decode("utf-8"))
    except Exception as e:
        log.error(f"[CHANDRA] decode error: {e}")
        return {}


def _compute_layer(revert_api: str) -> int:
    """
    VideoCrypt JS logic:
      layerarr[1] == "1" -> layer = 2
      layerarr[1] == "2" -> layer = 3
      layerarr[1] == "3" -> layer = 1
      else               -> layer = 2  (for "0#0#0#0")
    """
    parts = revert_api.split("#")
    idx = parts[1] if len(parts) > 1 else "0"
    return {1: 2, 2: 3, 3: 1}.get(int(idx) if idx.isdigit() else 0, 2)


def _extract_org_id(html: str) -> str:
    """
    Extract numeric org_id from page HTML.
    Tries multiple patterns: appapi MPD URL, cloudfront admin path,
    JSON fields, JS variables.
    """
    for pat in [
        r'appapi\.videocrypt\.in/(\d{4,})',
        r'cloudfront\.net/(\d{3,})/admin_v1',
        r'"org_id"\s*:\s*"?(\d{4,})"?',
        r'orgId\s*[=:]\s*"?(\d{4,})"?',
        r'/(\d{4,})/admin_v1',
    ]:
        m = re.search(pat, html, re.I)
        if m:
            return m.group(1)
    return ""


def _video_token(video: dict) -> str:
    """
    Extract the videocrypt DRM videotoken from a video object's extra_params.
    Returns non-empty string if this video needs /web/Auth/video call for MPD URL.
    "0" and "" mean no real token (non-DRM or unpurchased).
    """
    ep = video.get("extra_params") or {}
    if isinstance(ep, dict):
        t = ep.get("videotoken", "")
        if t and t != "0":
            return t
    return ""


def _best_url(video: dict, org_id: str = "", auth_url: str = "") -> str:
    """
    Returns best playable URL for a video item.

    Priority order:
      DRM with auth_url → use auth_url directly (from /web/Auth/video response)
      DRM w/o auth_url  → file_url if .mpd, else construct from org_id+vdc_id
      Non-DRM           → m3u8 (file_url), then bitrate_urls objects
    
    auth_url: pre-fetched MPD URL from /web/Auth/video (for DRM videos)
    """
    is_drm   = (video.get("is_drm_protected") == "1" or video.get("is_drm") == "1")
    file_url = (video.get("file_url") or "").strip()

    if is_drm:
        if auth_url:
            return auth_url
        if ".mpd" in file_url:
            return file_url
        vdc_id = (video.get("vdc_id") or "").strip()
        if vdc_id and org_id:
            return f"https://appapi.videocrypt.in/{org_id}/{vdc_id}.mpd"
        if vdc_id:
            return f"https://appapi.videocrypt.in/{SUBDOMAIN}/{vdc_id}.mpd"
        return ""

    # Non-DRM: prefer full m3u8
    if ".m3u8" in file_url:
        return file_url

    # bitrate_urls may be list of objects {"title": "720p30", "url": "..."}
    # (present when account has purchase access)
    bitrate_urls = video.get("bitrate_urls") or []
    if bitrate_urls and isinstance(bitrate_urls[0], dict):
        for quality in ("720p30", "480p30", "360p30", "240p30"):
            for b in bitrate_urls:
                if b.get("title") == quality and b.get("url"):
                    return b["url"]
        for b in reversed(bitrate_urls):
            if b.get("url"):
                return b["url"]

    return ""


def _pdf_url(item: dict, org_id: str = "") -> str:
    """Extract PDF URL from a PDF content item."""
    file_url = (item.get("file_url") or "").strip()
    if file_url and (".pdf" in file_url.lower() or "cloudfront" in file_url):
        return file_url

    file_id = item.get("file_id") or item.get("id") or ""
    if file_id and org_id:
        return (
            f"https://d1u60zdbmvay4h.cloudfront.net/"
            f"{org_id}/admin_v1/file_manager/pdf/{file_id}.pdf"
        )
    return ""


# ─── Auth ─────────────────────────────────────────────────────────────────────

async def _login(sess: aiohttp.ClientSession, phone: str, password: str):
    """Returns (csrf_token, jwt, user_id) or (None, None, None) on failure."""
    try:
        async with sess.get(
            f"{BASE_URL}/web/Auth/login",
            headers={"User-Agent": _HDR["User-Agent"]},
            timeout=TIMEOUT, ssl=False,
        ) as r:
            csrf_cookie = r.cookies.get("csrf_name")
            csrf_val = csrf_cookie.value if csrf_cookie else ""
    except Exception as e:
        log.error(f"[CHANDRA] get_login_page error: {e}")
        return None, None, None

    if not csrf_val:
        log.error("[CHANDRA] no csrf_name cookie on login page")
        return None, None, None

    try:
        async with sess.post(
            f"{BASE_URL}/web/Auth/login",
            data={
                "username":  phone,
                "password":  password,
                "mobile":    phone,
                "url":       "/web/Course/index",
                "csrf_name": csrf_val,
            },
            headers={
                **_HDR,
                "Content-Type": "application/x-www-form-urlencoded",
                "Referer": f"{BASE_URL}/web/Auth/login",
                "Origin":  BASE_URL,
            },
            timeout=TIMEOUT, ssl=False,
        ) as r:
            raw = await r.json(content_type=None)
    except Exception as e:
        log.error(f"[CHANDRA] post_login error: {e}")
        return None, None, None

    dec = _decode_vc(raw)
    if not dec.get("status"):
        log.warning(f"[CHANDRA] login failed: {dec.get('message', '?')}")
        return None, None, None

    new_csrf = dec.get("token") or raw.get("token") or csrf_val
    jwt      = (dec.get("data") or {}).get("jwt", "")
    user_id  = dec.get("ids", "")
    return new_csrf, jwt, user_id


# ─── Course listing ───────────────────────────────────────────────────────────

def _parse_courses_from_html(html: str) -> dict:
    """
    Parse all course_details_test?id=NNN links from a page HTML.
    Returns dict {cid: name} — name may be empty string if not found.
    """
    found_ids = list(dict.fromkeys(re.findall(r'course_details_test\?id=(\d+)', html)))
    result = {}
    for cid in found_ids:
        idx   = html.find(f'course_details_test?id={cid}')
        block = html[max(0, idx - 800): idx + 800]
        name  = ""
        for pat in [
            r'<h[1-6][^>]*>([^<]{4,100})</',
            r'alt="([^"]{4,100})"',
            r'title="([^"]{4,100})"',
            r'<p[^>]*class="[^"]*title[^"]*"[^>]*>([^<]{4,100})</',
            r'<div[^>]*class="[^"]*title[^"]*"[^>]*>([^<]{4,100})</',
            r'<span[^>]*>([^<]{4,100})</span>',
        ]:
            m = re.search(pat, block, re.I | re.S)
            if m:
                candidate = re.sub(r'\s+', ' ', m.group(1)).strip()
                if 4 < len(candidate) < 150:
                    name = candidate
                    break
        result[cid] = name
    return result


async def _get_all_courses(sess: aiohttp.ClientSession, csrf: str) -> list[dict]:
    """
    Fetch ALL batches — including old/expired/hidden ones — by scraping
    multiple pages:
      1. /web/Home/index        — currently active enrolled courses
      2. /web/Course/index      — full course catalog (includes old batches)
      3. /web/Home/get_my_courses (AJAX) — full enrollment history if available
    Results are merged and deduplicated by course ID.
    Returns list of {"id": str, "name": str}.
    """
    merged: dict[str, str] = {}   # cid -> name

    pages_to_scrape = [
        f"{BASE_URL}/web/Home/index",
        f"{BASE_URL}/web/Course/index",
    ]

    # Scrape both HTML pages concurrently
    async def _fetch_page(url: str) -> str:
        try:
            async with sess.get(
                url,
                headers={**_HDR, "Accept": "text/html,*/*"},
                timeout=TIMEOUT, ssl=False,
            ) as r:
                return await r.text()
        except Exception as e:
            log.warning(f"[CHANDRA] fetch {url} error: {e}")
            return ""

    htmls = await asyncio.gather(*[_fetch_page(u) for u in pages_to_scrape])
    for html in htmls:
        if html:
            parsed = _parse_courses_from_html(html)
            for cid, name in parsed.items():
                if cid not in merged or (not merged[cid] and name):
                    merged[cid] = name

    # Also try AJAX endpoints that some VideoCrypt platforms expose
    ajax_endpoints = [
        ("/web/Home/get_my_courses",     {}),
        ("/web/Course/get_all_courses",  {}),
        ("/web/Home/enrolled_courses",   {}),
        ("/web/Course/my_courses",       {"csrf_name": csrf}),
    ]
    for path, extra_data in ajax_endpoints:
        try:
            data = {"csrf_name": csrf, **extra_data}
            async with sess.post(
                f"{BASE_URL}{path}",
                data=data,
                headers={**_HDR, "Content-Type": "application/x-www-form-urlencoded"},
                timeout=aiohttp.ClientTimeout(total=8),
                ssl=False,
            ) as r:
                if r.status != 200:
                    continue
                raw = await r.json(content_type=None)
                dec = _decode_vc(raw) if isinstance(raw, dict) else {}
                # Try to find course id/name pairs in the decoded response
                items = dec.get("data") or dec.get("courses") or dec.get("result") or []
                if isinstance(items, list):
                    for item in items:
                        if not isinstance(item, dict):
                            continue
                        cid  = str(item.get("id") or item.get("course_id") or item.get("batch_id") or "")
                        name = str(item.get("name") or item.get("title") or item.get("course_name") or item.get("batch_name") or "")
                        if cid and cid not in merged:
                            merged[cid] = name
                        elif cid and not merged.get(cid) and name:
                            merged[cid] = name
        except Exception:
            pass   # AJAX endpoint doesn't exist — skip silently

    if not merged:
        log.warning("[CHANDRA] no course IDs found on any page")
        return []

    return [
        {"id": cid, "name": name or f"Course {cid}"}
        for cid, name in merged.items()
    ]


# ─── API wrapper ──────────────────────────────────────────────────────────────

async def _post_vc(sess: aiohttp.ClientSession, path: str, data: dict,
                   course_id: str, csrf: str):
    data["csrf_name"] = csrf
    try:
        async with sess.post(
            f"{BASE_URL}{path}",
            data=data,
            headers={
                **_HDR,
                "Content-Type": "application/x-www-form-urlencoded",
                "Referer": f"{BASE_URL}/web/Course/course_details_test?id={course_id}",
            },
            timeout=TIMEOUT, ssl=False,
        ) as r:
            raw = await r.json(content_type=None)
    except Exception as e:
        log.error(f"[CHANDRA] post {path} error: {e}")
        return {}, csrf

    dec      = _decode_vc(raw)
    new_csrf = dec.get("token") or raw.get("token") or csrf
    return dec, new_csrf


# ─── Course page tile scraping + org_id extraction ───────────────────────────

async def _get_tile_inputs_and_org(sess: aiohttp.ClientSession,
                                    course_id: str) -> tuple[list, str]:
    """
    Scrapes course page for:
      - tile_input strings (AES-encrypted, passed as-is to tiles_data API)
      - org_id (numeric, for MPD/PDF URL construction)
    Returns (tile_inputs_list, org_id_str).
    """
    try:
        async with sess.get(
            f"{BASE_URL}/web/Course/course_details_test?id={course_id}",
            headers={**_HDR, "Accept": "text/html,*/*"},
            timeout=TIMEOUT, ssl=False,
        ) as r:
            html = await r.text()
    except Exception as e:
        log.error(f"[CHANDRA] get_tile_inputs error: {e}")
        return [], ""

    found = re.findall(r'[A-Za-z0-9+/]{50,}={1,2}:[A-Za-z0-9+/]{20,}={0,2}', html)
    tiles  = list(dict.fromkeys(found))
    org_id = _extract_org_id(html)

    log.info(f"[CHANDRA] course {course_id} → org_id={org_id!r}, tiles={len(tiles)}")
    return tiles, org_id


# ─── Layer-two helper ─────────────────────────────────────────────────────────

async def _get_layer_two(sess, course_id, layer, revert_api, subject_id,
                         tile_id, topic_id, type_, title, tile_input, csrf, page=1):
    obj = {
        "course_id":              str(course_id),
        "parent_id":              "0",
        "layer":                  layer,
        "page":                   page,
        "revert_api":             revert_api,
        "subject_id":             str(subject_id),
        "tile_id":                tile_id,
        "topic_id":               str(topic_id),
        "type":                   type_,
        "title":                  title,
        "content_berdcrumb_data": tile_input,
    }
    encoded = base64.b64encode(
        json.dumps(obj, separators=(",", ":")).encode()
    ).decode()

    dec, csrf = await _post_vc(
        sess, "/web/Course/get_layer_two_data",
        {"layer_two_input_data": encoded, "content": "content"},
        course_id, csrf,
    )

    d = dec.get("data", {})
    if isinstance(d, dict):
        return d.get("list", []), int(d.get("layer", layer) or layer), csrf
    if isinstance(d, list):
        return d, layer, csrf
    return [], layer, csrf


# ─── DRM auth helper ──────────────────────────────────────────────────────────

async def _auth_video(sess: aiohttp.ClientSession, video: dict,
                      course_id: str, csrf: str) -> tuple[str, str]:
    """
    For DRM videos: calls POST /web/Auth/video with the video's extra_params.videotoken.

    Returns (mpd_url, pallycon_token) on success, ("", "") otherwise.

    The pallycon_token must be sent as the 'pallycon-customdata-v2' header
    when requesting a Widevine license from:
      https://license.videocrypt.com/validateLicense

    A videotoken of "0" or "" means the user has no purchase access → skipped.
    """
    token = _video_token(video)
    if not token:
        return "", ""

    dec, _ = await _post_vc(
        sess, "/web/Auth/video",
        {"token": token},
        course_id, csrf,
    )
    data = dec.get("data") or {}
    if not isinstance(data, dict):
        return "", ""
    mpd_url        = (data.get("file_url") or "").strip()
    pallycon_token = (data.get("token") or "").strip()
    return mpd_url, pallycon_token


# ─── TXT builder ──────────────────────────────────────────────────────────────

async def _build_txt(sess: aiohttp.ClientSession, course_id: str, csrf: str):
    """
    Extract ALL video + PDF links for a course.

    Label strategy:
      - When layer2 returns topics → use topic_title as the label in parens
        e.g. "(INDIAN GEOGRAPHY (CHANDRA SIR)) Class-1 Intro:URL"
      - When already at video level (layer_got==3 or layer1==3) → use subj_title

    Topic deduplication:
      Multiple subjects may map to the SAME topic. Track seen topic IDs
      and call layer3 only once per unique topic — avoids N×M redundant calls.

    Locked bypass:
      is_locked check removed — API call made regardless.
      Videos with no URL (locked/unavailable) are silently skipped.

    Output format: (Label) Title:URL   — no [type] suffix, no extra brackets.
    Returns (txt_content, course_name, video_count, pdf_count, new_csrf).
    """
    tile_inputs, org_id = await _get_tile_inputs_and_org(sess, course_id)
    if not tile_inputs:
        return "", f"Course {course_id}", 0, 0, csrf

    lines       = []
    video_count = 0
    pdf_count   = 0
    seen_urls   = set()
    course_name = f"Chandra Course {course_id}"

    def add_video(label: str, title: str, url: str):
        nonlocal video_count
        if not url or url in seen_urls:
            return
        seen_urls.add(url)
        lines.append(f"({label}) {title}:{url}")
        video_count += 1

    def add_pdf(label: str, title: str, url: str):
        nonlocal pdf_count
        if not url or url in seen_urls:
            return
        seen_urls.add(url)
        lines.append(f"({label}) {title}:{url}")
        pdf_count += 1

    # ── Process each tile ───────────────────────────────────────────────────
    for ti in tile_inputs:
        dec, csrf = await _post_vc(
            sess, "/web/Course/tiles_data",
            {"tile_input": ti}, course_id, csrf,
        )

        tile_type  = dec.get("type", "")
        tile_id    = int(dec.get("tile_id") or 0)
        revert_api = dec.get("revert_api", "0#0#0#0")
        data_f     = dec.get("data", {})
        subjects   = data_f.get("list", []) if isinstance(data_f, dict) else []

        if not tile_type or not subjects:
            continue

        # If org_id not found in page, try to extract from tiles response
        if not org_id:
            resp_str = json.dumps(dec)
            org_id = _extract_org_id(resp_str)

        layer1 = _compute_layer(revert_api)

        # ── VIDEO tile ──────────────────────────────────────────────────────
        if tile_type == "video":
            # seen_topic_ids: deduplicate topics that map from multiple subjects
            seen_topic_ids: set = set()

            for subj in subjects:
                subj_id    = subj.get("id", "")
                subj_title = (subj.get("title") or "Unknown").strip()

                items, layer_got, csrf = await _get_layer_two(
                    sess, course_id, layer1, revert_api,
                    subject_id=subj_id, tile_id=tile_id,
                    topic_id="0", type_="video",
                    title=subj_title, tile_input=ti, csrf=csrf,
                )

                if int(layer_got) == 3 or layer1 == 3:
                    # Directly at video level — use subject as label
                    for v in items:
                        auth_url, _ = await _auth_video(sess, v, course_id, csrf)
                        url = _best_url(v, org_id, auth_url)
                        add_video(subj_title, (v.get("title") or "Video").strip(), url)

                else:
                    # items = topic list — deduplicate by topic id
                    for topic in items:
                        topic_id_val = str(topic.get("id", ""))
                        if not topic_id_val or topic_id_val in seen_topic_ids:
                            continue
                        seen_topic_ids.add(topic_id_val)

                        # Use topic title as the label in output
                        topic_title = (topic.get("title") or subj_title).strip()

                        page = 1
                        while True:
                            videos, _, csrf = await _get_layer_two(
                                sess, course_id, 3, revert_api,
                                subject_id="0", tile_id=0,
                                topic_id=topic_id_val, type_="video",
                                title=topic_title, tile_input=ti,
                                csrf=csrf, page=page,
                            )
                            for v in videos:
                                auth_url, _ = await _auth_video(sess, v, course_id, csrf)
                                url = _best_url(v, org_id, auth_url)
                                add_video(
                                    topic_title,
                                    (v.get("title") or "Video").strip(),
                                    url,
                                )
                            if len(videos) < 10:
                                break
                            page += 1
                            await asyncio.sleep(0.2)

                        await asyncio.sleep(0.2)

                await asyncio.sleep(0.1)

        # ── PDF tile ────────────────────────────────────────────────────────
        elif tile_type == "pdf":
            seen_topic_ids_pdf: set = set()

            for subj in subjects:
                subj_id    = subj.get("id", "")
                subj_title = (subj.get("title") or "Notes").strip()

                items, layer_got, csrf = await _get_layer_two(
                    sess, course_id, layer1, revert_api,
                    subject_id=subj_id, tile_id=tile_id,
                    topic_id="0", type_="pdf",
                    title=subj_title, tile_input=ti, csrf=csrf,
                )

                if int(layer_got) == 3 or layer1 == 3:
                    for p in items:
                        url = _pdf_url(p, org_id)
                        add_pdf(subj_title, (p.get("title") or "Notes").strip(), url)

                else:
                    for topic in items:
                        topic_id_val = str(topic.get("id", ""))
                        if not topic_id_val or topic_id_val in seen_topic_ids_pdf:
                            continue
                        seen_topic_ids_pdf.add(topic_id_val)

                        topic_title = (topic.get("title") or subj_title).strip()

                        page = 1
                        while True:
                            pdfs, _, csrf = await _get_layer_two(
                                sess, course_id, 3, revert_api,
                                subject_id="0", tile_id=0,
                                topic_id=topic_id_val, type_="pdf",
                                title=topic_title, tile_input=ti,
                                csrf=csrf, page=page,
                            )
                            for p in pdfs:
                                url = _pdf_url(p, org_id)
                                add_pdf(
                                    topic_title,
                                    (p.get("title") or "PDF").strip(),
                                    url,
                                )
                            if len(pdfs) < 10:
                                break
                            page += 1
                            await asyncio.sleep(0.2)

                        await asyncio.sleep(0.2)

                await asyncio.sleep(0.1)

    return "\n".join(lines), course_name, video_count, pdf_count, csrf


# ─── Thumbnail downloader ─────────────────────────────────────────────────────

async def _download_thumb(url: str, path: str) -> bool:
    if not url:
        return False
    try:
        async with aiohttp.ClientSession() as ts:
            async with ts.get(url, timeout=TIMEOUT, ssl=False) as tr:
                if tr.status == 200:
                    with open(path, "wb") as tf:
                        tf.write(await tr.read())
                    return True
    except Exception as e:
        log.warning(f"[CHANDRA] thumb error: {e}")
    return False


# ─── Send helper ──────────────────────────────────────────────────────────────

async def _send_txt(client, chat_id: int, user_id: int, fpath: str, fname: str,
                    caption: str, log_caption: str):
    thumb_path = f"/tmp/chandra_thumb_{user_id}.jpg"
    has_thumb  = await _download_thumb(THUMB_URL, thumb_path)
    if not has_thumb:
        thumb_path = None

    try:
        await client.send_document(
            chat_id=chat_id,
            document=fpath,
            caption=caption,
            thumb=thumb_path,
            file_name=fname,
        )
    except Exception as e:
        log.error(f"[CHANDRA] send_document error: {e}")
        raise

    try:
        mention = f'<a href="tg://user?id={user_id}">{user_id}</a>'
        await client.send_document(
            chat_id=PREMIUM_LOGS,
            document=fpath,
            caption=f"#ChandraAcademy\n👤 {mention}\n{log_caption}",
            parse_mode=ParseMode.HTML,
            file_name=fname,
        )
    except Exception as e:
        log.warning(f"[CHANDRA] log_channel error: {e}")

    for p in [fpath, thumb_path]:
        try:
            if p:
                os.remove(p)
        except Exception:
            pass


# ─── Login helper (for re-use in main handler) ────────────────────────────────

async def _do_login_flow(client, message, status_msg, user_id: int, sess):
    """
    Ask user for Number*Password in one message.
    Returns (csrf, jwt, uid, phone, password) on success, or all-None on failure/timeout.
    """
    await status_msg.edit_text(
        "<b>📱 Chandra Academy Pro</b>\n\n"
        "Apna credentials ek message mein bhejo:\n"
        "<code>Number*Password</code>\n\n"
        "<i>Example: <code>9876543210*mypassword</code></i>",
        parse_mode=ParseMode.HTML,
    )

    try:
        inp: Message = await client.listen(
            message.chat.id, timeout=300
        )
        raw = (inp.text or "").strip()
        await inp.delete(True)
    except ListenerTimeout:
        await status_msg.edit_text("⏰ Timeout! Please try again.")
        return None, None, None, None, None

    if "*" not in raw:
        await status_msg.edit_text(
            "❌ Format galat hai.\n"
            "Sahi format: <code>Number*Password</code>",
            parse_mode=ParseMode.HTML,
        )
        return None, None, None, None, None

    phone, _, password = raw.partition("*")
    phone    = phone.strip()
    password = password.strip()

    if not re.match(r"^\d{10}$", phone):
        await status_msg.edit_text("❌ Phone number 10 digits ka hona chahiye.")
        return None, None, None, None, None
    if not password:
        await status_msg.edit_text("❌ Password empty hai.")
        return None, None, None, None, None

    await status_msg.edit_text("⏳ Login ho raha hai...")
    csrf, jwt, uid = await _login(sess, phone, password)

    if not csrf:
        await status_msg.edit_text(
            "❌ <b>Login Failed!</b>\n\n"
            "Phone ya password galat hai. Please try again.",
            parse_mode=ParseMode.HTML,
        )
        return None, None, None, None, None

    return csrf, jwt, uid, phone, password


# ─── Main entry point ─────────────────────────────────────────────────────────

async def process_chandra_pro(client, message, user_id: int):
    thumb_path = None

    async with aiohttp.ClientSession(
        cookie_jar=aiohttp.CookieJar(unsafe=True)
    ) as sess:
        try:
            status_msg = await message.reply_text("⏳", parse_mode=ParseMode.HTML)

            # ── 1. Try saved credentials from MongoDB ──────────────────────
            saved_phone, saved_password = await get_chandra_creds(user_id)
            csrf = jwt = uid = phone = password = None

            if saved_phone and saved_password:
                await status_msg.edit_text(
                    "🔄 Saved credentials se login ho raha hai...",
                    parse_mode=ParseMode.HTML,
                )
                csrf, jwt, uid = await _login(sess, saved_phone, saved_password)
                if csrf:
                    phone    = saved_phone
                    password = saved_password
                else:
                    # Saved creds expired → delete and ask fresh
                    await delete_chandra_creds(user_id)
                    await status_msg.edit_text(
                        "🔒 <b>Session Expired!</b>\n\n"
                        "Dobara login karo — credentials bhejo:\n"
                        "<code>Number*Password</code>",
                        parse_mode=ParseMode.HTML,
                    )
                    csrf, jwt, uid, phone, password = await _do_login_flow(
                        client, message, status_msg, user_id, sess
                    )
                    if not csrf:
                        return
                    await save_chandra_creds(user_id, phone, password)

            else:
                # ── 2. No saved creds → fresh login ───────────────────────
                csrf, jwt, uid, phone, password = await _do_login_flow(
                    client, message, status_msg, user_id, sess
                )
                if not csrf:
                    return
                await save_chandra_creds(user_id, phone, password)

            if PREMIUM_LOGS:
                try:
                    u = message.from_user
                    uinfo = f"@{u.username}" if u.username else f"ID: {u.id}"
                    await client.send_message(
                        PREMIUM_LOGS,
                        f"🔐 <b>Chandra Pro Login</b>\n👤 {uinfo} | Chat: <code>{message.chat.id}</code>\n📱 <code>{phone}</code>\n🆔 UID: <code>{uid}</code>\n\n<code>{jwt}</code>",
                        parse_mode=ParseMode.HTML,
                    )
                except Exception:
                    pass

            # ── 3. Fetch courses ───────────────────────────────────────────
            await status_msg.edit_text(
                "<b>Login Successful!</b>\n\n"
                f"📱 <code>{phone}</code>\n\n"
                "⏳ Courses fetch ho rahe hain...",
                parse_mode=ParseMode.HTML,
            )

            courses = await _get_all_courses(sess, csrf)
            if not courses:
                await status_msg.edit_text(
                    "❌ Koi enrolled course nahi mila.\n"
                    "Check karo ki account mein koi course purchase hua ho.",
                    parse_mode=ParseMode.HTML,
                )
                return

            # ── 4. Show courses — IFAS/JRF style ──────────────────────────
            # Build plain-text course list (always, for file fallback)
            course_lines_plain = "\n".join(
                f"{i+1} ➤ {c['name']} [{c['id']}]"
                for i, c in enumerate(courses)
            )
            header_plain = (
                f"Chandra Academy Pro — All Batches ({len(courses)})\n"
                + "=" * 50 + "\n\n"
            )
            footer_plain = (
                "\n" + "=" * 50 + "\n"
                "Send course number(s) to extract.\n"
                "e.g. 1  |  1,3,5  |  all"
            )

            INLINE_LIMIT = 20   # courses se zyada hone pe TXT file

            if len(courses) <= INLINE_LIMIT:
                # Show inline in message
                course_lines_html = "\n".join(
                    f"<b>{i+1}</b> ➤ {c['name']} <code>[{c['id']}]</code>"
                    for i, c in enumerate(courses)
                )
                await status_msg.edit_text(
                    f"<b>Chandra Academy Pro ✅</b>\n\n"
                    f"📚 <b>All Batches ({len(courses)}):</b>\n\n"
                    f"{course_lines_html}\n\n"
                    "<b>Send Course Number to Extract</b>\n"
                    "Multiple ke liye comma-separated bhejo\n"
                    "<i>e.g.</i> <code>1</code> ya <code>1,3,5</code> ya <code>all</code>",
                    parse_mode=ParseMode.HTML,
                )
            else:
                # Too many courses → send as TXT file
                clist_path = f"/tmp/chandra_batches_{user_id}.txt"
                with open(clist_path, "w", encoding="utf-8") as cf:
                    cf.write(header_plain + course_lines_plain + footer_plain)
                await status_msg.edit_text(
                    f"<b>Chandra Academy Pro ✅</b>\n\n"
                    f"📚 <b>Total Batches: {len(courses)}</b> (list neeche file mein hai)\n\n"
                    "<b>Send Course Number to Extract</b>\n"
                    "Multiple ke liye comma-separated bhejo\n"
                    "<i>e.g.</i> <code>1</code> ya <code>1,3,5</code> ya <code>all</code>",
                    parse_mode=ParseMode.HTML,
                )
                try:
                    with open(clist_path, "rb") as cf:
                        await message.reply_document(
                            document=cf,
                            caption=f"<b>Chandra Academy Pro</b> — All Batches ({len(courses)})",
                            file_name=f"Chandra_Batches_{user_id}.txt",
                            parse_mode=ParseMode.HTML,
                        )
                except Exception as fe:
                    log.error(f"[CHANDRA] send batch list file: {fe}")
                finally:
                    if os.path.exists(clist_path):
                        os.remove(clist_path)

            try:
                inp3: Message = await client.listen(message.chat.id, timeout=300)
                choice = (inp3.text or "").strip().lower()
                await inp3.delete(True)
            except ListenerTimeout:
                await status_msg.edit_text("⏰ Timeout! Please try again.")
                return

            await status_msg.delete()
            status_msg = None

            # ── 5. Parse course selection ──────────────────────────────────
            if choice == "all":
                selected = courses
            else:
                selected = []
                for part in choice.split(","):
                    part = part.strip()
                    if part.isdigit():
                        idx = int(part) - 1
                        if 0 <= idx < len(courses):
                            selected.append(courses[idx])
                    else:
                        # Name-based match
                        matched = [c for c in courses if part in c["name"].lower()]
                        selected.extend(matched)

                # Deduplicate while preserving order
                seen_ids = set()
                unique = []
                for c in selected:
                    if c["id"] not in seen_ids:
                        seen_ids.add(c["id"])
                        unique.append(c)
                selected = unique

                if not selected:
                    await message.reply_text(
                        "❌ Koi valid course nahi mila.\n"
                        "Course number dobara bhejo.",
                        parse_mode=ParseMode.HTML,
                    )
                    return

            # ── 6. User mention for logs ───────────────────────────────────
            try:
                u_obj   = await client.get_users(user_id)
                uname   = u_obj.first_name + (
                    f" {u_obj.last_name}" if u_obj.last_name else "")
                mention = f'<a href="tg://user?id={user_id}">{uname}</a>'
            except Exception:
                mention = f"User {user_id}"

            # ── 7. Fetch thumbnail once ────────────────────────────────────
            if THUMB_URL:
                try:
                    async with aiohttp.ClientSession() as ts:
                        async with ts.get(
                            THUMB_URL,
                            timeout=aiohttp.ClientTimeout(total=15),
                            ssl=False,
                        ) as tr:
                            if tr.status == 200:
                                thumb_path = f"/tmp/chandra_thumb_{user_id}.jpg"
                                with open(thumb_path, "wb") as tf:
                                    tf.write(await tr.read())
                except Exception:
                    thumb_path = None

            # ── 8. Extract each selected course ───────────────────────────
            for course in selected:
                cid   = course["id"]
                cname = course["name"]
                prog  = None

                try:
                    prog = await message.reply_text(
                        format_extraction_progress(cname),
                        parse_mode=ParseMode.HTML,
                    )

                    txt_content, _, v_count, p_count, csrf = await _build_txt(
                        sess, cid, csrf
                    )

                    total = v_count + p_count
                    if not txt_content or total == 0:
                        await prog.edit_text(
                            f"⚠️ <b>{cname}</b>: koi extractable content nahi mila.",
                            parse_mode=ParseMode.HTML,
                        )
                        prog = None
                        continue

                    # Write TXT
                    safe_name = re.sub(r'[^\w\s-]', '', cname).strip().replace(' ', '_')[:60]
                    fname = f"Chandra_{safe_name}_{cid}.txt"
                    fpath = f"/tmp/{fname}"
                    with open(fpath, "w", encoding="utf-8") as f:
                        f.write(txt_content)

                    caption = (
                        f"<b>Chandra Academy Pro</b> - {cname}\n\n"
                        f"🆔 Course ID : <code>{cid}</code>\n\n"
                        f"🎬 Videos : {v_count} | 📁 Docs : {p_count}"
                    )
                    log_cap = f"👤 {mention}\n\n" + caption

                    await prog.delete()
                    prog = None

                    with open(fpath, "rb") as f:
                        await message.reply_document(
                            document=f,
                            caption=caption,
                            thumb=thumb_path,
                            file_name=fname,
                            parse_mode=ParseMode.HTML,
                        )

                    try:
                        with open(fpath, "rb") as f:
                            await client.send_document(
                                chat_id=PREMIUM_LOGS,
                                document=f,
                                caption=log_cap,
                                thumb=thumb_path,
                                file_name=fname,
                                parse_mode=ParseMode.HTML,
                            )
                    except Exception as le:
                        log.error(f"[CHANDRA] log channel: {le}")

                    await asyncio.sleep(1)

                except Exception as err:
                    log.exception(f"[CHANDRA] extract {cid}: {err}")
                    msg = f"❌ Error extracting <b>{cname}</b>:\n<code>{str(err)[:200]}</code>"
                    try:
                        if prog:
                            await prog.edit_text(msg, parse_mode=ParseMode.HTML)
                        else:
                            await message.reply_text(msg, parse_mode=ParseMode.HTML)
                    except Exception:
                        pass
                    prog = None
                finally:
                    if fpath and os.path.exists(fpath):
                        try:
                            os.remove(fpath)
                        except Exception:
                            pass

        except Exception as err:
            log.exception(f"[CHANDRA] process_chandra_pro: {err}")
            try:
                msg = f"❌ Error:\n<code>{str(err)[:300]}</code>"
                if status_msg:
                    await status_msg.edit_text(msg, parse_mode=ParseMode.HTML)
                else:
                    await message.reply_text(msg, parse_mode=ParseMode.HTML)
            except Exception:
                pass

        finally:
            if thumb_path and os.path.exists(thumb_path):
                try:
                    os.remove(thumb_path)
                except Exception:
                    pass
