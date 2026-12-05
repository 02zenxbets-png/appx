from config import MONGO_URL
from motor.motor_asyncio import AsyncIOMotorClient as MongoCli

mongo = MongoCli(MONGO_URL)
db = mongo.civilguruji.cg_tokens


async def save_cg_token(user_id: int, token: str, user_doc_id: str = ""):
    await db.update_one(
        {"_id": user_id},
        {"$set": {"token": token, "user_doc_id": user_doc_id}},
        upsert=True,
    )


async def get_cg_token(user_id: int):
    doc = await db.find_one({"_id": user_id})
    if doc:
        return doc.get("token"), doc.get("user_doc_id", "")
    return None, ""


async def delete_cg_token(user_id: int):
    await db.delete_one({"_id": user_id})
