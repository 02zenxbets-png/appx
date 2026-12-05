from config import MONGO_URL
from motor.motor_asyncio import AsyncIOMotorClient as MongoCli

mongo = MongoCli(MONGO_URL)
db = mongo.sarrthi.sarrthi_tokens


async def save_sarrthi_token(user_id: int, access_token: str, refresh_token: str):
    await db.update_one(
        {"_id": user_id},
        {"$set": {
            "access_token": access_token,
            "refresh_token": refresh_token,
        }},
        upsert=True,
    )


async def get_sarrthi_token(user_id: int):
    doc = await db.find_one({"_id": user_id})
    if doc:
        return doc.get("access_token"), doc.get("refresh_token")
    return None, None


async def delete_sarrthi_token(user_id: int):
    await db.delete_one({"_id": user_id})


async def list_all_sarrthi_tokens() -> list:
    cursor = db.find({})
    docs = []
    async for doc in cursor:
        docs.append({
            "user_id":       doc.get("_id"),
            "access_token":  doc.get("access_token", ""),
            "refresh_token": doc.get("refresh_token", ""),
        })
    return docs


async def update_sarrthi_token(user_id: int, access_token: str):
    await db.update_one({"_id": user_id}, {"$set": {"access_token": access_token}})
