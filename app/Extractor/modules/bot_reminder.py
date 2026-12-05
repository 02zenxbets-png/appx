import asyncio
import datetime
from Extractor import app
from Extractor.core.mongo.plans_db import get_all_bot_assignments, mark_bot_reminder
from pyrogram.enums import ParseMode

REMINDER_MSG = (
    "⚠️ <b>Your Plan Will Expire Soon...</b>\n\n"
    "Contact Owner For Plan Renew.\n\n"
    "Thanks For Using Our Service...."
)


async def check_bot_expiry_reminders():
    """Check all users with bot assignments and send reminders at 2d and 1d left."""
    docs = await get_all_bot_assignments()
    now  = datetime.datetime.utcnow()

    for doc in docs:
        uid      = doc["_id"]
        bot_exp  = doc.get("bot_expiry")
        if not bot_exp:
            continue

        days_left = (bot_exp - now).days

        # 2-day reminder
        if days_left == 2 and not doc.get("bot_reminder_2d", False):
            try:
                await app.send_message(uid, REMINDER_MSG, parse_mode=ParseMode.HTML)
                await mark_bot_reminder(uid, "bot_reminder_2d")
            except Exception:
                pass

        # 1-day reminder
        elif days_left <= 1 and days_left >= 0 and not doc.get("bot_reminder_1d", False):
            try:
                await app.send_message(uid, REMINDER_MSG, parse_mode=ParseMode.HTML)
                await mark_bot_reminder(uid, "bot_reminder_1d")
            except Exception:
                pass


async def reminder_loop():
    """Run every 6 hours to check expiry reminders."""
    await asyncio.sleep(30)  # Wait for bot to fully start
    while True:
        try:
            await check_bot_expiry_reminders()
        except Exception:
            pass
        await asyncio.sleep(6 * 3600)  # Check every 6 hours


async def start_reminder_scheduler():
    asyncio.get_event_loop().create_task(reminder_loop())
