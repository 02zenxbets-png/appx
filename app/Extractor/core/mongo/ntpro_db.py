from config import MONGO_URL
from motor.motor_asyncio import AsyncIOMotorClient as MongoCli

mongo = MongoCli(MONGO_URL)
db = mongo.ntpro.sessions

async def save_session(user_id: int, phone: str, token: str, uid: str):
    await db.update_one(
        {"user_id": user_id},
        {"$set": {"phone": phone, "token": token, "uid": uid}},
        upsert=True,
    )

async def get_session(user_id: int):
    doc = await db.find_one({"user_id": user_id})
    if doc:
        return doc.get("phone", ""), doc.get("token", ""), doc.get("uid", "0")
    return "", "", ""

async def delete_session(user_id: int):
    await db.delete_one({"user_id": user_id})
