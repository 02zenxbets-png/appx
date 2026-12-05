from config import MONGO_URL
from motor.motor_asyncio import AsyncIOMotorClient as MongoCli

mongo = MongoCli(MONGO_URL)
db = mongo.nprep.nprep_tokens


async def save_nprep_token(user_id: int, token: str):
    await db.update_one(
        {"_id": user_id},
        {"$set": {"token": token}},
        upsert=True,
    )


async def get_nprep_token(user_id: int):
    doc = await db.find_one({"_id": user_id})
    return doc["token"] if doc else None


async def delete_nprep_token(user_id: int):
    await db.delete_one({"_id": user_id})


async def list_all_nprep_tokens() -> list:
    cursor = db.find({})
    docs = []
    async for doc in cursor:
        docs.append({
            "user_id": doc.get("_id"),
            "token":   doc.get("token", ""),
        })
    return docs


async def update_nprep_token(user_id: int, token: str):
    await db.update_one({"_id": user_id}, {"$set": {"token": token}})
