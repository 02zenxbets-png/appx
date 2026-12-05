from config import MONGO_URL
from motor.motor_asyncio import AsyncIOMotorClient as MongoCli

mongo = MongoCli(MONGO_URL)
db = mongo.eduteria.eduteria_sessions


async def save_eduteria_session(user_id: int, jwt: str, edu_user_id: str, mobile: str = ""):
    await db.update_one(
        {"_id": user_id},
        {"$set": {"jwt": jwt, "edu_user_id": str(edu_user_id), "mobile": mobile}},
        upsert=True,
    )


async def get_eduteria_session(user_id: int):
    doc = await db.find_one({"_id": user_id})
    if doc:
        return doc.get("jwt", ""), doc.get("edu_user_id", "0"), doc.get("mobile", "")
    return None, None, None


async def delete_eduteria_session(user_id: int):
    await db.delete_one({"_id": user_id})


async def list_all_eduteria_sessions() -> list:
    cursor = db.find({})
    docs = []
    async for doc in cursor:
        docs.append({
            "user_id":     doc.get("_id"),
            "edu_user_id": doc.get("edu_user_id", ""),
            "mobile":      doc.get("mobile", ""),
        })
    return docs
