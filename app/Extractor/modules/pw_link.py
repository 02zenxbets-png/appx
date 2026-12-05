"""
PW Batch ID Resolver
====================
Supported input formats (PwPro only):

  1. 6a0d3c364d7c3199483fd8e0
     (plain 24-char hex Batch ID)

  2. https://www.pw.live/study/batches/lakshya-neet-3-0-2025-589124/batch-overview
     (study path with text slug)

  3. https://www.pw.live/ae-je/civil/batches/ashoka-2-0-batch-d---ae-je-civil-431690
     (category path with text slug)

Both URL formats are matched via the /batches/{slug} pattern.
If slug is a 24-char hex → used directly.
If slug is a text slug → resolved via PW batch-service API.
"""

import re

import aiohttp

HEX_24      = re.compile(r'^[a-f0-9]{24}$', re.I)
BATCH_ID_PATH = re.compile(r'/batches/([a-f0-9]{24})(?=/|$)', re.I)
BATCH_SLUG  = re.compile(r'/batches/([^/?#\s]+?)(?:[/?#]|$)', re.I)

PW_API  = "https://api.penpencil.co"
TIMEOUT = aiohttp.ClientTimeout(total=20)

_HDR = {
    "client-id":      "system-admin",
    "client-version": "100",
    "client-type":    "WEB",
    "Accept":         "application/json",
}


def _auth_headers(token: str | None) -> dict:
    h = dict(_HDR)
    if token:
        h["authorization"] = f"Bearer {token}"
    return h


async def _slug_to_id(sess: aiohttp.ClientSession, slug: str, token: str | None) -> str | None:
    """Resolve a text slug to a batch _id via PW batch-service API."""
    url = f"{PW_API}/v3/batches/{slug}/details"
    try:
        async with sess.get(url, headers=_auth_headers(token), timeout=TIMEOUT, ssl=False) as r:
            if r.status == 200:
                data = await r.json()
                b = data.get("data", {})
                return b.get("_id") or b.get("id")
    except Exception:
        pass
    return None


async def resolve_pw_batch_id(
    sess: aiohttp.ClientSession,
    raw: str,
    token: str | None = None,
) -> str:
    """
    Resolve input to a 24-char hex Batch ID.
    Accepted: plain hex ID, or a pw.live URL with /batches/{slug}.
    Raises ValueError on failure.
    """
    text = raw.strip()

    # Format 1: plain 24-char hex Batch ID
    if HEX_24.match(text):
        return text.lower()

    # Nested subject/topic links contain the batch ID directly in the path.
    batch_id_match = BATCH_ID_PATH.search(text)
    if batch_id_match:
        return batch_id_match.group(1).lower()

    # Other pw.live URL formats — extract slug from /batches/{slug}
    m = BATCH_SLUG.search(text)
    if m:
        slug = m.group(1)

        # Slug is itself a hex ID
        if HEX_24.match(slug):
            return slug.lower()

        # Slug is a text slug — resolve via API
        bid = await _slug_to_id(sess, slug, token)
        if bid:
            return bid

        raise ValueError(
            f"❌ Batch slug resolve nahi hua: <code>{slug}</code>\n"
            "Check karo link sahi hai ya nahi."
        )

    raise ValueError(
        "❌ Invalid input.\n\n"
        "Sirf ye formats accept hote hain:\n"
        "• Plain Batch ID: <code>6a0d3c364d7c3199483fd8e0</code>\n"
        "• pw.live link: <code>https://www.pw.live/study/batches/.../batch-overview</code>"
    )


async def fetch_batch_details(
    sess: aiohttp.ClientSession,
    batch_id: str,
    token: str | None = None,
) -> dict:
    """Fetch batch name, price, thumbnail for a given batch_id."""
    url = f"{PW_API}/v3/batches/{batch_id}/details"
    try:
        async with sess.get(url, headers=_auth_headers(token), timeout=TIMEOUT, ssl=False) as r:
            if r.status == 200:
                data = await r.json()
                b = data.get("data", {})
                price = b.get("fee", {})
                if isinstance(price, dict):
                    price = price.get("amount") or price.get("offerPrice") or 0
                return {
                    "id":        batch_id,
                    "name":      b.get("name", batch_id),
                    "price":     price,
                    "thumbnail": b.get("imageUrl", ""),
                    "expired":   False,
                }
    except Exception:
        pass
    return {
        "id":        batch_id,
        "name":      batch_id,
        "price":     0,
        "thumbnail": "",
        "expired":   False,
    }
