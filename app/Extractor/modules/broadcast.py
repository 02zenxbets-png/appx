import asyncio
from pyrogram import filters
from pyrogram.errors import FloodWait, InputUserDeactivated, UserIsBlocked, PeerIdInvalid
from config import OWNER_ID
from Extractor import app
from Extractor.core.mongo.usersdb import get_users


# ---------------------------------------------------------------- #

async def send_msg(user_id, message):
    try:
        await message.copy(chat_id=user_id)
        return 200, None
    except FloodWait as e:
        await asyncio.sleep(e.x)
        return await send_msg(user_id, message)
    except InputUserDeactivated:
        return 400, f"{user_id} : deactivated\n"
    except UserIsBlocked:
        return 400, f"{user_id} : blocked the bot\n"
    except PeerIdInvalid:
        return 400, f"{user_id} : user id invalid\n"
    except Exception as e:
        return 500, f"{user_id} : {str(e)}\n"


async def _run_broadcast(client, status_msg, all_users, send_fn):
    if not all_users:
        await status_msg.edit_text("❌ No users found in database!")
        return

    done = 0
    failed = 0
    failed_details = ""

    for user_id in all_users:
        try:
            await send_fn(user_id)
            done += 1
        except FloodWait as e:
            await asyncio.sleep(e.x)
            try:
                await send_fn(user_id)
                done += 1
            except Exception as ex:
                failed += 1
                failed_details += f"{user_id} : {ex}\n"
        except (InputUserDeactivated, UserIsBlocked, PeerIdInvalid) as e:
            failed += 1
            failed_details += f"{user_id} : {type(e).__name__}\n"
        except Exception as e:
            failed += 1
            failed_details += f"{user_id} : {e}\n"
        await asyncio.sleep(0.05)

    text = (
        "📊 <b>Broadcast Completed</b>\n\n"
        f"✅ Sent: <code>{done}</code> users\n"
        f"❌ Failed: <code>{failed}</code> users"
    )
    if failed_details:
        text += f"\n\n<b>Failures:</b>\n<code>{failed_details[:800]}</code>"

    await status_msg.edit_text(text)


# ───────────────── /bcast  (inline text, owner only) ───────────────── #

@app.on_message(filters.command("bcast") & filters.user(OWNER_ID))
async def bcast_inline(client, message):
    text = message.text.split(None, 1)
    if len(text) < 2 or not text[1].strip():
        await message.reply_text(
            "❌ <b>Usage:</b> <code>/bcast Your message here</code>\n\n"
            "The message will be sent as plain text to all users."
        )
        return

    broadcast_text = text[1].strip()
    all_users = await get_users()
    total = len(all_users) if all_users else 0

    status_msg = await message.reply_text(
        f"🔄 <b>Broadcasting to {total} users…</b>\n\nPlease wait."
    )

    done = 0
    failed = 0
    failed_details = ""

    for user_id in (all_users or []):
        try:
            await client.send_message(chat_id=user_id, text=broadcast_text)
            done += 1
        except FloodWait as e:
            await asyncio.sleep(e.x)
            try:
                await client.send_message(chat_id=user_id, text=broadcast_text)
                done += 1
            except Exception as ex:
                failed += 1
                failed_details += f"{user_id} : {ex}\n"
        except (InputUserDeactivated, UserIsBlocked, PeerIdInvalid) as e:
            failed += 1
            failed_details += f"{user_id} : {type(e).__name__}\n"
        except Exception as e:
            failed += 1
            failed_details += f"{user_id} : {e}\n"
        await asyncio.sleep(0.05)

    result = (
        "📊 <b>Broadcast Completed</b>\n\n"
        f"✅ Sent: <code>{done}</code> users\n"
        f"❌ Failed: <code>{failed}</code> users"
    )
    if failed_details:
        result += f"\n\n<b>Failures:</b>\n<code>{failed_details[:800]}</code>"

    await status_msg.edit_text(result)


# ───────────────── /broadcast  (reply to msg, owner only) ───────────────── #

@app.on_message(filters.command("broadcast") & filters.user(OWNER_ID))
async def broadcast(_, message):
    if not message.reply_to_message:
        await message.reply_text(
            "❌ <b>Usage:</b> Reply to any message and send <code>/broadcast</code>\n\n"
            "Or use <code>/bcast Your text here</code> to send inline text."
        )
        return

    all_users = await get_users()
    total = len(all_users) if all_users else 0

    status_msg = await message.reply_text(
        f"🔄 <b>Broadcasting to {total} users…</b>\n\nPlease wait."
    )

    await _run_broadcast(
        client=_,
        status_msg=status_msg,
        all_users=all_users or [],
        send_fn=lambda uid: message.reply_to_message.copy(chat_id=uid),
    )


# ───────────────── /forward  (forward reply, owner only) ───────────────── #

@app.on_message(filters.command("forward") & filters.user(OWNER_ID))
async def forward_broadcast(_, message):
    if not message.reply_to_message:
        await message.reply_text(
            "❌ <b>Usage:</b> Reply to a message and send <code>/forward</code>"
        )
        return

    all_users = await get_users()
    total = len(all_users) if all_users else 0

    status_msg = await message.reply_text(
        f"🔄 <b>Forwarding to {total} users…</b>\n\nPlease wait."
    )

    await _run_broadcast(
        client=_,
        status_msg=status_msg,
        all_users=all_users or [],
        send_fn=lambda uid: message.reply_to_message.forward(uid),
    )
