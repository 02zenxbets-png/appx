import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from Extractor.modules import progress as progress_module


def test_progress_reporter_coalesces_updates_to_interval():
    async def run_test():
        class Message:
            def __init__(self):
                self.edits = []

            async def edit_text(self, text, parse_mode=None):
                self.edits.append(text)

        message = Message()
        reporter = progress_module.ProgressReporter(message, interval=0.02)
        reporter.start()
        await reporter.update("Subject 1")
        await asyncio.sleep(0.005)
        await reporter.update("Chapter 1")
        await asyncio.sleep(0.03)
        await reporter.close()

        assert message.edits == ["Chapter 1"]

    asyncio.run(run_test())


def test_progress_reporter_retries_latest_text_after_flood_wait(monkeypatch):
    async def run_test():
        class TestFloodWait(Exception):
            def __init__(self, value):
                self.value = value

        class Message:
            def __init__(self):
                self.edits = []

            async def edit_text(self, text, parse_mode=None):
                self.edits.append(text)
                if len(self.edits) == 1:
                    raise TestFloodWait(0.02)

        monkeypatch.setattr(progress_module, "FloodWait", TestFloodWait)
        message = Message()
        reporter = progress_module.ProgressReporter(message, interval=0.005)
        reporter.start()
        await reporter.update("Chapter 1")
        await asyncio.sleep(0.01)
        await reporter.update("Chapter 2")
        await asyncio.sleep(0.04)
        await reporter.close()

        assert message.edits[0] == "Chapter 1"
        assert message.edits[-1] == "Chapter 2"

    asyncio.run(run_test())
