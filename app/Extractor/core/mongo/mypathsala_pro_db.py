from config import MONGO_URL
from motor.motor_asyncio import AsyncIOMotorClient as MongoCli

mongo = MongoCli(MONGO_URL)
db = mongo.mypathsala_pro.mypathsala_pro_creds


async def save_mypathsala_creds(user_id: int, mobile: str, password: str):
    await db.update_one(
        {"_id": user_id},
        {"$set": {
            "mobile":     mobile,
            "password":   password,
            "login_type": "password",
            "jwt":        "",
            "uid":        "",
        }},
        upsert=True,
    )


async def save_mypathsala_token(user_id: int, jwt: str, uid: str):
    await db.update_one(
        {"_id": user_id},
        {"$set": {
            "jwt":        jwt,
            "uid":        uid,
            "login_type": "token",
            "mobile":     "",
            "password":   "",
        }},
        upsert=True,
    )


async def get_mypathsala_creds(user_id: int):
    """
    Returns (mobile, password, jwt, uid, login_type)
    All empty strings / None if no session saved.
    """
    doc = await db.find_one({"_id": user_id})
    if doc:
        return (
            doc.get("mobile",     "") or "",
            doc.get("password",   "") or "",
            doc.get("jwt",        "") or "",
            doc.get("uid",        "") or "",
            doc.get("login_type", "password"),
        )
    return None, None, None, None, None


async def delete_mypathsala_creds(user_id: int):
    await db.delete_one({"_id": user_id})
