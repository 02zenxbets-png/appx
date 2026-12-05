from datetime import timedelta
import logging
import pytz
import datetime, time
from Extractor import app
from config import  PREMIUM_LOGS, OWNER_ID
from Extractor.core.func import get_seconds
from Extractor.core.mongo import plans_db
from Extractor.core.mongo.plans_db import set_uploader_bot, get_uploader_bot
from pyrogram import filters 
from pyrogram.enums import ParseMode
from pyrogram.errors import RPCError
from pyrogram.errors.exceptions.bad_request_400 import MessageTooLong
from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton


logger = logging.getLogger(__name__)


def owner_only(func):
    async def wrapper(client, message):
        if message.from_user.id != OWNER_ID:
            await message.reply_text("⚠️ <b>You are not authorised to use this command.</b>", parse_mode=ParseMode.HTML)
            return
        return await func(client, message)
    wrapper.__name__ = func.__name__
    return wrapper


@app.on_message(filters.command(["remove", "remove_premium"]))
@owner_only
async def remove_premium(client, message):
    if len(message.command) == 2:
        user_id = int(message.command[1])  
        user = await client.get_users(user_id)
        data = await plans_db.check_premium(user_id)  
        
        if data and data.get("_id"):
            await plans_db.remove_premium(user_id)
            await message.reply_text("ᴜꜱᴇʀ ʀᴇᴍᴏᴠᴇᴅ ꜱᴜᴄᴄᴇꜱꜱꜰᴜʟʟʏ !")
            await client.send_message(
                chat_id=user_id,
                text=f"<b>ʜᴇʏ {user.mention},\n\nʏᴏᴜʀ ᴘʀᴇᴍɪᴜᴍ ᴀᴄᴄᴇss ʜᴀs ʙᴇᴇɴ ʀᴇᴍᴏᴠᴇᴅ.\nᴛʜᴀɴᴋ ʏᴏᴜ ꜰᴏʀ ᴜsɪɴɢ ᴏᴜʀ sᴇʀᴠɪᴄᴇ 😊.</b>"
            )
        else:
            await message.reply_text("ᴜɴᴀʙʟᴇ ᴛᴏ ʀᴇᴍᴏᴠᴇ ᴜꜱᴇᴅ !\nᴀʀᴇ ʏᴏᴜ ꜱᴜʀᴇ, ɪᴛ ᴡᴀꜱ ᴀ ᴘʀᴇᴍɪᴜᴍ ᴜꜱᴇʀ ɪᴅ ?")
    else:
        await message.reply_text("ᴜꜱᴀɢᴇ : /remove <code>user_id</code>", parse_mode=ParseMode.HTML)



@app.on_message(filters.command(["plan", "myplan"]))
async def myplan(client, message):
    user_id = message.from_user.id
    first_name = message.from_user.first_name or "User"
    ist = pytz.timezone("Asia/Kolkata")

    data = await plans_db.check_premium(user_id)
    is_premium = bool(data and data.get("expire_date"))

    if is_premium:
        expiry = data["expire_date"].astimezone(ist)
        now_ist = datetime.datetime.now(ist)
        if expiry <= now_ist:
            is_premium = False

    if is_premium:
        expiry = data["expire_date"].astimezone(ist)
        validity_str = expiry.strftime("%d-%m-%Y %I:%M %p")
        level = 1
    else:
        validity_str = "No Active Plan"
        level = 0

    uploader_bot = await get_uploader_bot(user_id)
    if uploader_bot:
        uname   = uploader_bot["username"]
        expiry  = uploader_bot.get("expiry")
        bot_line = f"\n\n🤖 <b>Uploader Bot :</b> @{uname}"
    else:
        bot_line = "\n\n🤖 <b>Uploader Bot :</b> Not Assigned"

    text = (
        f"👤 <b>User:</b> {first_name}\n\n"
        f"🆔 <b>User ID:</b> <code>{user_id}</code>\n\n"
        f"💠 <b>Status:</b> Level - {level}\n\n"
        f"🔥 <b>Validity:</b> {validity_str}"
        f"{bot_line}"
    )
    await message.reply_text(text, parse_mode=ParseMode.HTML)
        


@app.on_message(filters.command("chk_premium"))
async def get_premium(client, message):
    if len(message.command) == 2:
        user_id = int(message.command[1])
        user = await client.get_users(user_id)
        data = await plans_db.check_premium(user_id)  
        if data and data.get("expire_date"):
            expiry = data.get("expire_date") 
            expiry_ist = expiry.astimezone(pytz.timezone("Asia/Kolkata"))
            expiry_str_in_ist = expiry.astimezone(pytz.timezone("Asia/Kolkata")).strftime("%d-%m-%Y\n⏱️ ᴇxᴘɪʀʏ ᴛɪᴍᴇ : %I:%M:%S %p")            
            
            current_time = datetime.datetime.now(pytz.timezone("Asia/Kolkata"))
            time_left = expiry_ist - current_time
            
            
            days = time_left.days
            hours, remainder = divmod(time_left.seconds, 3600)
            minutes, seconds = divmod(remainder, 60)
            
            
            time_left_str = f"{days} days, {hours} hours, {minutes} minutes"
            await message.reply_text(f"⚜️ ᴘʀᴇᴍɪᴜᴍ ᴜꜱᴇʀ ᴅᴀᴛᴀ :\n\n👤 ᴜꜱᴇʀ : {user.mention}\n⚡ ᴜꜱᴇʀ ɪᴅ : <code>{user_id}</code>\n⏰ ᴛɪᴍᴇ ʟᴇꜰᴛ : {time_left_str}\n⌛️ ᴇxᴘɪʀʏ ᴅᴀᴛᴇ : {expiry_str_in_ist}")
        else:
            await message.reply_text("ɴᴏ ᴀɴʏ ᴘʀᴇᴍɪᴜᴍ ᴅᴀᴛᴀ ᴏꜰ ᴛʜᴇ ᴡᴀꜱ ꜰᴏᴜɴᴅ ɪɴ ᴅᴀᴛᴀʙᴀꜱᴇ !")
    else:
        await message.reply_text("ᴜꜱᴀɢᴇ : /chk_premium user_id")


async def _do_add_premium(client, message, user_id, days):
    time_zone = datetime.datetime.now(pytz.timezone("Asia/Kolkata"))
    current_time = time_zone.strftime("%d-%m-%Y\n⏱️ ᴊᴏɪɴɪɴɢ ᴛɪᴍᴇ : %I:%M:%S %p")
    user = await client.get_users(user_id)
    seconds = days * 86400
    expiry_time = datetime.datetime.now() + datetime.timedelta(seconds=seconds)
    await plans_db.add_premium(user_id, expiry_time)
    data = await plans_db.check_premium(user_id)
    expiry = data.get("expire_date")
    expiry_str_in_ist = expiry.astimezone(pytz.timezone("Asia/Kolkata")).strftime("%d-%m-%Y\n⏱️ ᴇxᴘɪʀʏ ᴛɪᴍᴇ : %I:%M:%S %p")
    time_label = f"{days} day{'s' if days != 1 else ''}"
    await message.reply_text(
        f"ᴘʀᴇᴍɪᴜᴍ ᴀᴅᴅᴇᴅ ꜱᴜᴄᴄᴇꜱꜱꜰᴜʟʟʏ ✅\n\n"
        f"👤 ᴜꜱᴇʀ : {user.mention}\n"
        f"⚡ ᴜꜱᴇʀ ɪᴅ : <code>{user_id}</code>\n"
        f"⏰ ᴘʀᴇᴍɪᴜᴍ ᴀᴄᴄᴇꜱꜱ : <code>{time_label}</code>\n\n"
        f"⏳ ᴊᴏɪɴɪɴɢ ᴅᴀᴛᴇ : {current_time}\n\n"
        f"⌛️ ᴇxᴘɪʀʏ ᴅᴀᴛᴇ : {expiry_str_in_ist}",
        disable_web_page_preview=True
    )
    notification_sent = True
    try:
        await client.send_message(
            chat_id=user_id,
            text=(
                f"👋 ʜᴇʏ {user.mention},\n"
                "ʏᴏᴜʀ ᴘʀᴇᴍɪᴜᴍ ᴀᴄᴄᴇss ɪs ᴀᴄᴛɪᴠᴇ ɴᴏᴡ.\n"
                "ᴛʜᴀɴᴋ ʏᴏᴜ ꜰᴏʀ ᴜsɪɴɢ ᴏᴜʀ sᴇʀᴠɪᴄᴇ! ✨🎉\n\n"
                f"⏰ ᴘʀᴇᴍɪᴜᴍ ᴀᴄᴄᴇꜱꜱ : <code>{time_label}</code>\n"
                f"⏳ ᴊᴏɪɴɪɴɢ ᴅᴀᴛᴇ : {current_time}\n\n"
                f"⌛️ ᴇxᴘɪʀʏ ᴅᴀᴛᴇ : {expiry_str_in_ist}"
            ),
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True
        )
    except RPCError:
        notification_sent = False
        logger.exception("Could not notify user %s about premium activation", user_id)
    await message.reply_text(
        "📩 User ko premium confirmation message bhej diya."
        if notification_sent
        else "⚠️ Premium database mein add ho gaya, lekin user ko DM nahi ja saka. "
        "User se bot par /start karne ko kahen."
    )
    await client.send_message(
        PREMIUM_LOGS,
        text=f"#Added_Premium\n\n👤 ᴜꜱᴇʀ : {user.mention}\n⚡ ᴜꜱᴇʀ ɪᴅ : <code>{user_id}</code>\n⏰ ᴘʀᴇᴍɪᴜᴍ ᴀᴄᴄᴇꜱꜱ : <code>{time_label}</code>\n\n⏳ ᴊᴏɪɴɪɴɢ ᴅᴀᴛᴇ : {current_time}\n\n⌛️ ᴇxᴘɪʀʏ ᴅᴀᴛᴇ : {expiry_str_in_ist}",
        disable_web_page_preview=True
    )


@app.on_message(filters.command(["add", "add_premium"]))
@owner_only
async def give_premium_cmd_handler(client, message):
    cmd = message.command[0]
    # /add userid days  (simple)
    if cmd == "add" and len(message.command) == 3:
        try:
            user_id = int(message.command[1])
            days = int(message.command[2])
        except ValueError:
            await message.reply_text("ᴜꜱᴀɢᴇ : /add <code>user_id</code> <code>days</code>", parse_mode=ParseMode.HTML)
            return
        if days <= 0:
            await message.reply_text("Days must be a positive number.")
            return
        await _do_add_premium(client, message, user_id, days)
    # /add_premium userid time_value time_unit  (legacy)
    elif cmd == "add_premium" and len(message.command) == 4:
        try:
            user_id = int(message.command[1])
        except ValueError:
            await message.reply_text("Invalid user_id.")
            return
        time_str = message.command[2] + " " + message.command[3]
        seconds = await get_seconds(time_str)
        if seconds <= 0:
            await message.reply_text("Invalid time format. Use: 1 day / 1 hour / 1 min / 1 month / 1 year")
            return
        days = max(1, seconds // 86400)
        await _do_add_premium(client, message, user_id, days)
    else:
        await message.reply_text(
            "ᴜꜱᴀɢᴇ :\n"
            "• /add <code>user_id</code> <code>days</code>\n"
            "• /add_premium <code>user_id</code> <code>time</code> <code>unit</code>",
            parse_mode=ParseMode.HTML
        )



@app.on_message(filters.command(["listpremium", "premium_users"]) & filters.user(OWNER_ID))
async def list_premium(client, message):
    ist = pytz.timezone("Asia/Kolkata")
    aa = await message.reply_text("🔍 <b>Fetching premium users…</b>")

    user_ids = await plans_db.premium_users()
    if not user_ids:
        await aa.edit_text("📭 <b>No premium users found.</b>")
        return

    now_ist = datetime.datetime.now(ist)
    lines = []
    active = 0
    expired = 0

    for idx, uid in enumerate(user_ids, 1):
        data = await plans_db.check_premium(uid)
        if not data or not data.get("expire_date"):
            continue
        expiry = data["expire_date"].astimezone(ist)
        expiry_str = expiry.strftime("%d-%m-%Y %I:%M %p")
        is_expired = expiry <= now_ist

        try:
            user = await client.get_users(uid)
            name = user.first_name or "Unknown"
        except Exception:
            name = "Unknown"

        status = "❌ Expired" if is_expired else "✅ Active"
        if is_expired:
            expired += 1
        else:
            active += 1

        lines.append(
            f"{idx}. 👤 <b>{name}</b>\n"
            f"   🆔 <code>{uid}</code>\n"
            f"   🔥 Validity: {expiry_str}\n"
            f"   💠 {status}"
        )

    header = (
        f"⚜️ <b>Premium Users List</b>\n"
        f"━━━━━━━━━━━━━━━━━\n"
        f"✅ Active: <b>{active}</b>  |  ❌ Expired: <b>{expired}</b>\n"
        f"━━━━━━━━━━━━━━━━━\n\n"
    )
    full_text = header + "\n\n".join(lines)

    try:
        await aa.edit_text(full_text)
    except MessageTooLong:
        fname = "premium_users.txt"
        plain = full_text.replace("<b>", "").replace("</b>", "").replace("<code>", "").replace("</code>", "")
        with open(fname, "w", encoding="utf-8") as f:
            f.write(plain)
        await aa.delete()
        await message.reply_document(fname, caption="⚜️ Premium Users List")


# ─── /users — interactive premium user manager ─────────────────────────────────

async def _build_users_page(client, page: int = 0, per_page: int = 5):
    """
    Returns (text, InlineKeyboardMarkup, total_pages).
    Each user gets a [🗑 Remove] button.
    Navigation [◀ Prev] [Page x/y] [Next ▶] row at the bottom.
    """
    ist      = pytz.timezone("Asia/Kolkata")
    now_ist  = datetime.datetime.now(ist)
    user_ids = await plans_db.premium_users()

    if not user_ids:
        return "📭 <b>Koi premium user nahi mila.</b>", None, 0

    # Build full list with expiry info
    entries = []
    active_count  = 0
    expired_count = 0
    for uid in user_ids:
        data = await plans_db.check_premium(uid)
        if not data or not data.get("expire_date"):
            continue
        expiry     = data["expire_date"].astimezone(ist)
        is_expired = expiry <= now_ist
        try:
            user = await client.get_users(uid)
            name = (user.first_name or "")[:20]
        except Exception:
            name = "Unknown"
        entries.append({
            "uid": uid, "name": name,
            "expiry": expiry, "is_expired": is_expired,
        })
        if is_expired:
            expired_count += 1
        else:
            active_count += 1

    if not entries:
        return "📭 <b>Koi premium user nahi mila.</b>", None, 0

    total_pages = max(1, (len(entries) + per_page - 1) // per_page)
    page        = max(0, min(page, total_pages - 1))
    slice_      = entries[page * per_page: (page + 1) * per_page]

    lines = [
        f"⚜️ <b>Premium Users</b>  [{len(entries)} total]\n"
        f"✅ Active: <b>{active_count}</b>  |  ❌ Expired: <b>{expired_count}</b>\n"
        f"━━━━━━━━━━━━━━━━━"
    ]
    kb_rows = []

    for i, e in enumerate(slice_, page * per_page + 1):
        uid        = e["uid"]
        name       = e["name"]
        expiry_str = e["expiry"].strftime("%d %b %Y")
        status     = "❌" if e["is_expired"] else "✅"
        bot_info   = await get_uploader_bot(uid)
        if bot_info:
            b_uname = bot_info["username"]
            b_exp   = bot_info.get("expiry")
            if b_exp:
                now_utc   = datetime.datetime.utcnow()
                b_left    = max((b_exp - now_utc).days, 0)
                bot_label = f"@{b_uname} ({b_left}d left)"
            else:
                bot_label = f"@{b_uname}"
        else:
            bot_label = "Not Set"
        lines.append(
            f"\n{i}. {status} <b>{name}</b>\n"
            f"   🆔 <code>{uid}</code>\n"
            f"   📅 Expiry: {expiry_str}\n"
            f"   🤖 Bot: {bot_label}"
        )
        kb_rows.append([
            InlineKeyboardButton(
                f"🤖 Set Bot",
                callback_data=f"usr_setbot:{uid}:{page}",
            ),
            InlineKeyboardButton(
                f"🗑 Remove",
                callback_data=f"usr_del:{uid}:{page}",
            ),
        ])

    # Navigation row
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton("◀ Prev", callback_data=f"usr_page:{page-1}"))
    nav.append(InlineKeyboardButton(f"{page+1}/{total_pages}", callback_data="usr_noop"))
    if page < total_pages - 1:
        nav.append(InlineKeyboardButton("Next ▶", callback_data=f"usr_page:{page+1}"))
    if nav:
        kb_rows.append(nav)

    kb = InlineKeyboardMarkup(kb_rows) if kb_rows else None
    return "\n".join(lines), kb, total_pages


@app.on_message(filters.command("users") & filters.user(OWNER_ID))
async def cmd_users(client, message):
    wait = await message.reply_text("⏳ Users fetch ho rahe hain…", parse_mode=ParseMode.HTML)
    text, kb, _ = await _build_users_page(client, page=0)
    await wait.delete()
    await message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)


@app.on_callback_query(filters.regex(r"^usr_page:(\d+)$") & filters.user(OWNER_ID))
async def cb_users_page(client, callback_query):
    page = int(callback_query.data.split(":")[1])
    text, kb, _ = await _build_users_page(client, page=page)
    try:
        await callback_query.message.edit_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
    except Exception:
        pass
    await callback_query.answer()


@app.on_callback_query(filters.regex(r"^usr_noop$") & filters.user(OWNER_ID))
async def cb_users_noop(client, callback_query):
    await callback_query.answer()


@app.on_callback_query(filters.regex(r"^usr_del:(\d+):(\d+)$") & filters.user(OWNER_ID))
async def cb_users_remove(client, callback_query):
    parts   = callback_query.data.split(":")
    uid     = int(parts[1])
    page    = int(parts[2])

    await plans_db.remove_premium(uid)

    # Try to get name for confirmation
    try:
        user = await client.get_users(uid)
        name = user.first_name or str(uid)
    except Exception:
        name = str(uid)

    await callback_query.answer(f"✅ {name} ka premium remove ho gaya!", show_alert=True)

    # Refresh the page (stay on same page, or go back one if it's now empty)
    text, kb, total = await _build_users_page(client, page=page)
    try:
        await callback_query.message.edit_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
    except Exception:
        pass


@app.on_callback_query(filters.regex(r"^usr_setbot:(\d+):(\d+)$") & filters.user(OWNER_ID))
async def cb_set_bot(client, callback_query):
    parts = callback_query.data.split(":")
    uid   = int(parts[1])
    page  = int(parts[2])

    try:
        user = await client.get_users(uid)
        name = user.first_name or str(uid)
    except Exception:
        name = str(uid)

    await callback_query.answer()

    ask = await callback_query.message.reply_text(
        f"🤖 <b>Set Uploader Bot</b>\n\n"
        f"👤 User: <b>{name}</b>  (<code>{uid}</code>)\n\n"
        f"Format: <code>@BotUsername Days</code>\n"
        f"Example: <code>@myuploaderbot 30</code>",
        parse_mode=ParseMode.HTML,
    )

    try:
        from pyromod.exceptions import ListenerTimeout
    except ImportError:
        try:
            from pyromod.listen import ListenerTimeout
        except ImportError:
            class ListenerTimeout(Exception):
                pass

    try:
        bot_msg = await client.listen(callback_query.message.chat.id, timeout=120)
    except ListenerTimeout:
        await ask.delete()
        await callback_query.message.reply_text("⏰ Timeout. Dobara try karo.")
        return

    raw = (bot_msg.text or "").strip()
    await bot_msg.delete()
    await ask.delete()

    # Parse: "@botname 30" or "botname 30"
    parts_input = raw.split()
    if len(parts_input) < 2:
        await callback_query.message.reply_text(
            "❌ Galat format!\nSahi format: <code>@myuploaderbot 30</code>",
            parse_mode=ParseMode.HTML,
        )
        return

    bot_username = parts_input[0].lstrip("@")
    try:
        days = int(parts_input[1])
        if days <= 0:
            raise ValueError
    except ValueError:
        await callback_query.message.reply_text("❌ Days valid number hona chahiye (e.g. 30).")
        return

    await set_uploader_bot(uid, bot_username, days)

    # Notify the premium user
    import datetime as _dt
    expiry_date = (_dt.datetime.utcnow() + _dt.timedelta(days=days)).strftime("%d-%m-%Y")
    try:
        await client.send_message(
            uid,
            f"🤖 <b>Your New Uploader Bot Ready To Use :</b> @{bot_username}\n\n"
            f"📅 <b>Valid Till :</b> {expiry_date} ({days} days)",
            parse_mode=ParseMode.HTML,
        )
    except Exception:
        pass

    await callback_query.message.reply_text(
        f"✅ <b>Bot set ho gaya!</b>\n\n"
        f"👤 User: <b>{name}</b>\n"
        f"🤖 Bot: @{bot_username}\n"
        f"📅 Days: {days} (Valid till {expiry_date})\n\n"
        f"<i>User ko notification bhi bhej diya.</i>",
        parse_mode=ParseMode.HTML,
    )

    # Refresh the users list
    text, kb, _ = await _build_users_page(client, page=page)
    try:
        await callback_query.message.edit_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
    except Exception:
        pass
