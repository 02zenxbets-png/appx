"""
/token — Owner-only command to view, edit and delete all saved without-login tokens.

Platforms covered:
  • DAMS Delhi   (jwt_token)
  • IFAS Pro     (token)
  • Saarthi IAS  (access_token)
  • TaiyariKarlo (id_token)

Usage:
  /token          — List all saved tokens across all platforms
    /token add <app> <user_id> <token> — Add or replace a token for any user
    /token add studyiqwl <token> — Save the owner StudyIQ WL token
  Inline buttons: [✏️ Edit] [🗑 Delete] per entry

Edit flow:
  Owner clicks ✏️ Edit → bot asks for new token → owner pastes → saved

Delete flow:
  Owner clicks 🗑 Delete → deleted immediately

Callback data format:
  tok_del:<platform>:<user_id>
  tok_edit:<platform>:<user_id>
"""

import logging

from pyrogram import filters
from pyrogram.enums import ParseMode
from pyrogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from Extractor import app
from config import OWNER_ID
from Extractor.core.mongo.dams_db import (
    list_all_dams_tokens, delete_dams_token, save_dams_token, update_dams_token,
)
from Extractor.core.mongo.ifas_db import (
    list_all_ifas_tokens, delete_ifas_token, save_ifas_token, update_ifas_token,
)
from Extractor.core.mongo.sarrthi_db import (
    list_all_sarrthi_tokens, delete_sarrthi_token, save_sarrthi_token, update_sarrthi_token,
)
from Extractor.core.mongo.taiyarikarlo_db import (
    list_all_tk_tokens, delete_tk_token, save_tk_token, update_tk_token,
)
from Extractor.core.mongo.studyiq_db import (
    list_all_studyiq_tokens, delete_studyiq_token, save_studyiq_token, update_studyiq_token,
)
from Extractor.core.mongo.chandra_db import (
    list_all_chandra_creds, delete_chandra_creds, save_chandra_creds, update_chandra_creds,
)

try:
    from pyromod.exceptions import ListenerTimeout
except ImportError:
    try:
        from pyromod.listen import ListenerTimeout
    except ImportError:
        class ListenerTimeout(Exception):
            pass

log = logging.getLogger(__name__)

# ── Platform config ─────────────────────────────────────────────────────────────

PLATFORMS = {
    "dams":    {"label": "🏥 DAMS Delhi",       "token_field": "jwt_token"},
    "ifas":    {"label": "📘 IFAS Pro",         "token_field": "token"},
    "sarrthi": {"label": "🏛️ Saarthi IAS",     "token_field": "access_token"},
    "tk":      {"label": "📗 TaiyariKarlo",     "token_field": "id_token"},
    "studyiq": {"label": "🧠 StudyIQ",          "token_field": "token"},
    "chandra": {"label": "🎓 Chandra Academy",  "token_field": "phone"},
}


def _snip(token: str, n: int = 20) -> str:
    """Return first n + … + last 6 chars of token."""
    if not token or len(token) <= n + 6:
        return token or "—"
    return f"{token[:n]}…{token[-6:]}"


async def _fetch_all() -> dict:
    """Returns {platform: [doc, ...]} for all platforms."""
    dams    = await list_all_dams_tokens()
    ifas    = await list_all_ifas_tokens()
    sarrthi = await list_all_sarrthi_tokens()
    tk      = await list_all_tk_tokens()
    studyiq = await list_all_studyiq_tokens()
    chandra = await list_all_chandra_creds()
    return {"dams": dams, "ifas": ifas, "sarrthi": sarrthi, "tk": tk,
            "studyiq": studyiq, "chandra": chandra}


def _build_platform_block(platform: str, docs: list):
    """
    Build (text_lines, keyboard_rows) for one platform.
    Returns (list[str], list[list[InlineKeyboardButton]])
    """
    cfg = PLATFORMS[platform]
    lines = [f"\n{cfg['label']} — {len(docs)} token(s)"]
    rows  = []

    if not docs:
        lines.append("  (koi token nahi)")
        return lines, rows

    for doc in docs:
        uid       = doc["user_id"]
        tok_field = cfg["token_field"]
        tok_val   = doc.get(tok_field, "")
        lines.append(f"  👤 User: <code>{uid}</code>  |  {_snip(tok_val)}")
        rows.append([
            InlineKeyboardButton(
                f"✏️ Edit ({uid})",
                callback_data=f"tok_edit:{platform}:{uid}",
            ),
            InlineKeyboardButton(
                f"🗑 Delete ({uid})",
                callback_data=f"tok_del:{platform}:{uid}",
            ),
        ])

    return lines, rows


# ── /token command ──────────────────────────────────────────────────────────────

async def _add_token(platform: str, user_id: int, value: str):
    """Create or replace credentials for a user in the selected platform."""
    if platform == "dams":
        await save_dams_token(user_id, value, "")
    elif platform == "ifas":
        await save_ifas_token(user_id, value)
    elif platform == "sarrthi":
        await save_sarrthi_token(user_id, value, "")
    elif platform == "tk":
        await save_tk_token(user_id, value, "", "")
    elif platform == "studyiq":
        await save_studyiq_token(user_id, value)
    elif platform == "chandra":
        if "*" not in value:
            raise ValueError("Chandra ke liye Number*Password format chahiye")
        phone, _, password = value.partition("*")
        if not phone.strip() or not password.strip():
            raise ValueError("Chandra ke liye Number*Password format chahiye")
        await save_chandra_creds(user_id, phone.strip(), password.strip())
    else:
        raise ValueError("Unknown app")


async def _handle_add_command(message: Message) -> bool:
    """Handle /token add <app> <user_id> <token>; return whether it was handled."""
    parts = (message.text or "").split(maxsplit=3)
    if len(parts) == 1 or parts[1].lower() != "add":
        return False

    # StudyIQ WL has a single owner token, so it can be added without exposing
    # the owner Telegram ID in the command.
    if len(parts) == 4 and parts[2].lower() == "studyiqwl":
        owner_token = parts[3].strip()
        if not owner_token:
            await message.reply_text("❌ StudyIQ token empty nahi ho sakta.")
            return True
        try:
            await _add_token("studyiq", OWNER_ID, owner_token)
            await message.reply_text(
                "✅ StudyIQ WL owner token save ho gaya.",
                parse_mode=ParseMode.HTML,
            )
        except Exception as exc:
            log.error(f"[TOKEN_MGR] StudyIQ owner token add error: {exc}")
            await message.reply_text(f"❌ Token save failed: {exc}")
        return True

    if len(parts) < 4:
        await message.reply_text(
            "Usage: <code>/token add &lt;app&gt; &lt;user_id&gt; &lt;token&gt;</code>\n"
            "Owner StudyIQ WL: <code>/token add studyiqwl &lt;token&gt;</code>\n"
            "Apps: dams, ifas, sarrthi, tk, studyiq, studyiqwl, chandra\n"
            "Chandra: <code>Number*Password</code>",
            parse_mode=ParseMode.HTML,
        )
        return True

    platform = parts[2].lower()
    value_parts = parts[3].split(maxsplit=1)
    if platform not in PLATFORMS or len(value_parts) != 2:
        await message.reply_text("❌ App ya command format galat hai.")
        return True

    try:
        user_id = int(value_parts[0])
    except ValueError:
        await message.reply_text("❌ user_id numeric hona chahiye.")
        return True

    try:
        await _add_token(platform, user_id, value_parts[1].strip())
        await message.reply_text(
            f"✅ {PLATFORMS[platform]['label']} token user <code>{user_id}</code> ke liye save ho gaya.",
            parse_mode=ParseMode.HTML,
        )
    except ValueError as exc:
        await message.reply_text(f"❌ {exc}")
    except Exception as exc:
        log.error(f"[TOKEN_MGR] add error: {exc}")
        await message.reply_text(f"❌ Token save failed: {exc}")
    return True

@app.on_message(filters.command("token") & filters.user(OWNER_ID))
async def cmd_token(client, message: Message):
    if await _handle_add_command(message):
        return

    wait = await message.reply_text("⏳ Tokens fetch ho rahe hain…")

    all_data = await _fetch_all()
    total = sum(len(v) for v in all_data.values())

    header = [f"<b>🔐 Saved Tokens — {total} total</b>"]
    all_lines = list(header)
    all_rows  = []

    for platform, docs in all_data.items():
        lines, rows = _build_platform_block(platform, docs)
        all_lines.extend(lines)
        all_rows.extend(rows)

    text = "\n".join(all_lines)

    # Telegram message limit: 4096 chars. If too long, split into chunks.
    chunks = []
    current = ""
    for line in all_lines:
        if len(current) + len(line) + 1 > 3800:
            chunks.append(current)
            current = line
        else:
            current += ("\n" if current else "") + line
    if current:
        chunks.append(current)

    kb = InlineKeyboardMarkup(all_rows) if all_rows else None

    await wait.delete()

    if not chunks:
        await message.reply_text("📭 Koi token DB mein nahi mila.")
        return

    # Send all chunks, keyboard only on last one
    for i, chunk in enumerate(chunks):
        is_last = (i == len(chunks) - 1)
        await message.reply_text(
            chunk,
            parse_mode=ParseMode.HTML,
            reply_markup=kb if is_last else None,
        )


# ── Delete callback ─────────────────────────────────────────────────────────────

@app.on_callback_query(
    filters.regex(r"^tok_del:(dams|ifas|sarrthi|tk|studyiq|chandra):(\d+)$")
    & filters.user(OWNER_ID)
)
async def cb_tok_delete(client, callback_query):
    _, platform, uid_str = callback_query.data.split(":")
    uid = int(uid_str)

    try:
        if platform == "dams":
            await delete_dams_token(uid)
        elif platform == "ifas":
            await delete_ifas_token(uid)
        elif platform == "sarrthi":
            await delete_sarrthi_token(uid)
        elif platform == "tk":
            await delete_tk_token(uid)
        elif platform == "studyiq":
            await delete_studyiq_token(uid)
        elif platform == "chandra":
            await delete_chandra_creds(uid)

        label = PLATFORMS[platform]["label"]
        await callback_query.answer(
            f"✅ Deleted {label} token for user {uid}", show_alert=True
        )

        # Refresh the token list
        await cmd_token(client, callback_query.message)
        try:
            await callback_query.message.delete()
        except Exception:
            pass

    except Exception as e:
        log.error(f"[TOKEN_MGR] delete error: {e}")
        await callback_query.answer(f"❌ Error: {e}", show_alert=True)


# ── Edit callback ───────────────────────────────────────────────────────────────

@app.on_callback_query(
    filters.regex(r"^tok_edit:(dams|ifas|sarrthi|tk|studyiq|chandra):(\d+)$")
    & filters.user(OWNER_ID)
)
async def cb_tok_edit(client, callback_query):
    _, platform, uid_str = callback_query.data.split(":")
    uid   = int(uid_str)
    label = PLATFORMS[platform]["label"]

    await callback_query.answer()

    # Chandra stores phone+password in Number*Password format
    prompt_text = (
        "Naya <code>Number*Password</code> bhejo:"
        if platform == "chandra"
        else "Naya token paste karo:"
    )
    ask = await callback_query.message.reply_text(
        f"✏️ <b>{label}</b> — User <code>{uid}</code>\n\n{prompt_text}",
        parse_mode=ParseMode.HTML,
    )

    try:
        tok_msg: Message = await client.listen(
            callback_query.message.chat.id, timeout=300
        )
    except ListenerTimeout:
        await ask.delete()
        await callback_query.message.reply_text("⏰ Timeout.")
        return

    new_token = (tok_msg.text or "").strip()
    await tok_msg.delete()
    await ask.delete()

    if len(new_token) < 3:
        await callback_query.message.reply_text("❌ Input bahut chhota hai. Try again.")
        return

    try:
        if platform == "dams":
            await update_dams_token(uid, new_token)
        elif platform == "ifas":
            await update_ifas_token(uid, new_token)
        elif platform == "sarrthi":
            await update_sarrthi_token(uid, new_token)
        elif platform == "tk":
            await update_tk_token(uid, new_token)
        elif platform == "studyiq":
            await update_studyiq_token(uid, new_token)
        elif platform == "chandra":
            if "*" not in new_token:
                await callback_query.message.reply_text(
                    "❌ Format galat! <code>Number*Password</code> chahiye.",
                    parse_mode=ParseMode.HTML,
                )
                return
            ph, _, pw = new_token.partition("*")
            await update_chandra_creds(uid, ph.strip(), pw.strip())

        await callback_query.message.reply_text(
            f"✅ <b>{label}</b> ka credentials update ho gaye!\n"
            f"👤 User: <code>{uid}</code>",
            parse_mode=ParseMode.HTML,
        )
    except Exception as e:
        log.error(f"[TOKEN_MGR] update error: {e}")
        await callback_query.message.reply_text(f"❌ Update failed: {e}")
