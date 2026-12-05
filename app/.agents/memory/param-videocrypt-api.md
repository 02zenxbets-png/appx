---
name: Param Classes Videocrypt Data Model API
description: Full reverse-engineering of paramsirclasses.com Videocrypt API encryption, content bypass, section naming, and PDF handling
---

## API Base
- `https://appapi.videocrypt.in/data_model`
- Static Auth: `Bearer 01*#NerglnwwebOI)30@I*Dm'@@`
- Appid: `626`, org_id: `10003125`

## Encryption (AES-128-CBC, JS-compatible)
- KEY_BASE = `%!F*&^$)_*%3f&B+`
- IV_BASE  = `#*$DJvyw2w%!_-$@`
- `g(uid)` = `(str(uid) + "0161086410274515")[:16]`
- Key = h(KEY_BASE, g), IV = h(IV_BASE, g)
- `h(base, g)`: use each digit char of g as numeric index into base chars
- Result padded/trimmed to 16 chars

## g() Values
- **Pre-login**: uid = `"0"` (string zero, NOT empty string!) → g = `"0016108641027451"`
- **Post-login** (uid=53491764): g = `"5349176401610864"`

**Why:** JS localStorage.getItem("user_id") returns `"0"` (not null/empty) before login. Using `""` gives wrong key `"0161086410274515"` → decrypt fails.

## Auth Flow
1. POST `users/login_auth` with `{mobile, password, is_social:0, device_id}`, encrypted with g_pre
2. Response decrypts with g_pre → get JWT
3. Decode uid from JWT payload (field `id`)
4. All subsequent calls use g_post = g(uid)

## Content Bypass
- `content/get_folder_list` with `{course_id, tile_id, folder_id:"0", type:"0", revert_api}`
- `folder_id=0` returns ALL content regardless of purchase status (is_purchased=0 but works)
- **revert_api="1#0#0#1"** (from "content" tile) paired with the video tile_id gives full unfiltered content (all 94 items including locked ones)
- `revert_api="0#0#0#1"` returns ONLY unlocked items (limited access test account → 2 items)
- All 16 revert_api combos tested — none return PDFs via this endpoint

## Tile Structure (course 19374)
- overview tile: id=41497, revert_api=0#0#0#1
- content tile: id=0 (INVALID for API — skip, but collect its revert_api=1#0#0#1)
- video tile: id=41043, revert_api=0#0#0#1

## Section Names (meta.list)
- Section names come from `tile.meta.list` nested structure (NOT folder structure — items are flat at root)
- Structure: `meta.list[i]` = subject → `subject.list[j]` = topic → topic.title = section name
- Each item's `payload.topic_id` maps to a topic ID for section lookup
- Items with topic_ids NOT in meta.list (sub-topics like 60140, 179814) fall back to first topic title
- For course 19374: all items → "Fundamentals Of Computer" (single topic 60144 in meta.list)
- **Why:** Items have payload.topic_id pointing to sub-topics that aren't in meta.list top level; using default_section (first topic in meta.list) is correct

## Thumbnail
- Use `desc_header_image` field from `course_detail` (NOT `cover_image`)
- Appended as last line: `batch thumbnail:{url}`
- `cover_image` has different path without course ID prefix; `desc_header_image` matches sample

## Video URLs
- DRM (is_drm=1): `https://appapi.videocrypt.in/10003125/{vdc_id}.mpd`
- Non-DRM (is_drm=0): check `file_url` for .m3u8, then `bitrate_urls` for m3u8; fallback to vdc_id .mpd
- Non-DRM items with limited access → empty bitrate_urls/file_url → .mpd fallback
- Non-DRM items with full access → m3u8 appears in file_url or bitrate_urls
- YouTube: video_type=1 with ytimg.com thumbnail → extract video ID

## PDF Handling
- PDFs are NOT returned by `content/get_folder_list` for limited-access accounts (92/94 items locked in test)
- `poll/get_content_meta` returns `pdf: []` even for items with `had_pdf: "1"` when account is limited
- PDFs appear in `file_result` alongside videos for full-access enrolled users (separate items with file_url or pdf_url)
- PDF URL format: `https://d3hjngrim1trqy.cloudfront.net/{appid}/admin_v1/file_manager/pdf/{file_id}{filename}.pdf`
  or: `https://d3hjngrim1trqy.cloudfront.net/{appid}admin_v1/file_manager/pdf/{file_id}.pdf` (no slash)
- Detect PDF via: url.endswith(".pdf") OR "file_manager/pdf" in url

## File Structure
- `Extractor/modules/param.py` — full bot module (section names, thumbnail, PDF handling all fixed)
- `Extractor/core/mongo/param_db.py` — credential storage
- Command: `/param`
