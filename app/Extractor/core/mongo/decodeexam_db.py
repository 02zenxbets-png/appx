from config import MONGO_URL
from motor.motor_asyncio import AsyncIOMotorClient as MongoCli

mongo = MongoCli(MONGO_URL)
db = mongo.decodeexam.de_tokens


async def save_de_token(user_id: int, token: str):
    await db.update_one(
        {"_id": user_id},
        {"$set": {"token": token}},
        upsert=True,
    )


async def get_de_token(user_id: int):
    doc = await db.find_one({"_id": user_id})
    if doc:
        return doc.get("token", "")
    return ""


async def delete_de_token(user_id: int):
    await db.delete_one({"_id": user_id})
