import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from Extractor.modules import Pwlogin


def test_pwlogin_build_txt_reports_subject_and_chapter_progress(monkeypatch):
    async def run_test():
        progress = []

        async def get_subjects(*args, **kwargs):
            return [{"id": "subject-id", "name": "Math & Science"}]

        async def get_topics(*args, **kwargs):
            return [{"id": "chapter-id", "name": "Algebra <Basics>"}]

        async def get_chapter_videos(*args, **kwargs):
            return [], False

        async def get_chapter_pdfs(*args, **kwargs):
            return [], False

        async def get_video_contents(*args, **kwargs):
            return []

        async def fetch_content_pdfs(*args, **kwargs):
            return []

        async def no_sleep(*args, **kwargs):
            pass

        async def on_subject(subject_name):
            progress.append(("subject", subject_name))

        async def on_chapter(subject_name, chapter_name):
            progress.append(("chapter", subject_name, chapter_name))

        monkeypatch.setattr(Pwlogin, "_get_subjects", get_subjects)
        monkeypatch.setattr(Pwlogin, "_get_topics", get_topics)
        monkeypatch.setattr(Pwlogin, "_get_chapter_videos", get_chapter_videos)
        monkeypatch.setattr(Pwlogin, "_get_chapter_pdfs", get_chapter_pdfs)
        monkeypatch.setattr(Pwlogin, "_get_video_contents", get_video_contents)
        monkeypatch.setattr(Pwlogin, "_fetch_content_pdfs", fetch_content_pdfs)
        monkeypatch.setattr(Pwlogin.asyncio, "sleep", no_sleep)

        txt, _, _, _ = await Pwlogin._build_txt(
            None,
            "batch-id",
            "token",
            batch_name="Batch",
            batch_price="₹5999",
            on_subject=on_subject,
            on_chapter=on_chapter,
        )

        assert txt.splitlines()[:2] == [
            "Batch_Price=₹5999",
            "batch_name=Batch",
        ]
        assert progress == [
            ("subject", "Math & Science"),
            ("chapter", "Math & Science", "Algebra <Basics>"),
        ]
        no_price_txt, _, _, _ = await Pwlogin._build_txt(
            None,
            "batch-id",
            "token",
            batch_name="Batch",
            batch_price="N/A",
        )
        assert no_price_txt.splitlines()[0] == "batch_name=Batch"
        assert not any(
            line.startswith("Batch_Price=") for line in no_price_txt.splitlines()
        )

    asyncio.run(run_test())
