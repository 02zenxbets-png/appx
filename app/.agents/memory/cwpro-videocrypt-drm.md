---
name: CW Pro / CW Ultra Pro — Videocrypt DRM Key Extraction
description: How DRM video URLs are obtained and formatted in cwpro.py and cwultrapro.py
---

## Rule
DRM videos (`lessonExt == "vdocrypt"`) use the Videocrypt DRM API, NOT the `clsToken.meta[0].link.file_url` field (which is always `[]` in live responses).

**Why:** The `clsToken` field from `class-detail` is always empty for DRM content. The real MPD URL + PallyCon token come from a separate `POST https://api.videocrypt.com/getVideoDetailsDrm` call.

## Output Format
`mpd_url*{class_id}:{KID_hex}:{KEY_hex}`

- `class_id` = the CW platform class ID (from `class-list` response, e.g. `cls.get("id")`)
- `KID_hex` = 32-char lowercase hex extracted from MPD `cenc:default_KID`
- `KEY_hex` = 32-char lowercase hex Widevine content key (requires CDM)

## Videocrypt API
- **Endpoint:** `POST https://api.videocrypt.com/getVideoDetailsDrm`
- **Body:** `{"name": lessonUrl, "flag": "1"}` where `lessonUrl` = full string from `classDetail.lessonUrl` (e.g. `"4803379_0_4324133529491639"`)
- **Headers (all base64-encoded, NOT decoded):**
  - `accessKey` = `SDlSWlFMMlZQRkpYR1RTQktNQTY=`
  - `secretKey` = `UVl6cElxR1hDdWZiM2FXMmlPRTRGUjc1OGNnUHlKdmtzbm1Ub3R4ag==`
  - `account-id` = `10003747`
  - `user-id` = numeric user_id from login response (`data.user_id`)
  - `device-type` = `"1"`, `version` = `"2"`
- **Response:** `data.link.file_url` = signed CloudFront MPD URL, `data.link.token` = PallyCon token

## Widevine Key Extraction
- License server: `https://license.videocrypt.com/validateLicense`
- Header: `pallycon-customdata-v2: <token>`
- Requires pywidevine + `.wvd` CDM file → set `CW_CDM_PATH` env var
- Without CDM: output `mpd_url*class_id:KID:` (empty KEY field, at least gives MPD + KID)

## user_id Flow
- `_login()` now returns 3-tuple `(token, vc_uid, err_msg)`
- `vc_uid` = `str(data.get("user_id"))` from login response (e.g. `"7127760"`)
- Passed through `_extract_batch(vc_uid=vc_uid)` → `_resolve_video(detail, class_id, vc_uid)`

## Files Changed
- `Extractor/modules/cwpro.py`
- `Extractor/modules/cwultrapro.py`
Both have identical Videocrypt helpers and async `_resolve_video`.
