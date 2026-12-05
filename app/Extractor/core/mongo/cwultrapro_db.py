"""
CW Ultra Pro — token cache (one shared owner token for all users).
"""

from config import MONGO_URL
from motor.motor_asyncio import AsyncIOMotorClient as MongoCli

mongo = MongoCli(MONGO_URL)
db    = mongo.cwultrapro_db
col   = db.tokens


async def get_cw_ultra_token() -> str:
    doc = await col.find_one({"_id": "owner"})
    return (doc or {}).get("token", "")


async def set_cw_ultra_token(token: str) -> None:
    await col.update_one(
        {"_id": "owner"},
        {"$set": {"token": token}},
        upsert=True,
    )


async def del_cw_ultra_token() -> None:
    await col.delete_one({"_id": "owner"})
