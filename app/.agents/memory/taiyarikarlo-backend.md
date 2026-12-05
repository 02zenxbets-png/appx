---
name: Taiyari Karlo Pro Backend
description: Firebase backend details for Taiyari Karlo extractor — auth, Firestore structure, content URLs.
---

## Firebase Project
- Project ID: `taiyari-karlo`
- API key: stored in extractor (from CBT web app JS bundle)
- Auth domain: `taiyari-karlo.firebaseapp.com`
- RTDB: `taiyari-karlo-default-rtdb.asia-southeast1.firebasedatabase.app`

## Auth
- Email format: `{phone}@taiyarikarlo.com` + password
- REST: `identitytoolkit.googleapis.com/v1/accounts:signInWithPassword` (login) or `accounts:signUp` (new)
- Token refresh: `securetoken.googleapis.com/v1/token` with refresh_token
- **Why:** parikshanai.com Supabase API key is server-side only (Next.js SSR); Firebase is the OLD content backend and is accessible

## Firestore Structure (publicly readable without auth)
- `courses/{courseId}` — course metadata (title, type, thumbnail, active, new_price)
- `courses/{courseId}/lessons/{lessonId}` — lesson metadata (subject, title, teacher, index)
- `courses/{courseId}/lessons/{lessonId}/content/{contentId}` — actual content
  - type: "video" → `hlsUrl` (livelearn.in HLS URL) + `zw_media_url` (backup)
  - type: "pdf" → `ref` (Firebase Storage URL)
  - type: "dpp" → `ref`
- ~549 total courses (534 Course, 9 Test Series, 6 EBook)

## What did NOT work
- parikshanai.com Supabase API (`api.parikshanai.com`) — anon key is server-side only in Next.js SSR
- Firebase CBT Cloud Functions (`sendAuthenticationMessageIndia-Web`) — returned 500/empty without proper mobile app context
- RTDB direct access — permission denied without auth

## How to apply
- New content (parikshanai videos at parikshanvideos.com) requires Supabase anon key — not accessible
- Old content (livelearn.in HLS URLs) fully accessible via Firestore public read
- Bot uses keyword search on all 549 courses since enrolled-courses list requires auth on protected collections
