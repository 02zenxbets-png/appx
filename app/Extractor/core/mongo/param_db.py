from config import MONGO_URL
from motor.motor_asyncio import AsyncIOMotorClient as MongoCli

mongo = MongoCli(MONGO_URL)
db = mongo.param.param_creds


async def save_param_creds(user_id: int, mobile: str, password: str):
    await db.update_one(
        {"_id": user_id},
        {"$set": {"mobile": mobile, "password": password}},
        upsert=True,
    )


async def get_param_creds(user_id: int):
    doc = await db.find_one({"_id": user_id})
    if doc:
        return doc.get("mobile", ""), doc.get("password", "")
    return None, None


async def delete_param_creds(user_id: int):
    await db.delete_one({"_id": user_id})
