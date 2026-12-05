from pyrogram import Client
from pyrogram.types import Message

from Extractor.modules.next_topper_pro import process_next_topper_pro

MISSION_JEET_API = "https://rolexcoderz.com/MissionJeet/content/api.php"
MISSION_JEET_BATCH_IDS = ("152", "151", "185", "184")


async def process_mission_jeet_pro(
    bot: Client,
    message: Message,
    user_id: int,
) -> None:
    await process_next_topper_pro(
        bot,
        message,
        user_id,
        app_name="Mission Jeet Pro",
        api_base=MISSION_JEET_API,
        rc=None,
        fixed_batch_ids=MISSION_JEET_BATCH_IDS,
    )
