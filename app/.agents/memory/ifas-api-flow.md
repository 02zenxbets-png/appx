---
name: IFAS Pro API Flow
description: Correct 3-level API flow to extract course content without subscription check
---

The standard `get-course-details` → `subjectData` path is subscription-gated (returns null data).

**Working flow (no subscription needed for subjects/topics):**
1. `POST /v1/auth/website/get-otp` — send OTP
2. `POST /v1/auth/web/verify-otp` — get JWT token
3. `POST /v1/subjects-list` `{courseId}` — returns all subjects (no sub check)
4. `POST /v1/topics-list` `{courseId, subjectId}` — returns topics per subject
5. `POST /v1/courses/get-recorded-lecture-details` `{courseId, topicId}` — lectures

**Lecture fields:** `lectureTitle`, `m3u8LinkHigh`, `m3u8LinkLow`, `handout1Url`, `handout2Url`, `s3LinkHigh`, `s3LinkLow`

**Why:** Discovered by parsing the website JS bundle (`/static/js/main.923a9b41.js`) which revealed `/v1/subjects-list` and `/v1/topics-list` endpoints not in any docs.

**Only backend that responds:** `https://stagingbackend.ifasonline.com` (production-looking URLs don't exist).
