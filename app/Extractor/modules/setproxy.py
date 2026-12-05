"""
/setproxy — owner-only. Lets the owner set/update/remove a proxy URL for a
given app straight from Telegram, without touching env vars or redeploying.

Currently supports:
  • CW  — CW Pro (CareerWill) extractor, which needs a proxy because
    elearn.crwilladmin.com blanket-blocks Heroku's IP ranges.

Add more entries to PROXY_APPS as other extractors need their own proxy.
"""

from pyrogram import filters
from pyrogram.enums import ParseMode
from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Message

from config import OWNER_ID
from Extractor import app
from Extractor.core.mongo.proxydb import get_proxy, set_proxy

try:
    from pyromod.exceptions import ListenerTimeout
except ImportError:
    try:
        from pyromod.listen import ListenerTimeout
    except ImportError:
        class ListenerTimeout(Exception):
            pass

# key -> display label. Key is what's stored in the DB / used in callback_data.
PROXY_APPS = {
    "CW": "CW Pro",
}

_VALID_SCHEMES = ("http://", "https://", "socks4://", "socks5://")


@app.on_message(filters.command("setproxy") & filters.user(OWNER_ID))
async def setproxy_cmd(_, message: Message):
    buttons = [
        [InlineKeyboardButton(label, callback_data=f"setproxy_{key}")]
        for key, label in PROXY_APPS.items()
    ]
    await message.reply_text(
        "🌐 <b>Set Proxy</b>\n\nKis app ke liye proxy set/update karna hai?",
        reply_markup=InlineKeyboardMarkup(buttons),
        parse_mode=ParseMode.HTML,
    )


@app.on_callback_query(filters.regex(r"^setproxy_(\w+)$") & filters.user(OWNER_ID))
async def setproxy_pick(client, cq):
    key = cq.matches[0].group(1)
    label = PROXY_APPS.get(key, key)
    await cq.answer()

    current = await get_proxy(key)
    current_line = f"\n\n<b>Current:</b> <code>{current}</code>" if current else "\n\n<b>Current:</b> not set"

    prompt = await cq.message.edit_text(
        f"🌐 <b>{label} Proxy</b>\n\n"
        f"Send the proxy URL, e.g. <code>http://user:pass@host:port</code>."
        f"{current_line}\n\nSend <code>none</code> to remove it.",
        parse_mode=ParseMode.HTML,
    )

    try:
        inp: Message = await client.listen(cq.message.chat.id, timeout=300)
        raw = (inp.text or "").strip()
        await inp.delete(True)
    except ListenerTimeout:
        await prompt.edit_text("⏰ Timeout! /setproxy phir se try karo.", parse_mode=ParseMode.HTML)
        return

    if raw.lower() == "none":
        await set_proxy(key, "")
        await prompt.edit_text(f"✅ {label} ka proxy hata diya gaya.", parse_mode=ParseMode.HTML)
        return

    if not raw.lower().startswith(_VALID_SCHEMES):
        await prompt.edit_text(
            "❌ Invalid proxy URL. Format: <code>http://user:pass@host:port</code>\n\n"
            "/setproxy phir se try karo.",
            parse_mode=ParseMode.HTML,
        )
        return

    await set_proxy(key, raw)
    await prompt.edit_text(f"✅ {label} ke liye proxy save ho gaya.", parse_mode=ParseMode.HTML)
