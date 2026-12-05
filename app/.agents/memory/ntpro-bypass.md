---
name: NT Pro (NextToppers) Bypass
description: Complete bypass flow for NT Pro — unenrolled content access, AES decryption, course enumeration
---

## Key Findings (verified via live API + JS bundle)

**AES-128-CBC encryption:**
- Key and IV are static strings extracted from the NT Pro web JS bundle (`561-afa0db45d6fbbe6c.js`).
- Applied to: `content-details` response `data` field (base64-encoded CBC blob).
- The actual key/IV constants live in `Extractor/modules/NTpro.py` as `_AES_KEY` / `_AES_IV` — do not duplicate here.

**Enrollment bypass:**
- `POST /course/all-content` — no purchase/enrollment check. Returns full folder/file tree for any course_id.
- `GET /course/content-details?content_id=X&course_id=Y&format=m3u8-aapl` — returns AES-encrypted `data` field (no enrollment check). Decrypt → direct `file_url` (m3u8 HLS, non-DRM confirmed).

**Course listing:**
- `/course/all-course` → 404 (dead endpoint)
- `/course/allCourse` / `/course/allFreeCourse` → 404 (exist only as Redux thunks in Next.js frontend, not on backend)
- Solution: enumerate course IDs via `all-content` probe OR manual user input

**API bases:**
- `https://auth.nexttoppers.com` — auth endpoints
- `https://course.nexttoppers.com` — course/content endpoints

**Why:** The content-details endpoint returns encrypted data regardless of enrollment status — the server doesn't validate purchase before returning. Decryption requires the static key/IV baked into the Android/web client JS.

**How to apply:** See `_nt_decrypt()`, `_nt_data()`, `_probe_course_id()`, `_scan_course_ids()` in `Extractor/modules/NTpro.py`.
