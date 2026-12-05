---
name: DAMS Delhi Pro Bypass
description: Complete enrollment bypass for dams.damsdelhi.com — AES key, API flow, and endpoint behavior.
---

## AES Decryption (found in `decryptUrl-BPfgvWP_.js`)
- Algorithm: AES-256-CBC
- Key: `fqJfdzGDvfwbedsKSUGty3VZ9taXxMVw` (32 bytes, UTF-8)
- IV:  `asdfkjiouerojldk` (16 bytes, UTF-8)
- Input: Base64-encoded ciphertext from `live_url` / `notes_url` fields
- Output: Direct CDN URLs (`https://cdn.damsdelhi.com/vod/...m3u8` or `.pdf`)

## Bypass Endpoints (no enrollment check)
- `get_homescreen_categorydata` → 28 categories (NEETPG, FMGE, Nursing, etc.)
- `get_all_live_courses_by_cat` with homescreen `cat_id` → ALL courses, no enrollment needed
- `get_course_notes_and_test_data` with `id=course_id` → subjects with IDs (Anatomy=64, Biochem=77, etc.)
- `get_video_topic_wise_list` with `topic_id=subject_id, course_id` → encrypted video list; `is_purchase=0` but still returns videos!

## Response Structure
- Videos at: `data.vedio_list` (typo: "vedio" not "video")
- Each item: `live_url` (encrypted HLS), `notes_url` (encrypted PDF), `video_title`, `duration`
- After decrypt: `https://cdn.damsdelhi.com/vod/...m3u8` and `https://cdn.damsdelhi.com/pdf_file_meta/...pdf`

## Why JWT is Still Needed
- OTP login (`login_authentication_v6`) required for JWT
- JWT needed in headers for ALL API calls (even bypass endpoints)
- But JWT doesn't need to be from an enrolled account — any valid DAMS account works

## Flow in dams.py
1. OTP login → save JWT to MongoDB
2. `get_homescreen_categorydata` → show 28 categories
3. `get_all_live_courses_by_cat` → show ALL courses per category
4. `get_course_notes_and_test_data` → get subject IDs
5. `get_video_topic_wise_list` per subject → encrypted URLs
6. AES decrypt → real CDN URLs
7. Build TXT and send
