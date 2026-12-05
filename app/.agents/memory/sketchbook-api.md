---
name: Sketchbook by Abhishek Videocrypt API
description: Complete API flow for sketchbookbyabhishek.in — appId discovery, auth, content hierarchy, URL extraction.
---

## AppId Discovery
- appId = **876** (NOT in the hardcoded switch cases 540/128/655/724/918)
- Found via Next.js SSR endpoint: `https://sketchbookbyabhishek.in/_next/data/{buildId}/index.json`
  - Returns `pageProps.appDetail.data.id = "876"`
- buildId = `bbxoTcgBj_lkTwgjbwx8H` (may change on redeploy)
- CloudFront for appId 876 falls into "else" case → `d2qxo9rqhf0w5j.cloudfront.net`

## Encryption
- Same as param.py / eduteria.py: AES-128-CBC
- `_g_key(uid)` = `(uid + "0161086410274515")[:16]`
- `_h_derive(KEY_BASE, g)` = shuffle-pick chars from KEY_BASE using digits of g
- KEY_BASE = `"%!F*&^$)_*%3f&B+"`, IV_BASE = `"#*$DJvyw2w%!_-$@"`

## API Endpoints
- Base: `https://appapi.videocrypt.in/data_model`
- Auth header: `Authorization: Bearer 01*#NerglnwwebOI)30@I*Dm'@@`
- Login: `users/login_auth` (mobile + password, uid="0" for pre-auth)
- Courses: `course/get_courses` (course_type=0, sub_cat=1, main_cat=0)
- Course detail: **`course/get_course_detail`** ← NOT `course_deprecated/get_course_detail`
- Content: `content/get_folder_list` ← needs `type` + `revert_api` fields

## Content Hierarchy
`course/get_course_detail` → `data.tiles[]`:
```
tile: {id, type, tile_name, revert_api}
  type examples: "folder", "overview", "course_combo"
  revert_api examples: "0#0#0#0", "1#0#0#0"
  tile_id=0 → invalid for API calls (course_combo placeholder)
```

`content/get_folder_list` payload:
```json
{course_id, tile_id, folder_id, type: tile.type, revert_api: tile.revert_api, page: 1}
```

Response: `data.file_result[]` + `data.folder_result[]` (recursive tree, depth ~3-5)

## File URL Priority
1. `file_url` if `.m3u8` in it → HLS stream
2. `join_url` → direct S3 mp4 (e.g., `https://sketchbook-by-abhishek.s3.ap-south-1.amazonaws.com/...`)
3. `vdc_id` → `https://appapi.videocrypt.in/876/{vdc_id}.mpd`

## Key Gotchas
- `type` field (tile.type string, e.g., "folder") is REQUIRED for get_folder_list
- `revert_api` field is REQUIRED; try ALL collected revert_apis per tile (combo tiles)
- Try all revert_apis from all tiles on each valid tile_id (same pattern as param.py)
- Firebase project: `sketchbook-by-abhishek` (for context only)

**Why:** `content/get_folder_list` validates both `type` and `revert_api` server-side;
missing either returns status:false with "The X field is required."
