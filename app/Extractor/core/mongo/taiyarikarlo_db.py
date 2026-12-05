from config import MONGO_URL
from motor.motor_asyncio import AsyncIOMotorClient as MongoCli

mongo = MongoCli(MONGO_URL)
db = mongo.taiyarikarlo.tk_tokens


async def save_tk_token(user_id: int, id_token: str, refresh_token: str, uid: str):
    await db.update_one(
        {"_id": user_id},
        {"$set": {
            "id_token": id_token,
            "refresh_token": refresh_token,
            "uid": uid,
        }},
        upsert=True,
    )


async def get_tk_token(user_id: int):
    doc = await db.find_one({"_id": user_id})
    if doc:
        return doc.get("id_token"), doc.get("refresh_token"), doc.get("uid")
    return None, None, None


async def delete_tk_token(user_id: int):
    await db.delete_one({"_id": user_id})


async def list_all_tk_tokens() -> list:
    cursor = db.find({})
    docs = []
    async for doc in cursor:
        docs.append({
            "user_id":       doc.get("_id"),
            "id_token":      doc.get("id_token", ""),
            "refresh_token": doc.get("refresh_token", ""),
            "uid":           doc.get("uid", ""),
        })
    return docs


async def update_tk_token(user_id: int, id_token: str):
    await db.update_one({"_id": user_id}, {"$set": {"id_token": id_token}})
