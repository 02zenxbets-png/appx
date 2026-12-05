"""
Per-app proxy settings, editable at runtime via /setproxy (owner only).

Each app (e.g. "CW" for CW Pro) has its own stored proxy URL, so different
extractor modules can be routed through different proxies without a
redeploy.
"""

from config import MONGO_URL
from motor.motor_asyncio import AsyncIOMotorClient as MongoCli

mongo = MongoCli(MONGO_URL)
db = mongo.proxy_db
col = db.proxies


async def get_proxy(app_name: str) -> str:
    doc = await col.find_one({"app": app_name})
    return (doc or {}).get("url", "")


async def set_proxy(app_name: str, url: str) -> None:
    await col.update_one({"app": app_name}, {"$set": {"url": url}}, upsert=True)
