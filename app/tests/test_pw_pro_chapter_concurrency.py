import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from Extractor.modules import PwPro


def test_builds_pw_pro_txt_filename_with_prefix():
    assert PwPro._build_txt_filename("Batch Name (2026)") == (
        "PW - Batch Name (2026).txt"
    )


def test_builds_pw_pro_caption_with_linked_batch_image():
    caption = PwPro._build_caption(
        "Class 11 <Offline>",
        "batch&982",
        "₹5999",
        33,
        107,
        "https://img.example/batch.jpg?a=1&b=2",
    )

    assert caption == (
        "<code>PW Pro - Class 11 &lt;Offline&gt;</code>\n\n"
        "🆔 Batch ID : <code>batch&amp;982</code>\n\n"
        "💸 Price : <code>₹5999</code>\n\n"
        '🎬 Videos: 33 | 📁 Docs: 107 | '
        '<a href="https://img.example/batch.jpg?a=1&amp;b=2">🖼</a>'
    )


def test_build_txt_uses_unified_schedule_content_and_keeps_output_order(monkeypatch):
    async def run_test():
        topics = [
            {
                "id": f"chapter-{index}",
                "name": f"Chapter {index}",
                "slug": f"chapter-{index}-slug",
            }
            for index in range(1, 5)
        ]
        fetched_chapters = []
        active_chapters = 0
        max_active_chapters = 0
        progress = []

        async def get_subjects(*args):
            return [{
                "id": "subject-1",
                "name": "Math",
                "slug": "math-123",
            }]

        async def get_topics(sess, batch_id, subject_entry_id, token_state):
            assert subject_entry_id == "subject-1"
            return topics

        async def get_chapter_content(
            sess,
            batch_id,
            entry_id,
            topic_id,
            token_state,
            sem=None,
            content_types=None,
        ):
            nonlocal active_chapters, max_active_chapters
            active_chapters += 1
            max_active_chapters = max(max_active_chapters, active_chapters)
            fetched_chapters.append(topic_id)
            try:
                await asyncio.sleep(0.01)
                return ({
                    "videos": [{
                        "name": "Lecture",
                        "url": f"https://example.test/{topic_id}/videos",
                        "child_id": "",
                    }],
                    "notes": [{
                        "name": "Class Notes",
                        "url": f"https://example.test/{topic_id}/notes.pdf",
                    }],
                    "DppNotes": [{
                        "name": "DPP Notes",
                        "url": f"https://example.test/{topic_id}/dpp-notes.pdf",
                    }],
                    "DppVideos": [{
                        "name": "DPP Video",
                        "url": f"https://example.test/{topic_id}/dpp-video.mpd",
                        "child_id": "",
                    }],
                }, False)
            finally:
                active_chapters -= 1

        async def on_subject(subject_name):
            progress.append(("subject", subject_name))

        async def on_chapter(subject_name, chapter_name):
            progress.append(("chapter", subject_name, chapter_name))

        monkeypatch.setattr(PwPro, "_get_subjects", get_subjects)
        monkeypatch.setattr(PwPro, "_get_topics", get_topics)
        monkeypatch.setattr(PwPro, "_get_chapter_schedule_content", get_chapter_content)
        monkeypatch.setattr(PwPro, "CHAPTER_DELAY", 0)
        monkeypatch.setattr(PwPro, "SUBJECT_DELAY", 0)

        txt, _, video_count, pdf_count = await PwPro._build_txt(
            None,
            "batch-1",
            PwPro.TokenState("token"),
            on_subject=on_subject,
            on_chapter=on_chapter,
            batch_name="Batch",
            batch_price="₹5999",
        )

        assert txt.splitlines()[:2] == [
            "Batch_Price=₹5999",
            "batch_name=Batch",
        ]
        assert fetched_chapters == [f"chapter-{index}" for index in range(1, 5)]
        assert max_active_chapters == PwPro.CHAPTER_FETCH_CONCURRENCY
        chapter_updates = [
            update[2] for update in progress if update[0] == "chapter"
        ]
        assert chapter_updates[0] == "Chapter 1"
        assert chapter_updates[1] == "Chapter 2"
        assert all(", " not in chapter for chapter in chapter_updates)
        assert chapter_updates[-1] == ""
        assert video_count == 8
        assert pdf_count == 8
        assert progress[0] == ("subject", "Math")
        assert progress[1] == ("chapter", "Math", "Chapter 1")
        assert (
            "[Math] (Chapter 1) Lecture: "
            "https://example.test/chapter-1/videos"
        ) in txt.splitlines()
        assert (
            "[Math] (Chapter 1) Class Notes: "
            "https://example.test/chapter-1/notes.pdf"
        ) in txt.splitlines()
        assert (
            "[Math] (Chapter 1) DPP Notes: "
            "https://example.test/chapter-1/dpp-notes.pdf"
        ) in txt.splitlines()
        assert (
            "[Math] (Chapter 1) DPP Video: "
            "https://example.test/chapter-1/dpp-video.mpd"
        ) in txt.splitlines()
        category_positions = [
            txt.index("[Math] (Chapter 1) Lecture:"),
            txt.index("[Math] (Chapter 1) Class Notes:"),
            txt.index("[Math] (Chapter 1) DPP Notes:"),
            txt.index("[Math] (Chapter 1) DPP Video:"),
        ]
        assert category_positions == sorted(category_positions)
        positions = [txt.index(f"(Chapter {index})") for index in range(1, 5)]
        assert positions == sorted(positions)

        no_price_txt, _, _, _ = await PwPro._build_txt(
            None,
            "batch-1",
            PwPro.TokenState("token"),
            batch_name="Batch",
            batch_price="N/A",
        )
        assert no_price_txt.splitlines()[0] == "batch_name=Batch"
        assert not any(
            line.startswith("Batch_Price=") for line in no_price_txt.splitlines()
        )

    asyncio.run(run_test())


def test_build_txt_keeps_mpd_parameters_and_uses_subject_slug(monkeypatch):
    async def run_test():
        async def get_subjects(*args):
            return [{
                "id": "subject-1",
                "name": "Math",
                "topic_info_id": "subject-db-1",
                "slug": "math-123",
            }]

        async def get_topics(*args):
            return [{"id": "chapter-1", "name": "Chapter 1"}]

        async def get_chapter_content(*args, **kwargs):
            return ({
                "videos": [{
                    "name": "Lecture",
                    "url": "https://cdn.example/video/master.mpd",
                    "child_id": "content-1",
                    "schedule_id": "schedule-1",
                }],
                "notes": [],
                "DppNotes": [],
                "DppVideos": [],
            }, False)

        monkeypatch.setattr(PwPro, "_get_subjects", get_subjects)
        monkeypatch.setattr(PwPro, "_get_topics", get_topics)
        monkeypatch.setattr(
            PwPro, "_get_chapter_schedule_content", get_chapter_content
        )
        monkeypatch.setattr(PwPro, "CHAPTER_DELAY", 0)
        monkeypatch.setattr(PwPro, "SUBJECT_DELAY", 0)

        txt, _, video_count, pdf_count = await PwPro._build_txt(
            None,
            "batch-1",
            PwPro.TokenState("token"),
            batch_name="Batch",
        )

        assert (
            "[Math] (Chapter 1) Lecture: "
            "https://cdn.example/video/master.mpd?&childId=content-1"
            "&parentId=batch-1&subjectId=math-123&scheduleId=schedule-1"
        ) in txt.splitlines()
        assert video_count == 1
        assert pdf_count == 0

    asyncio.run(run_test())


def test_build_txt_does_not_hide_subject_chapter_api_errors(monkeypatch):
    async def run_test():
        async def get_subjects(*args):
            return [{"id": "subject-1", "name": "Math"}]

        async def get_topics(*args):
            raise PwPro.PwProAPIError("Chapters fetch failed (HTTP 401)")

        monkeypatch.setattr(PwPro, "_get_subjects", get_subjects)
        monkeypatch.setattr(PwPro, "_get_topics", get_topics)

        try:
            await PwPro._build_txt(
                None,
                "batch-1",
                PwPro.TokenState("token"),
                batch_name="Batch",
            )
        except PwPro.PwProAPIError as error:
            assert "HTTP 401" in str(error)
        else:
            raise AssertionError("Expected chapter API failure to propagate")

    asyncio.run(run_test())


def test_build_txt_fails_instead_of_sending_incomplete_batch(monkeypatch):
    async def run_test():
        monkeypatch.setattr(PwPro.asyncio, "sleep", lambda *_: no_sleep())
        calls = 0

        async def no_sleep():
            return None

        async def get_subjects(*args):
            return [{"id": "subject-1", "name": "Math"}]

        async def get_topics(*args):
            return [{"id": "chapter-1", "name": "Chapter 1"}]

        async def get_incomplete_content(*args, **kwargs):
            nonlocal calls
            calls += 1
            return ({
                "videos": [],
                "notes": [],
                "DppNotes": [],
                "DppVideos": [],
            }, True)

        monkeypatch.setattr(PwPro, "_get_subjects", get_subjects)
        monkeypatch.setattr(PwPro, "_get_topics", get_topics)
        monkeypatch.setattr(
            PwPro, "_get_chapter_schedule_content", get_incomplete_content
        )
        monkeypatch.setattr(PwPro, "CHAPTER_DELAY", 0)
        monkeypatch.setattr(PwPro, "SUBJECT_DELAY", 0)

        try:
            await PwPro._build_txt(
                None,
                "batch-1",
                PwPro.TokenState("token"),
                batch_name="Batch",
            )
        except PwPro.PwProAPIError as error:
            assert "could not be fully fetched after retry" in str(error)
            assert "Math/Chapter 1" in str(error)
        else:
            raise AssertionError("Incomplete batch must not be reported as done")

        assert calls == 2

    asyncio.run(run_test())


def test_batch_progress_is_posted_before_batch_details_load(monkeypatch):
    async def run_test():
        progress_posted = asyncio.Event()
        allow_details_to_finish = asyncio.Event()

        class ProgressMessage:
            def __init__(self):
                self.texts = []

            async def edit_text(self, text, **kwargs):
                self.texts.append(text)

            async def delete(self):
                pass

        class Message:
            def __init__(self):
                self.progress = ProgressMessage()
                self.initial_text = None

            async def reply_text(self, text, **kwargs):
                self.initial_text = text
                progress_posted.set()
                return self.progress

        class Reporter:
            def __init__(self, *args, **kwargs):
                pass

            def start(self):
                pass

            async def close(self):
                pass

        async def get_batch_details(*args):
            await allow_details_to_finish.wait()
            return "Resolved Batch", "Free", ""

        async def build_txt(*args, **kwargs):
            return "", "Resolved Batch", 0, 0

        monkeypatch.setattr(PwPro, "ProgressReporter", Reporter)
        monkeypatch.setattr(PwPro, "_get_batch_details", get_batch_details)
        monkeypatch.setattr(PwPro, "_build_txt", build_txt)

        message = Message()
        worker = asyncio.create_task(PwPro._extract_and_send_batch(
            None,
            message,
            None,
            "batch-1",
            PwPro.TokenState("token"),
            1,
            1,
        ))
        await asyncio.wait_for(progress_posted.wait(), timeout=1)

        assert message.initial_text == "📥 Extracting Batch: batch-1"
        assert not worker.done()

        allow_details_to_finish.set()
        assert await worker is False
        assert message.progress.texts[0] == "📥 Extracting Batch: Resolved Batch"

    asyncio.run(run_test())