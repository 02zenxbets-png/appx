from config import MONGO_URL
from motor.motor_asyncio import AsyncIOMotorClient as MongoCli

mongo = MongoCli(MONGO_URL)
db = mongo.dams.dams_tokens


async def save_dams_token(user_id: int, jwt_token: str, dams_user_id: str):
    await db.update_one(
        {"_id": user_id},
        {"$set": {
            "jwt_token": jwt_token,
            "dams_user_id": dams_user_id,
        }},
        upsert=True,
    )


async def get_dams_token(user_id: int):
    doc = await db.find_one({"_id": user_id})
    if doc:
        return doc.get("jwt_token"), doc.get("dams_user_id")
    return None, None


async def delete_dams_token(user_id: int):
    await db.delete_one({"_id": user_id})


async def list_all_dams_tokens() -> list:
    """Return list of all docs: {user_id, jwt_token, dams_user_id}."""
    cursor = db.find({})
    docs = []
    async for doc in cursor:
        docs.append({
            "user_id":     doc.get("_id"),
            "jwt_token":   doc.get("jwt_token", ""),
            "dams_user_id": doc.get("dams_user_id", ""),
        })
    return docs


async def update_dams_token(user_id: int, jwt_token: str):
    await db.update_one(
        {"_id": user_id},
        {"$set": {"jwt_token": jwt_token}},
    )
