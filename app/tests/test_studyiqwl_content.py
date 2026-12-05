import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import Extractor.modules.studyiqwl as studyiqwl


def test_scans_nested_media_urls_and_ignores_thumbnails():
    urls = []
    videos = [0]
    pdfs = [0]

    studyiqwl._scan_all_urls(
        {
            "videoUrl": "https://cdn.example/lesson.m3u8",
            "thumbnail": "https://cdn.example/preview.mp4",
            "attachments": [{"fileUrl": "https://cdn.example/notes.pdf"}],
        },
        "Physics",
        "Lesson 1",
        urls,
        videos,
        pdfs,
    )

    assert urls == [
        "[Physics] Lesson 1: https://cdn.example/lesson.m3u8",
        "[Physics] Lesson 1: https://cdn.example/notes.pdf",
    ]
    assert (videos[0], pdfs[0]) == (1, 1)


def test_extracts_document_urls_from_named_fields():
    urls = []
    pdfs = [0]

    found = studyiqwl._extract_pdfs_from_dict(
        {"pdfUrl": "https://cdn.example/handout.pdf"},
        "Polity",
        "Handout",
        urls,
        pdfs,
    )

    assert found
    assert urls == ["[Polity] Handout: https://cdn.example/handout.pdf"]
    assert pdfs == [1]


def test_replaces_course_id_labels_with_course_title():
    urls = []
    videos = [0]
    pdfs = [0]

    asyncio.run(
        studyiqwl._process_item(
            None,
            {
                "name": "Course_ID",
                "videoUrl": "https://cdn.example/lesson.m3u8",
            },
            "9994",
            "9994",
            {},
            urls,
            videos,
            pdfs,
            "UPSC Foundation",
        )
    )

    assert urls == [
        "[UPSC Foundation] UPSC Foundation: https://cdn.example/lesson.m3u8"
    ]
