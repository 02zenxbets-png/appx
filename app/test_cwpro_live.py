#!/usr/bin/env python3
"""
Test CW Pro login with the credentials you provided.
This will show exactly what error is happening.
"""
import asyncio
import aiohttp
import base64
import datetime
import zoneinfo

from Crypto.Cipher import AES
from Crypto.Util.Padding import pad

phone = "9341483759"
password = "A1b2c3d4@e5"
BASE = "https://elearn.crwilladmin.com/api/v10/"


def _cwkey():
    IST = zoneinfo.ZoneInfo("Asia/Kolkata")
    key = b"E12K7l97Z7wCo3Gu"
    iv = b"mOk15J2m12qZ2tKI"
    now = datetime.datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S")
    plain = f"{now}||careerwillapp||{now}"
    cipher = AES.new(key, AES.MODE_CBC, iv)
    enc = cipher.encrypt(pad(plain.encode(), 16))
    return base64.b64encode(enc).decode()


def _hdr(token: str = ""):
    return {
        "token": token,
        "userType": "",
        "appver": "137",
        "apptype": "android",
        "cwkey": _cwkey(),
        "content-type": "application/json; charset=UTF-8",
        "accept-encoding": "gzip",
        "user-agent": "okhttp/5.0.0-alpha.2",
    }


async def test_login():
    body = {
        "phone": phone,
        "password": password,
        "deviceType": "android",
        "deviceToken": "fake_device_token",
        "deviceIMEI": "d57adbd8a7b8u9i9",
        "deviceVersion": "Q(Android 10.0)",
        "deviceModel": "Xiaomi M2007J20CI",
    }

    async with aiohttp.ClientSession() as sess:
        print(f"🔄 Attempting CW Pro login...")
        print(f"   Phone: {phone}")
        print(f"   Endpoint: POST {BASE}login-other")
        print()

        try:
            async with sess.post(
                BASE + "login-other",
                json=body,
                headers=_hdr(),
                timeout=aiohttp.ClientTimeout(total=30),
                ssl=False,
            ) as r:
                print(f"📊 Response Status: {r.status}")
                print(f"📊 Content-Type: {r.headers.get('content-type', 'N/A')}")

                try:
                    data = await r.json(content_type=None)
                    print(f"\n✅ Parsed JSON Response:")
                    import json
                    print(json.dumps(data, indent=2))

                    if r.status == 200:
                        token = (data.get("data") or {}).get("token", "")
                        if token:
                            print(f"\n🎉 Login SUCCESS! Token: {token[:50]}...")
                        else:
                            msg = data.get("message") or data.get("msg") or "No token in response"
                            print(f"\n❌ Login FAILED: {msg}")
                    else:
                        print(f"\n❌ Server returned {r.status}")

                except Exception as e:
                    text = await r.text()
                    print(f"\n❌ Failed to parse JSON:")
                    print(f"   Error: {e}")
                    print(f"   Raw Response (first 500 chars):")
                    print(f"   {text[:500]}")

                    if r.status == 403:
                        if "cloudflare" in text.lower() or "just a moment" in text.lower():
                            print(
                                "\n⚠️  Cloudflare Challenge Detected!")
                            print(
                                "    The server is blocking requests with an anti-bot check.")
                            print(
                                "    Try again after 5-10 minutes or use a different network.")

        except asyncio.TimeoutError:
            print("❌ Request timed out (30 seconds)")
        except Exception as e:
            print(f"❌ Network error: {e}")


if __name__ == "__main__":
    asyncio.run(test_login())
