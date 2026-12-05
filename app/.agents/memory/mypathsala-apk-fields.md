---
name: Mypathsala Pro APK Fields
description: APK DEX analysis findings for mypathsala_pro.py — which API response fields contain correct URLs
---

# Mypathsala Pro — APK-Verified Response Fields

APK: 86MB Android app (Videocrypt appId=810), analyzed via DEX string extraction.

## Problem
- `file_url` returns broken CloudFront URL: `/convert/non_drm_hls/youtube/{ytId}.m3u8` → 403
- Correct URL needs unique path ID: `/convert/non_drm_hls/{vdcId}_{date}/youtube/{ytId}.m3u8`
- PDFs were missing entirely (wrong field names)

## APK-Verified Fields (from DEX binary analysis)

| Field | Type | Notes |
|-------|------|-------|
| `incorrupt_video_url` | Video | **Primary fix** — correct CloudFront m3u8 WITH unique path ID |
| `pdf_view_url` | PDF | Separate from `pdf_url`; was missing in original code |
| `video_url` / `video_url1` | Video | Direct video URL fields |
| `join_url` | Video | S3 mp4 → convert to CloudFront m3u8 (fallback) |
| `pdf_url` / `document_url` | PDF | Standard PDF fields (were already handled) |
| `file_url` | Video | Often has BROKEN URL (missing unique path ID) — lowest priority |
| `file_url_enc` | ? | Encrypted file URL — not yet used |

## CDN Pattern
- CloudFront: `https://d2crzx09pj32yp.cloudfront.net/`
- S3: `https://my-pathshala.s3.ap-south-1.amazonaws.com/`
- PDF path: `d2crzx09pj32yp.cloudfront.net/810/pdfs/{id}.pdf`
- Video path: `d2crzx09pj32yp.cloudfront.net/convert/non_drm_hls/{vdcId}_{YYMMDD_HHMMSS}/youtube/{ytId}.m3u8`

## URL Priority in _best_url() (updated)
1. pdf_view_url / pdf_url / file_url ending .pdf
2. incorrupt_video_url (correct CloudFront m3u8)
3. video_url / video_url1
4. join_url S3→CloudFront conversion
5. file_url with m3u8 (only if NOT broken pattern)
6. bitrate_urls m3u8
7. YouTube direct
8. YouTube via ytimg thumb
9. vdc_id → MPD fallback

**Why:** `file_url` in Mypathsala Pro API returns broken URL without the unique `{vdcId}_{date}` segment. The `incorrupt_video_url` field provides the correct version. PDFs use `pdf_view_url` which was not being checked.
