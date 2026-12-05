from config import MONGO_URL
from motor.motor_asyncio import AsyncIOMotorClient as MongoCli

mongo = MongoCli(MONGO_URL)
db = mongo.imarticus.imarticus_tokens


async def save_imarticus_tokens(user_id: int, at: str, rt: str, secret: str,
                                 aid: str, pid: str):
    await db.update_one(
        {"_id": user_id},
        {"$set": {"at": at, "rt": rt, "secret": secret, "aid": aid, "pid": pid}},
        upsert=True,
    )


async def get_imarticus_tokens(user_id: int):
    doc = await db.find_one({"_id": user_id})
    if doc:
        return doc.get("at"), doc.get("rt"), doc.get("secret"), doc.get("aid"), doc.get("pid")
    return None, None, None, None, None


async def delete_imarticus_tokens(user_id: int):
    await db.delete_one({"_id": user_id})
