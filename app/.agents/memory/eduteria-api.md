---
name: Eduteria Videocrypt API
description: Complete API flow for eduteria.live — Videocrypt-based platform, appId=166, AES-128-CBC encryption with shuffle.
---

## Key Facts

- **Base URL**: `https://appapi.videocrypt.in/data_model/`
- **Auth header**: `Authorization: Bearer 01*#NerglnwwebOI)30@I*Dm'@@`
- **AppId**: `166` (hardcoded for eduteria.live, from JS bundle switch case)
- **Encryption**: AES-128-CBC with shuffle function; `_l = "%!F*&^$)_*%3f&B+"`, `_ys = "#*$DJvyw2w%!_-$@"`
- **p3 key**: `(str(user_id) + "0161086410274515")[:16]` — used for all authenticated calls

## API Endpoints

| Endpoint | Params | Notes |
|---|---|---|
| `course/get_courses` | `{course_type:0, page, sub_cat:1, main_cat:0}` | All courses, paginated |
| `course/get_my_courses` | `{page:1}` | Enrolled only |
| `course_deprecated/get_course_detail` | `{course_id}` | Returns full `tiles` array |
| `content/get_folder_list` | `{course_id, tile_id, folder_id:0, type:2/3, page, revert_api:0}` | Content in a tile |

## Critical Discovery: Tiles Structure

`course_deprecated/get_course_detail` response contains `data.tiles` array.
Each tile has: `{id, tile_name, type, revert_api: "0#2#0#0", meta:{list:[subjects]}}`

- `type="video"` tile → `content_type=2` in get_folder_list
- `type="pdf"/"subjective"` tile → `content_type=3`

### Content Fetch Pattern
```
content/get_folder_list({course_id, tile_id: <tile.id>, folder_id: 0, type: 2/3, revert_api: 0})
→ returns file_result[] (videos/PDFs) + folder_result[] (sub-folders)
```

**CRITICAL**: `folder_id=0` returns ALL content in the tile. Subject IDs (18107, 1929 etc.) as folder_id return EMPTY — they are metadata only, not real folder IDs.

## Subject Grouping

`tiles[].meta.list` has subject info:
```json
{"id": "18107", "title": "Demo Videos", "topic_id": "439070", "list": [{"id": "469680", "title": "Virad Sir"}]}
```

Each video in `file_result` has `payload.topic_id` which maps to topic/subject via the tile meta.
Build: `topic_id → subject_name` map from tiles, then group videos by `payload.topic_id`.

## HLS m3u8 URL Priority (Android App Order)

Android app uses these fields in priority order — `_video_url()` must follow same order:
1. `incorrupt_video_url` — direct m3u8 URL (APK DEX field); contains `vod_non_drm_ios` style URL on `d1i3vm6evcjhiu`
2. `video_url1` — alternate m3u8 field (found in APK DEX)
3. `file_url` — direct HLS/video link (if starts with http)
4. `bitrate_urls` → construct `channel_vod_non_drm_hls` m3u8 (see below)
5. `vdc_id` → MPD (last resort DRM fallback only)

## HLS from bitrate_urls Construction

Two domains are used — both are CORRECT for different URL types:
- `d25bmsb5akhb4m.cloudfront.net` → `channel_vod_non_drm_hls` (from bitrate_urls construction)
- `d1i3vm6evcjhiu.cloudfront.net` → `vod_non_drm_ios` (from incorrupt_video_url field directly)

Download URL: `https://d1i3vm6evcjhiu.cloudfront.net/file_library/videos/download/{vid_id}/{ts_key}/{ts_hash}_{quality}`
→ HLS: `https://d25bmsb5akhb4m.cloudfront.net/file_library/videos/channel_vod_non_drm_hls/{vid_id}/{ts_hash}/{ts_hash}_{ts_hash[-7:]}.m3u8`

YouTube videos: `file_url` = YouTube ID (no `vdc_id`). Locked videos have `vdc_id` but empty `bitrate_urls`.

## Access Model

- `is_locked: "0"` → has bitrate_urls/incorrupt_video_url → m3u8 accessible
- `is_locked: "1"` → has vdc_id but empty bitrate_urls → needs purchase
- Demo/free content is `is_locked:0` even for unpurchased courses

## HTTP Note

Server returns PLAIN ENCRYPTED TEXT (not JSON wrapper). Call `vc_decrypt(raw_text, pk)` directly — do NOT do `json.loads(raw).get("data")`.

**Why:** Videocrypt API v2 changed response format from `{data: encrypted}` JSON to plain encrypted text. Multiple wasted attempts on this before discovering.
