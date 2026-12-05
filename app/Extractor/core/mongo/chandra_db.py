from config import MONGO_URL
from motor.motor_asyncio import AsyncIOMotorClient as MongoCli

mongo = MongoCli(MONGO_URL)
db = mongo.chandra.chandra_creds


async def save_chandra_creds(user_id: int, phone: str, password: str):
    await db.update_one(
        {"_id": user_id},
        {"$set": {"phone": phone, "password": password}},
        upsert=True,
    )


async def get_chandra_creds(user_id: int):
    doc = await db.find_one({"_id": user_id})
    if doc:
        return doc.get("phone", ""), doc.get("password", "")
    return None, None


async def delete_chandra_creds(user_id: int):
    await db.delete_one({"_id": user_id})


async def list_all_chandra_creds() -> list:
    cursor = db.find({})
    docs = []
    async for doc in cursor:
        docs.append({
            "user_id":  doc.get("_id"),
            "phone":    doc.get("phone", ""),
            "password": doc.get("password", ""),
        })
    return docs


async def update_chandra_creds(user_id: int, phone: str, password: str):
    await db.update_one(
        {"_id": user_id},
        {"$set": {"phone": phone, "password": password}},
    )
