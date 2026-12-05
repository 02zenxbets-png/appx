import datetime
from config import MONGO_URL
from motor.motor_asyncio import AsyncIOMotorClient as MongoCli

mongo = MongoCli(MONGO_URL)
db = mongo.premium
db = db.premium_db


async def add_premium(user_id, expire_date):
    await db.update_one(
        {"_id": user_id},
        {"$set": {"expire_date": expire_date}},
        upsert=True,
    )


async def remove_premium(user_id):
    await db.delete_one({"_id": user_id})


async def check_premium(user_id):
    x = await db.find_one({"_id": user_id})
    return x


async def premium_users():
    id_list = []
    async for data in db.find():
        id_list.append(data["_id"])
    return id_list


async def set_uploader_bot(user_id: int, bot_username: str, days: int):
    """Store uploader bot username + expiry (days from now) for a premium user."""
    now = datetime.datetime.utcnow()
    expiry = now + datetime.timedelta(days=days)
    await db.update_one(
        {"_id": user_id},
        {
            "$set": {
                "uploader_bot": bot_username.lstrip("@").strip(),
                "bot_assigned_at": now,
                "bot_days": days,
                "bot_expiry": expiry,
                "bot_reminder_2d": False,
                "bot_reminder_1d": False,
            }
        },
        upsert=True,
    )


async def get_uploader_bot(user_id: int) -> dict:
    """Return dict with uploader_bot info, or {} if not set."""
    doc = await db.find_one({"_id": user_id})
    if not doc:
        return {}
    bot = doc.get("uploader_bot", "")
    if not bot:
        return {}
    return {
        "username": bot,
        "assigned_at": doc.get("bot_assigned_at"),
        "days": doc.get("bot_days", 0),
        "expiry": doc.get("bot_expiry"),
        "reminder_2d": doc.get("bot_reminder_2d", False),
        "reminder_1d": doc.get("bot_reminder_1d", False),
    }


async def get_all_bot_assignments():
    """Return all users who have an uploader bot assigned."""
    results = []
    async for doc in db.find({"uploader_bot": {"$exists": True, "$ne": ""}}):
        results.append(doc)
    return results


async def mark_bot_reminder(user_id: int, field: str):
    """Mark that a reminder has been sent (field: 'bot_reminder_2d' or 'bot_reminder_1d')."""
    await db.update_one({"_id": user_id}, {"$set": {field: True}})
