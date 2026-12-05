---
name: Civil Guruji Pro API
description: Complete API flow for civilguruji.com content extraction — auth, content, video URL resolution
---

## Auth
- Header: `x-access-token: <jwt>`  (NOT Authorization: Bearer)
- Email login (no OTP): `POST /api/user/verify/google {email}` → `{userData:[{loginTokens:[{token,isActive}]}]}`
- OTP login: `POST /api/user/signin {phoneNumber,countryCode:"+91",from:""}` → `{data:{_id,access_token:"OTP Sent"}}`, then `POST /api/user/verify {_id,otp}` → `{data:{access_token:jwt}}`
- MongoDB key: `"accessToken"` in localStorage (bot uses `Extractor/core/mongo/civilguruji_db.py`)

## Public Course List
- `GET /api/course/all` — 349+ courses, no auth needed
- Returns `[{_id, name, url, learnerCount, ...}]`

## Course Content
- `GET /api/course/course-details/{courseId}` with `x-access-token` header
- Does NOT check if course is purchased — any valid JWT works for any course
- Structure:
  ```
  {
    courseDetail: {
      courseContents: [{
        courseContentName,    # module name (NOT "name")
        courseSubContents: [{
          name,              # lecture name
          type,              # 1=video, 2=doc, 3=folder (skip type 3)
          videoUrl,          # iframe embed or direct URL
          attachments: [{label, data}]  # data = PDF/file URL
        }]
      }]
    }
  }
  ```

## Video URL Resolution
- `videoUrl` is an iframe: `<iframe src="https://iframe.mediadelivery.net/embed/{lib}/{vid}?...">`
- Extract lib+vid with regex: `iframe\.mediadelivery\.net/embed/(\d+)/([a-f0-9-]+)`
- Fetch embed page and extract m3u8: `https://vz-*.b-cdn.net/{vid}/playlist.m3u8`

## PDF URLs
- `attachments[].data` — direct URLs (filedn.com, drive.google.com, etc.)
- Skip entries where `data` is empty

## Packages
- Package list: `GET /api/course/categories` (with auth) → find category where `name == "Complete Training Course"` → its `courseList` has all 8 packages with `{_id, name}`
- 8 packages: COPs For BIM, SDO Membership, COPs for Geotechnical, COPs for Highway Construction Training, Complete Revit - Way to BIM, COPs for Bridge, COPs for Building, Construction Library
- Package IDs also appear in courses' `packageSkills` array — used as fallback to enumerate individual courses in a package
- Extraction strategy: try `GET /course/course-details/{packageId}` first (works if purchased as unit); fallback = collect courses where `packageSkills` contains the package ID, extract each individually
- Package detail endpoint returns 404 for unpurchased accounts (expected — test email has no purchases)

## Module Location
- `Extractor/modules/civilguruji.py`
- `Extractor/core/mongo/civilguruji_db.py`
- Button: `custom_button` in `start.py`, callback `civilguruji_pro_`
