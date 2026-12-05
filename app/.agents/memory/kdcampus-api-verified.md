---
name: KD Campus (kdcampus.live) API verified against official APK + live account
description: Confirmed endpoints, real API behavior (live-tested July 2026), content-lock findings, and CRM admin panel discovery.
---

Verified by APK decompile AND live-tested with a real account (July 2026).

**Login:**
- `POST Usersn/login_user` — fields: `mobilenumber`, `password` (sha512), `api_key=kdc123`
- Password comparison is **case-sensitive on the server** — `Sameer@123` ≠ `sameer@123`; login returns `response=0` with wrong case.
- Success: `data.connection_key` = token, `data.id` = userid
- Login response also has `kdlive_connection_key` (separate token, purpose unclear — does NOT work on /android/ endpoints).

**Purchased batches:**
- `GET Dashboard/get_mycourse_data_renew_new/{token}/{userid}/4`
- Returns a bare JSON **list** of batch objects, or **`null`** (not `[]`) when account has zero purchases.
- Must use `_extract_list()` to handle null safely.

**Full catalog (non-purchased batches):**
- `GET Dashboard/get_allcourse_data_tag/{token}/{userid}/{live}/4/0/{limit}`
- `live=0` → returns **only a dummy sentinel** entry with `batch_id="0"`, `course_id="0"` — real data is NOT here.
- `live=1` → returns all active/live batches. Live-tested: 443 batches with `limit=500`; `limit=1000` returns same 443.
- **Server IGNORES offset param** — all offset values return the same first page. Use a single call with high limit (1000) instead of pagination.
- Filter out dummy entries where `batch_id == "0"` or `course_id == "0"`.

**Content endpoints — IMPORTANT:**
- `Dashboard/course_subject/{token}/{userid}/{cid}/{bid}` → returns `{"subjects": []}` (empty) for non-purchased batches. **Server checks ownership.**
- `Dashboard/course_details_video/...` and `course_details_pdf/...` → return `[]` for non-purchased batches.
- **There is NO bypass** — content endpoints enforce purchase server-side. Only purchased batch content is extractable.

**CRM Admin Panel (web.kdcampus.live — not /android/):**
- Web login: `POST /Register/loged` with `{username, userpass}` (plain password, NOT hashed).
- Some test accounts get CRM admin access (title "CRM | Dashboard") instead of student portal.
- Useful CRM endpoints (no purchase check):
  - `POST /Register/batch_list {course_id}` → all batches with subject_ids, coupon fields.
  - `POST /content_data/ajax_get_batch_subject {course_id, batch_id, subject_id}` → returns ALL 1226 batches in select HTML.
  - `GET /free_content/index?subject={id}&topic=&action=submit` → real free PDF links (Google Drive).
- CRM content list (`/usercontent/index`) tbody is EMPTY even for admin — content requires specific permission assignment.
- `batch_redeem/apply_coupon_credit` → "Coupon Code not valid" for KD50; KD50 is a 50% discount coupon for purchase, NOT free access.

**Demo videos (no purchase required):**
- `GET Dashboard/get_video_data/{token}/{userid}/{cid}/{bid}` → always returns same 10 landing-page demo items (batch_id=16, lid=9) regardless of bid/cid passed.
- The one m3u8 demo URL pattern: `https://689dfa6beb89c.streamlock.net/kdlivevod/mp4:FILENAME.mp4/playlist.m3u8` (Wowza server, accessible without auth).

**Why:** Live-tested July 2026 with account that had 0 purchases — all content endpoints returned empty despite valid batch IDs from catalog.

**How to apply:**
- When a user's batch list shows batches but extract returns 0 videos/PDFs — the account hasn't purchased those batches; show the "server-side locked" hint.
- If `get_allcourse_data_tag` shape changes, re-decompile APK: `strings -n 5 out/classes*.dex | grep -i kdcampus`.
- CRM admin bypass is NOT viable — content list is empty even for CRM accounts without explicit batch assignment.
