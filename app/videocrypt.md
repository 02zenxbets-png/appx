# VideoCrypt DRM — Complete Download Guide

> Platform: `chandraacademy.videocrypt.in` (same system for ALL `*.videocrypt.in` platforms)
> DRM Provider: **PallyCon Widevine L3** by INKA Entworks
> License Server: `https://license.videocrypt.com/validateLicense`
> Last verified: June 2025

---

## Kya chahiye (Requirements)

| Tool | Install |
|------|---------|
| Python 3.9+ | already available |
| `pywidevine` | `pip install pywidevine` |
| `yt-dlp` | `pip install yt-dlp` |
| `N_m3u8DL-RE` | https://github.com/nilaoda/N_m3u8DL-RE/releases |
| `mp4decrypt` | https://www.bento4.com/downloads/ |
| `.wvd` CDM file | See section below |

---

## CDM (`.wvd` file) Kaise Milega

Yeh ek Widevine L3 device file hai — keys isi se banti hain.

### Option A — GitHub se (Public CDM)
```
GitHub search: "widevine l3 device wvd" ya "WidevineClient"
Search: site:github.com "device.wvd" OR "client_id.bin private_key.pem"
```
Popular repos: `devine`, `pywidevine`, `WVDumper`

### Option B — Android Device se Extract Karo
1. Rooted Android phone chahiye (ya emulator)
2. Tools: `wvdumper` ya `wvd-extractor`
3. `adb shell` → dump Widevine keybox
4. `pywidevine create-device -t ANDROID -l 3 --client-id client_id.bin --private-key private_key.pem -o device.wvd`

### Option C — Frida se (bina root)
```bash
# Frida server install karo Android mein
pip install frida-tools
# Script: https://github.com/hyugogirubato/KeyDive
python3 keydive.py --device <device_id>
# Yeh automatically client_id.bin + private_key.pem dump karega
```

---

## 3 Cheezein Chahiye Download ke Liye

```
1. MPD URL   → signed CloudFront URL ending in .mpd?X-Amz-Signature=...
2. PallyCon  → pallycon-customdata-v2 token (from /web/Auth/video API)
3. CDM file  → device.wvd (Widevine L3)
```

---

## MPD URL + PallyCon Token Kaise Milega

### Method 1 — Web API (Purchased Account)

```python
import requests, base64, json, warnings
warnings.filterwarnings("ignore")

BASE = "https://chandraacademy.videocrypt.in"   # platform subdomain change karo
s = requests.Session()
s.headers.update({"User-Agent": "Mozilla/5.0", "X-Requested-With": "XMLHttpRequest"})

def decode_vc(raw):
    r = raw.get("response", "")
    if not r: return raw
    padded = r + "=" * ((4 - len(r) % 4) % 4)
    try: return json.loads(base64.b64decode(padded).decode())
    except: return {}

# Login
s.get(f"{BASE}/web/Auth/login", verify=False)
csrf = s.cookies.get("csrf_name", "")
r = s.post(f"{BASE}/web/Auth/login",
    data={"username": "MOBILE", "password": "PASSWORD",
          "mobile": "MOBILE", "url": "/web/Course/index", "csrf_name": csrf},
    headers={"Content-Type": "application/x-www-form-urlencoded",
             "Referer": f"{BASE}/web/Auth/login", "Origin": BASE},
    verify=False)
dec = decode_vc(r.json())
csrf = dec.get("token") or csrf

# video object mein extra_params.videotoken hota hai
# (purchased course ki video ke liye "0" nahi hoga, real token hoga)
videotoken = "TOKEN_FROM_VIDEO_OBJECT_extra_params_videotoken"

r2 = s.post(f"{BASE}/web/Auth/video",
    data={"token": videotoken, "csrf_name": csrf},
    headers={"Content-Type": "application/x-www-form-urlencoded",
             "X-Requested-With": "XMLHttpRequest"},
    verify=False)
data = decode_vc(r2.json()).get("data", {})
mpd_url       = data.get("file_url", "")   # ← MPD URL (CloudFront signed)
pallycon_token = data.get("token", "")      # ← pallycon-customdata-v2

print(f"MPD: {mpd_url}")
print(f"PallyCon: {pallycon_token}")
```

### Method 2 — Android App Traffic Intercept (mitmproxy)

Yeh method best hai — purchased hona zaroori nahi agar app mein security gap ho:

```bash
# Install mitmproxy
pip install mitmproxy

# Intercept mode start karo
mitmproxy --mode transparent -p 8080

# Android phone mein proxy set karo: 192.168.x.x:8080
# mitmproxy CA certificate install karo Android mein

# Ab app mein video play karo
# mitmproxy mein yeh requests dekhni chahiye:
#   POST .../web/Auth/video   → response mein file_url + token
#   POST license.videocrypt.com/validateLicense → binary (license)
```

**mitmproxy script** — automatic capture:
```python
# mitm_capture.py
from mitmproxy import http
import json, base64

def response(flow: http.HTTPFlow):
    url = flow.request.url
    
    # Capture /web/Auth/video response
    if "Auth/video" in url and flow.response.status_code == 200:
        try:
            raw = flow.response.json()
            r = raw.get("response", "")
            padded = r + "=" * ((4 - len(r) % 4) % 4)
            data = json.loads(base64.b64decode(padded))["data"]
            with open("/tmp/vc_capture.txt", "a") as f:
                f.write(f"MPD: {data.get('file_url')}\n")
                f.write(f"TOKEN: {data.get('token')}\n\n")
            print(f"[CAPTURED] MPD: {data.get('file_url', '')[:80]}")
        except: pass

# Run: mitmproxy -s mitm_capture.py
```

---

## PSSH Extract karo MPD se

```python
import requests, re, base64, warnings
warnings.filterwarnings("ignore")

def get_pssh(mpd_url: str) -> str:
    r = requests.get(mpd_url, verify=False, timeout=30)
    content = r.text
    
    WV_SYS_HEX = "edef8ba979d64acea3c827dcd51d21ed"
    WV_SYS = bytes.fromhex(WV_SYS_HEX)
    
    # Method 1: <cenc:pssh> tags
    all_pssh = re.findall(r'<cenc:pssh[^>]*>([A-Za-z0-9+/=]+)</cenc:pssh>', content, re.I)
    for p in all_pssh:
        try:
            if WV_SYS in base64.b64decode(p + "=="):
                return p
        except: pass
    if all_pssh:
        return all_pssh[0]
    
    # Method 2: ContentProtection with Widevine UUID
    cp = re.findall(
        r'schemeIdUri="urn:uuid:edef8ba9-79d6-4ace-a3c8-27dcd51d21ed".*?</ContentProtection>',
        content, re.S | re.I)
    for block in cp:
        m = re.search(r'<cenc:pssh>([A-Za-z0-9+/=]+)</cenc:pssh>', block, re.I)
        if m: return m.group(1)
    
    # Method 3: init segment se
    inits = re.findall(r'initialization="([^"]+)"', content)
    for seg in inits[:3]:
        if not seg.startswith("http"):
            seg = mpd_url.rsplit("/", 1)[0] + "/" + seg
        try:
            rb = requests.get(seg, verify=False, timeout=10).content
            i = 0
            while i < len(rb) - 8:
                sz = int.from_bytes(rb[i:i+4], "big")
                if rb[i+4:i+8] == b"pssh" and rb[i+12:i+28] == WV_SYS:
                    return base64.b64encode(rb[i:i+sz]).decode()
                if sz < 8: break
                i += sz
        except: pass
    return ""
```

---

## Widevine Keys Nikalo (pywidevine)

```python
from pywidevine.cdm import Cdm
from pywidevine.device import Device
from pywidevine.pssh import PSSH
import requests, warnings
warnings.filterwarnings("ignore")

LICENSE_URL = "https://license.videocrypt.com/validateLicense"

def get_keys(pssh_b64: str, pallycon_token: str, wvd_path: str = "device.wvd") -> list:
    """
    Returns: [{"kid": "abc123", "key": "def456"}, ...]
    """
    device     = Device.load(wvd_path)
    cdm        = Cdm.from_device(device)
    session_id = cdm.open()
    
    try:
        pssh      = PSSH(pssh_b64)
        challenge = cdm.get_license_challenge(session_id, pssh)
        
        print(f"  Sending {len(challenge)} byte challenge to license server...")
        
        r = requests.post(
            LICENSE_URL,
            data=challenge,
            headers={
                "Content-Type":           "application/octet-stream",
                "pallycon-customdata-v2": pallycon_token,   # ← CRITICAL
                "User-Agent":             "Mozilla/5.0 Chrome/124.0.0.0",
                "Origin":                 "https://chandraacademy.videocrypt.in",
            },
            verify=False, timeout=30
        )
        
        print(f"  License server: HTTP {r.status_code}")
        
        if r.text.startswith("Invalid"):
            print(f"  ❌ Denied: {r.text}")
            # Error codes:
            # "Invalid Request 1" → challenge binary malformed
            # "Invalid Request 2" → pallycon-customdata-v2 missing/wrong
            # "Invalid Request 3" → token expired
            return []
        
        cdm.parse_license(session_id, r.content)
        keys = []
        for key in cdm.get_keys(session_id):
            if key.type == "CONTENT":
                print(f"  ✅ KID: {key.kid.hex}  KEY: {key.key.hex()}")
                keys.append({"kid": key.kid.hex, "key": key.key.hex()})
        return keys
        
    finally:
        cdm.close(session_id)
```

---

## Download + Decrypt — Complete Script

Ek hi script mein poora pipeline:

```python
# vc_drm_download.py
import os, sys, subprocess, requests, re, base64, warnings
warnings.filterwarnings("ignore")

LICENSE_URL = "https://license.videocrypt.com/validateLicense"

def get_pssh(mpd_url):
    r = requests.get(mpd_url, verify=False, timeout=30)
    content = r.text
    WV_SYS = bytes.fromhex("edef8ba979d64acea3c827dcd51d21ed")
    all_pssh = re.findall(r'<cenc:pssh[^>]*>([A-Za-z0-9+/=]+)</cenc:pssh>', content, re.I)
    for p in all_pssh:
        try:
            if WV_SYS in base64.b64decode(p + "=="): return p
        except: pass
    return all_pssh[0] if all_pssh else ""

def get_keys(pssh_b64, pallycon_token, wvd_path="device.wvd"):
    from pywidevine.cdm import Cdm
    from pywidevine.device import Device
    from pywidevine.pssh import PSSH
    device = Device.load(wvd_path)
    cdm = Cdm.from_device(device)
    sid = cdm.open()
    try:
        challenge = cdm.get_license_challenge(sid, PSSH(pssh_b64))
        r = requests.post(LICENSE_URL, data=challenge, verify=False, timeout=30,
            headers={"Content-Type": "application/octet-stream",
                     "pallycon-customdata-v2": pallycon_token,
                     "User-Agent": "Mozilla/5.0"})
        if not r.content or r.text.startswith("Invalid"):
            print(f"License error: {r.text}"); return []
        cdm.parse_license(sid, r.content)
        return [{"kid": k.kid.hex, "key": k.key.hex()}
                for k in cdm.get_keys(sid) if k.type == "CONTENT"]
    finally:
        cdm.close(sid)

def download(mpd_url, name, out_dir):
    os.makedirs(out_dir, exist_ok=True)
    out = os.path.join(out_dir, f"{name}_enc.mp4")
    # yt-dlp
    r = subprocess.run(
        ["yt-dlp", mpd_url, "--allow-unplayable-formats",
         "--fixup", "never", "-o", out, "--no-check-certificate"],
        capture_output=True)
    if r.returncode == 0 and os.path.exists(out):
        return out
    # N_m3u8DL-RE fallback
    subprocess.run(["N_m3u8DL-RE", mpd_url, "--save-name", f"{name}_enc",
                    "--save-dir", out_dir, "--allow-unplayable-formats",
                    "-sv", "best", "-sa", "best"])
    return out

def decrypt(enc_path, keys, out_path):
    key_args = []
    for k in keys: key_args += ["--key", f"{k['kid']}:{k['key']}"]
    subprocess.run(["mp4decrypt"] + key_args + [enc_path, out_path])
    return os.path.exists(out_path)

# ──────────────────────────────────────────────────────────────────────────
# USAGE:
MPD_URL        = "https://d1u60zdbmvay4h.cloudfront.net/.../video.mpd?X-Amz-Signature=..."
PALLYCON_TOKEN = "eyJ1c2VySWQiOi..."   # from /web/Auth/video response → data.token
VIDEO_NAME     = "class5_pok"
WVD_PATH       = "device.wvd"
OUT_DIR        = "downloads"

print("[1/4] Getting PSSH from MPD...")
pssh = get_pssh(MPD_URL)
print(f"      PSSH: {pssh[:40]}...")

print("[2/4] Getting Widevine keys...")
keys = get_keys(pssh, PALLYCON_TOKEN, WVD_PATH)
if not keys:
    print("❌ No keys! Check pallycon_token + device.wvd")
    sys.exit(1)
for k in keys:
    print(f"      {k['kid']}:{k['key']}")

print("[3/4] Downloading encrypted streams...")
enc = download(MPD_URL, VIDEO_NAME, OUT_DIR)

print("[4/4] Decrypting...")
final = os.path.join(OUT_DIR, f"{VIDEO_NAME}.mp4")
if decrypt(enc, keys, final):
    os.remove(enc)
    print(f"✅ Done → {final}")
else:
    print("❌ Decrypt failed — install mp4decrypt from bento4.com")
    print(f"   Manual: mp4decrypt " + " ".join([f"--key {k['kid']}:{k['key']}" for k in keys])
          + f" {enc} {final}")
```

---

## yt-dlp One-Liner (agar keys pehle se hain)

```bash
yt-dlp \
  "MPD_URL" \
  --allow-unplayable-formats \
  --fixup never \
  --add-header "pallycon-customdata-v2:PALLYCON_TOKEN" \
  --key "KID1:KEY1" \
  --key "KID2:KEY2" \
  -o "output.mp4"
```

---

## N_m3u8DL-RE with Keys

```bash
N_m3u8DL-RE "MPD_URL" \
  --key "KID1:KEY1" \
  --key "KID2:KEY2" \
  --save-name "output" \
  --save-dir "./downloads" \
  -sv best -sa best
```

---

## API Flow Summary

```
Web API (purchased account):
  POST /web/Auth/video {token: extra_params.videotoken}
    → response.data.file_url  = MPD_URL (CloudFront signed)
    → response.data.token     = PALLYCON_TOKEN

License Request:
  POST https://license.videocrypt.com/validateLicense
    Headers:
      Content-Type: application/octet-stream
      pallycon-customdata-v2: PALLYCON_TOKEN   ← agar yeh missing ho → "Invalid Request 2"
    Body: Widevine challenge bytes (from pywidevine CDM)
    Response: Widevine license bytes → parse → KID:KEY pairs

Download:
  yt-dlp / N_m3u8DL-RE → encrypted MP4/m4a
  mp4decrypt --key KID:KEY → decrypted MP4
  ffmpeg -c copy → final muxed MP4
```

---

## License Server Error Codes

| Response | Matlab |
|----------|--------|
| `Invalid Request 1` | Widevine challenge binary wrong format |
| `Invalid Request 2` | `pallycon-customdata-v2` header missing ya galat |
| `Invalid Request 3` | Token expired ya revoked |
| `Binary data` (no text) | ✅ Keys mil gaye — parse karo |

---

## Extra Notes

- **CloudFront MPD paths return 403** — signed URL required, manually construct mat karo
- **`videotoken = "0"`** = account ne course purchase nahi kiya, real token nahi milega web API se
- **Widevine robustness**: `SW_SECURE_CRYPTO` = L3 CDM kafi hai, L1 ki zaroorat nahi
- **Same flow** sab `*.videocrypt.in` platforms pe — sirf BASE URL change hoga
- **PallyCon token format**: base64 JSON `{"userId": "...", "cId": "...", "token": "..."}` — server pe generate hota hai, manually construct karna kaam nahi karta

---

## Typical File Structure

```
project/
├── device.wvd          ← CDM (Widevine L3 device file)
├── vc_drm_download.py  ← download script (upar wala)
└── downloads/
    └── video.mp4       ← final decrypted output
```
