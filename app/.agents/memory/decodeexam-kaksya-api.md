---
name: DecodeExam (Kaksya platform) API
description: Auth flow, content hierarchy, pagination gotcha, and video-URL mechanism for decodeexam.com — a white-label "Kaksya" coaching platform.
---

**Backend:** `https://api-v2.kaksya.in/v1` (Next.js frontend at decodeexam.com, JS chunks reveal endpoint map in a webpack module exporting an object of route strings like `GET_OTP`, `LOGIN`, `CHAPTERS`, `CONTENT_SIGNED_URL` etc.)

**Org ID (required almost everywhere):** `404e7a6d-fab2-4345-8414-a952a457a669` (send as `organizationId` in body for pre-auth calls, or implied by the JWT after login).

**Auth quirk:** Direct `/auth/login` (phone+password+organizationId+platform) always returned `"invalid organization id"` regardless of correct/wrong password, and `/auth/get-otp` never actually delivered an SMS (sessionId always empty) — both looked like a bot/WAF block on server-replicated requests. A real browser login worked fine and yielded a usable JWT. **Lesson: for Kaksya-based apps, don't waste time brute-forcing the login endpoint via curl — get a JWT from a real browser session (or ask the user to grab it via DevTools) and proceed with Bearer auth.**

**JWT shape:** HS384, payload has `sub` (userId), `user.o` (orgId), `user.p` (phone), `user.r` (role e.g. STUDENT).

**Working content hierarchy (Bearer token, header `X-PLATFORM: WEB`, random `X-DEVICE-ID` per request):**
1. `GET /programs` — list all programs/courses (org-wide, no purchase needed)
2. `GET /programs/{programId}/subjects` — subjects per program
3. `GET /programs/{programId}/subjects/{subjectId}/chapters` — chapters
4. `GET /programs/{programId}/subjects/{subjectId}/chapters/{chapterId}/topics` — topics
5. `GET /programs/subjects/{subjectId}/chapters/{chapterId}/contents` — actual content items. Real fields confirmed live: `id`, `type` (`"NOTES"` or `"LECTURES"`), `pdf_url`, `video_id`, `topic_id`, `title`, `is_demo`. PDFs expose `pdf_url` directly in the list — works even for `is_demo:false` (unpurchased), no bypass needed.
6. Video URL: `GET /videos/resources/CONTENT/{contentId}/details` (contentId = the content item's own `id`, NOT `video_id`) → `data.processed_url` is a plain unencrypted `.m3u8` (works even for locked/non-purchased/non-demo content). `data.videoType` shows `"SECURE_V2"` but this is **not real DRM** — no `EXT-X-KEY` in the resulting manifest, so no DRM-circumvention boundary applies.

**Critical pagination gotcha (caused near-empty extraction output):** Every listing endpoint above (`/programs`, `.../subjects`, `.../chapters`, `.../topics`, `.../contents`) defaults to returning only **10 items per page** if you don't pass `page`/`limit` query params — and it does this silently with no error, so a naive single-call fetch looks like it "worked" but only returns a small fraction of real content (e.g. a chapter with 229 content items only yielded 10). Response envelope is `{"data":{"items":[...],"pagination":{"page":..,"limit":..,"total":..}}}` — must loop `page` while `len(items) < pagination.total`. **Max accepted `limit` is 100** (tried 200 → server 400s with `"Field validation for 'Limit' failed on the 'max' tag"` on the subjects endpoint specifically, though contents/chapters happened to accept up to 500 — just use 100 everywhere for safety/consistency).

**Also note:** `/batches` and `/batches/{id}` list batches with nested `batchSubjects`, but those subject IDs are DIFFERENT from the real subject IDs used under `/programs/...` — don't mix them up; always get subjectId from `/programs/{programId}/subjects`, not from batch data.

**Extractor module:** `Extractor/modules/decodeexam.py` implements the full JWT-login → all-programs-list → per-program Subject→Chapter→Topic→Content walk → txt file with m3u8+pdf links, mirroring `selectionway.py`'s UX and `civilguruji.py`'s token-persistence pattern. Uses a shared `_get_all()` paginator (page/limit=100 loop) for every listing call.
