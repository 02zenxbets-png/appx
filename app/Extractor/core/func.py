import asyncio
from datetime import datetime
from pyrogram.errors import UserNotParticipant
from pyrogram.types import *
from pyrogram.enums import ChatMemberStatus
from config import CHANNEL_ID2, OWNER_ID
from Extractor.core import script
from Extractor.core.mongo.plans_db import premium_users


async def chk_user(query, user_id):
    user = await premium_users()
    if user_id in user:
        await query.answer("Premium User!!")
        return 0
    else:
        await query.answer("Sir, you don't have premium access!!", show_alert=True)
        return 1


async def get_seconds(time_string):
    def extract_value_and_unit(ts):
        value = ""
        unit = ""

        index = 0
        while index < len(ts) and ts[index].isdigit():
            value += ts[index]
            index += 1

        unit = ts[index:].lstrip()

        if value:
            value = int(value)

        return value, unit

    value, unit = extract_value_and_unit(time_string.lower())

    if unit == 's':
        return value
    elif unit == 'min':
        return value * 60
    elif unit == 'hour':
        return value * 3600
    elif unit == 'day':
        return value * 86400
    elif unit == 'month':
        return value * 86400 * 30
    elif unit == 'year':
        return value * 86400 * 365
    else:
        return 0


async def subscribe(app, message):
    try:
        update_channel = CHANNEL_ID2
        if not update_channel:
            return 0

        user_id = message.from_user.id if message.from_user else None
        if not user_id:
            return 0

        # Owner always bypasses force-subscribe
        if user_id == OWNER_ID:
            return 0

        try:
            user = await app.get_chat_member(update_channel, user_id)
            if user.status == ChatMemberStatus.BANNED:
                await message.reply_text("🚫 Sorry Sir, You are Banned. Contact My Support Group @DevsOops")
                return 1
            # User is a member, allow access
            return 0
        except UserNotParticipant:
            try:
                invite = await app.create_chat_invite_link(
                    chat_id=update_channel,
                    name=f"JoinRequest-{user_id}-{datetime.now().isoformat()}",
                    creates_join_request=True
                )
                link = invite.invite_link

                await message.reply_photo(
                    photo="https://telegra.ph/file/b7a933f423c153f866699.jpg",
                    caption=script.FORCE_MSG.format(message.from_user.mention),
                    reply_markup=InlineKeyboardMarkup([[
                        InlineKeyboardButton("🤖 ɴᴇᴇᴅ ᴀᴘᴘʀᴏᴠᴀʟ ᴛᴏ ᴊᴏɪɴ 🤖", url=link)
                    ]])
                )

            except Exception as e:
                print(f"Link generation failed: {e}")
                await message.reply_text(
                    "❗ Please join our updates channel to use the bot.\nJoin karo aur phir /start karo.",
                    reply_markup=InlineKeyboardMarkup([[
                        InlineKeyboardButton("🤖 ᴊᴏɪɴ ᴜᴘᴅᴀᴛᴇs ᴄʜᴀɴɴᴇʟ 🤖", url="https://t.me/UGBotx")
                    ]])
                )
            return 1

        except Exception as e:
            print(f"Subscribe error inner: {e}")
            import traceback
            traceback.print_exc()
            return 0

    except Exception as e:
        print(f"Subscribe error outer: {e}")
        import traceback
        traceback.print_exc()
        return 0
