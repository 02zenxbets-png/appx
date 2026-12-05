---
name: Imarticus Learning Pro API
description: Full auth + content extraction flow for pegasus.imarticus.org
---

## Base URL
`https://pegasus.imarticus.org/api`

## Auth Flow (3 steps)

### Step 1: OTP
```
POST /account/req_otp_mobile
Body: {"c_code":"91","mobile":"<mobile>"}
Response: {success:true, data:{aid:"<aid>"}}
```

### Step 2: Verify OTP
```
POST /account/verify_otps
Body: {"aid":"<aid>","m_otp":"<otp>"}   ← field is m_otp NOT otp!
Response: {success:true, data:{at, rt, secret, Account:{_id:aid}, Profile:[{_id:pid}]}}
```

### Step 3: Authenticate Course (get crs_tkn)
```
POST /auth/at_crs
Body: {
  headers: {"Content-Type":"application/json","x-access-token":""},
  p_id: <user_pid>,
  crs_id: <course_id>,
  a_id: <user_aid>,
  d_id: "any-uuid",
  cl: "W",
  tokn: <at>
}
Cookies: at=<at>; aid=<aid>; pid=<pid>; isLoggedIn=true
Response: {success:true, data:{at: <crs_tkn>}}  ← crs_tkn is in data.at!
```

## Content Flow

### Get My Courses
```
POST /course/my_crs
Body: {aid:<at>, tokn:<at>, pid:<user_pid>, cl:"W"}
Cookies: at=<at>; pid=<pid>; isLoggedIn=true
Response: {data:{courses:[{_id, name, btch_name, pid:<CRS_PID>, gids:[<gid>]}]}}
IMPORTANT: course.pid (CRS_PID) ≠ user's pid — needed for o_lc
```

### Get Chapters
```
GET /courselib/levelContent?&cid=<crs_id>&pid=<user_pid>&aid=<aid>&cl=W
Header: x-access-crs-token: <crs_tkn>
Cookies: at=<at>; crs_tkn=<crs_tkn>; aid=<aid>; pid=<user_pid>; isLoggedIn=true
Response: {data:{contents:[{_id:<chap_id>, nm:<name>, lec:[<lec_id>,...], pdf:[...]}]}}
```

### Get Lecture Video URL (KEY ENDPOINT)
```
POST /courselib/o_lc
Header: x-access-crs-token: <crs_tkn>
Body: {
  crs_id: <course_id>,
  p_id: <CRS_PID>,      ← course.pid from my_crs, NOT user pid!
  cp_id: <chap_id>,
  lc_id: <lec_id>,
  a_id: <user_aid>,
  cl: "W",
  tim: 0,
  done: false
}
Response: {success:true, data:{
  nm: "Lecture Name",
  url: "https://vz-6fd9aafb-37c.b-cdn.net/<token>/playlist.m3u8",  // signed, expires
  bunny_url: "https://vz-6fd9aafb-37c.b-cdn.net/<uuid>/playlist.m3u8",  // clean, use this!
  bunny_encoding_status: 3,   // 3 = ready
  s3_url: "https://eckcoursevideomedia.s3.ap-south-1.amazonaws.com/...",
  pdf: [],
  vlen: "04:27"
}}
```

## Video URL Priority
1. `s3_url` → **direct S3 MP4 — use this first**; no token issue, stable, always playable
2. `url` → signed BunnyCDN HLS (bcdn_token embedded in path) — expires ~25 min after o_lc call AND **segments 403 in players** (token is in playlist URL path but segment files don't carry it → player loads manifest but can't fetch segments)
3. `bunny_url` → clean HLS URL, **always HTTP 403** (BunnyCDN token auth on library `vz-6fd9aafb-37c`); skip if possible

**No Widevine DRM** — content is unencrypted once you have a working URL.

**Why m3u8 from `url` fails in players:** BunnyCDN path-token auth puts the token in the playlist URL path, but the `.ts` segment files referenced inside the m3u8 are relative paths — player constructs segment requests WITHOUT the token → 403 on every segment even though the manifest loaded fine. Fix: prefer `s3_url` (MP4, no token problem).

## Key Gotchas
- `m_otp` (not `otp`) is the OTP field in verify_otps
- `aid` in my_crs body = access token (at), NOT account ID
- `p_id` in o_lc = course.pid (from my_crs response), NOT user's pid
- crs_tkn returned in `data.at` field of auth/at_crs response
- levelContent is GET with query params (not POST)
- Verified working: 11 lectures extracted from "The Fundamentals of Financial Markets"
