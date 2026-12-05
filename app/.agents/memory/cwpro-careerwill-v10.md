---
name: CareerWill v10 (CW Pro) API
description: Auth/content flow for elearn.crwilladmin.com/api/v10 used by the CW Pro extractor module; cwkey timezone quirk, endpoint chain, DRM boundary decision.
---

## cwkey header (dynamic, must be IST)
`cwkey` is AES-128-CBC(key=`E12K7l97Z7wCo3Gu`, iv=`mOk15J2m12qZ2tKI`) of
`"<yyyy-MM-dd HH:mm:ss>||careerwillapp||<same timestamp>"`, PKCS7-padded, base64.
**Why:** the timestamp must be current **Asia/Kolkata** time, not container/server local time — using UTC (or any other tz) makes login fail with "Correct your phone time settings". Compute with `zoneinfo.ZoneInfo("Asia/Kolkata")` explicitly, never `datetime.now()` bare.

## Endpoint chain (login-other → my-batch → batch-subject → batch-chapter → class-list → class-detail → batch-notes)
- `login-other`: phone+password, no OTP → `data.token` (JWT).
- `my-batch` → `data.batchList[]` (id, batchName, imageUrl, batchTag Paid/Free).
- `batch-subject/{batchId}` → `data.subjectList[]` (id, name, chapter_count, cls_count, notes_count). A subject can have `chapter_count==0` but `cls_count>0` (e.g. "Intro") — those need `class-list`/`batch-notes` called with `chapterId=""` directly, no chapter loop.
- `batch-chapter/{batchId}?subjectId=` always includes a synthetic `{id:0, name:"All Class"}` aggregate whose `cls_count` matches the subject total — useful only for totals, NOT for building output, because per-class items from `class-list` carry no chapter name of their own. To group output by real chapter name, you must iterate each real chapter id and call `class-list`/`batch-notes` per chapter, not use the `chapterId=0` shortcut.
- `class-list` items do NOT contain the real video URL (`lessonUrl` is empty for `vdocrypt`). Must call `class-detail/{classId}?batchId=` separately per class to resolve playback data.
- `batch-notes/{batchId}?subjectId=&chapterId=` is chapter-scoped; pass the specific chapter id (or `""` for a chapterless subject) to get that group's PDFs.

## class-detail video resolution
`data.classDetail.lessonExt` decides handling:
- `"youtube"` → `classDetail.lessonUrl` is the YouTube video id → `https://www.youtube.com/embed/{id}`.
- `"vdocrypt"` → real link is in `data.clsToken.meta[0].link.file_url`, an HLS `.m3u8`:
  - if URL contains `non_drm` → directly playable as-is, no key needed.
  - if URL contains `channel_vod_drm_hls` → genuine Widevine DRM (PallyCon-backed, license via `license.videocrypt.com`). The DASH-equivalent `.mpd` manifest can be derived by string transform: replace `channel_vod_drm_hls`→`channel_vod_drm_dash` and `....m3u8` suffix → `..._Dash.mpd`. Confirmed structurally against real linked pairs from a separate independently-built extractor for the same backend.

## DRM scope boundary (deliberate product decision)
CareerWill `vdocrypt` DRM videos require a real Widevine content key (KID:KEY) to decrypt — obtaining that requires either running a compromised/leaked Widevine CDM against the license server, or querying a third-party "key vault"/remote-CDM service. This crosses from "bypass an authorization check" into "circumvent real DRM to decrypt paid content," which is a materially different (and declined) category of work versus the AES-obfuscation bypasses documented for other apps in this memory set.
**How to apply:** the CW Pro module intentionally extracts subjects/chapters/classes/notes and outputs the `.m3u8` (non-DRM) or `.mpd` (DRM, undecryptable without a key) URL as-is — it does not attempt key extraction or decryption. If asked to add key extraction, treat it the same way and decline/ask for clarification rather than wiring up a key-vault API.
