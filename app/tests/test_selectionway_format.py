import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from Extractor.modules import selectionway


def test_selectionway_output_uses_subject_chapter_title_and_url(monkeypatch):
    async def run_test():
        progress = []

        async def fetch_topics(*args):
            return [{"topicId": "topic-1", "topicName": "Arithmetic"}]

        async def fetch_classes(*args):
            return [
                {
                    "title": "Class -01 || Percentage",
                    "internalSection": {"sectionName": "Mathematics"},
                    "subTopic": {"subTopicName": "Percentage"},
                    "class_link": "https://example.test/video.m3u8",
                    "classPdf": [
                        {"url": "https://example.test/notes.pdf"},
                    ],
                }
            ]

        async def on_subject(subject_name):
            progress.append(("subject", subject_name))

        async def on_chapter(subject_name, chapter_name):
            progress.append(("chapter", subject_name, chapter_name))

        monkeypatch.setattr(selectionway, "sw_fetch_topics", fetch_topics)
        monkeypatch.setattr(selectionway, "sw_fetch_classes", fetch_classes)
        monkeypatch.setattr(selectionway.asyncio, "sleep", no_sleep)

        lines, video_count, pdf_count = await selectionway.sw_extract_content(
            None,
            "course-1",
            on_subject=on_subject,
            on_chapter=on_chapter,
        )

        assert lines == [
            "[Mathematics] (Arithmetic - Percentage) Class -01 || Percentage: "
            "https://example.test/video.m3u8",
            "[Mathematics] (Arithmetic - Percentage) Class -01 || Percentage: "
            "https://example.test/notes.pdf",
        ]
        assert video_count == 1
        assert pdf_count == 1
        assert progress == [
            ("subject", "Mathematics"),
            ("chapter", "Mathematics", "Arithmetic"),
        ]

    async def no_sleep(_):
        pass

    asyncio.run(run_test())
