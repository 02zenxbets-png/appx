import asyncio
import html
import logging
import time

from pyrogram.errors import FloodWait


log = logging.getLogger(__name__)


def format_extraction_progress(*details: object) -> str:
    parts = [
        html.escape(str(detail), quote=False).strip()
        for detail in details
        if detail is not None and str(detail).strip()
    ]
    return f"<b>Extracting From:</b> <i>{' ➣ '.join(parts)} 📥</i>"


class ProgressReporter:
    def __init__(self, message, interval: float = 1.5, logger=None, parse_mode=None):
        self.message = message
        self.interval = interval
        self.log = logger or log
        self.parse_mode = parse_mode
        self.pending_text = None
        self.sent_text = None
        self.retry_after = 0.0
        self.task = None

    def start(self):
        self.task = asyncio.create_task(self._run())

    async def update(self, text: str):
        self.pending_text = text

    async def close(self):
        if self.task is None:
            return
        self.task.cancel()
        try:
            await self.task
        except asyncio.CancelledError:
            pass
        self.task = None

    async def _run(self):
        while True:
            await asyncio.sleep(self.interval)
            text = self.pending_text
            if not text or text == self.sent_text or time.monotonic() < self.retry_after:
                continue
            try:
                await self.message.edit_text(text, parse_mode=self.parse_mode)
            except FloodWait as error:
                wait = max(float(error.value), self.interval)
                self.retry_after = time.monotonic() + wait
                self.log.warning(
                    f"Progress edit rate-limited; retrying after {wait:g}s"
                )
                continue
            except Exception as error:
                self.log.warning(f"Progress edit failed: {error}")
                continue
            self.sent_text = text
