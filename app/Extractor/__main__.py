import asyncio
import importlib
import signal
from pyrogram import idle
from Extractor.modules import ALL_MODULES

loop = asyncio.get_event_loop()

# Graceful shutdown
should_exit = asyncio.Event()

def shutdown():
    print("Shutting down gracefully...")
    should_exit.set()  # triggers exit from idle

signal.signal(signal.SIGTERM, lambda s, f: loop.create_task(should_exit.set()))
signal.signal(signal.SIGINT, lambda s, f: loop.create_task(should_exit.set()))

async def sumit_boot():
    from Extractor import app
    import traceback
    
    # Load all modules first (before starting the client)
    print(f"\n[BOOT] Loading {len(ALL_MODULES)} modules...")
    failed_modules = []
    for all_module in ALL_MODULES:
        try:
            importlib.import_module("Extractor.modules." + all_module)
            print(f"  ✓ {all_module}")
        except Exception as e:
            print(f"  ✗ {all_module}: {e}")
            traceback.print_exc()
            failed_modules.append(all_module)
    
    if failed_modules:
        print(f"\n[ERROR] {len(failed_modules)} modules failed to load: {failed_modules}")
    else:
        print(f"[BOOT] ✓ All modules loaded successfully!\n")

    # Start the client
    print("[BOOT] Starting Pyrogram client...")
    try:
        await app.start()
        print("[BOOT] ✓ Client started successfully")
    except Exception as e:
        print(f"[BOOT] ✗ Failed to start client: {e}")
        traceback.print_exc()
        raise
    
    # Initialize bot info after client is started
    print("[BOOT] Initializing bot info...")
    try:
        await app.info_bot()
        print(f"[BOOT] ✓ Bot authenticated")
    except Exception as e:
        print(f"[BOOT] ✗ Failed to get bot info: {e}")
        traceback.print_exc()

    # Start reminder scheduler
    print("[BOOT] Starting reminder scheduler...")
    try:
        from Extractor.modules.bot_reminder import start_reminder_scheduler
        await start_reminder_scheduler()
        print("[BOOT] ✓ Reminder scheduler started")
    except Exception as e:
        print(f"[BOOT] ⚠ Reminder scheduler error: {e}")

    print("\n» ʙᴏᴛ ᴅᴇᴘʟᴏʏ sᴜᴄᴄᴇssғᴜʟʟʏ ✨ 🎉")
    print("[BOOT] Bot is now listening for messages...\n")
    
    try:
        await idle()  # keeps the bot alive
    except Exception as e:
        print(f"[BOOT] Idle error: {e}")
        traceback.print_exc()

    print("» ɢᴏᴏᴅ ʙʏᴇ ! sᴛᴏᴘᴘɪɴɢ ʙᴏᴛ.")

if __name__ == "__main__":
    try:
        loop.run_until_complete(sumit_boot())
    except KeyboardInterrupt:
        print("Interrupted by user.")
    finally:
        # Cancel pending tasks to avoid "destroyed but pending" error
        pending = asyncio.all_tasks(loop)
        for task in pending:
            task.cancel()
        loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
        loop.close()
        print("Loop closed.")
