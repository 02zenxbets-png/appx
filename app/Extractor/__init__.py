import asyncio
import logging
import os

try:
    asyncio.set_event_loop(asyncio.new_event_loop())
    from pyromod import listen
except (ImportError, RuntimeError):  # pragma: no cover - optional dev dependency for bot helpers
    def listen(*args, **kwargs):
        return None

try:
    from pyrogram import Client
except ImportError:  # pragma: no cover - fallback for non-bot test environments
    class Client:  # type: ignore[override]
        def __init__(self, *args, **kwargs):
            pass

from config import API_ID, API_HASH, BOT_TOKEN

loop = asyncio.get_event_loop()

logging.basicConfig(
    format="[%(levelname) 5s/%(asctime)s] %(name)s: %(message)s",
    level=logging.INFO,
)

# Global bot info variables
BOT_ID = None
BOT_NAME = None
BOT_USERNAME = None

app = Client(
    "Extractor",
    api_id=API_ID,
    api_hash=API_HASH,
    bot_token=BOT_TOKEN,
    in_memory=True,
    workers=200,
)

# Initialize pyromod attributes
app.listening = {}
app.listening_cb = {}
app.waiting_input = {}

async def info_bot():
    """Initialize bot information after client connects"""
    global BOT_ID, BOT_NAME, BOT_USERNAME
    try:
        getme = await app.get_me()
        BOT_ID = getme.id
        BOT_USERNAME = getme.username
        if getme.last_name:
            BOT_NAME = getme.first_name + " " + getme.last_name
        else:
            BOT_NAME = getme.first_name
        print(f"✓ Bot initialized: {BOT_NAME} (@{BOT_USERNAME})")
    except Exception as e:
        print(f"⚠ Error initializing bot info: {e}")

# Defer bot info initialization - it will run after handlers are loaded
app.info_bot = info_bot


