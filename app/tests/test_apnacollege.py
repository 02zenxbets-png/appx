import asyncio
import json
from io import BytesIO
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from Extractor.modules import apnacollege
from Extractor.modules.apnacollege import (
    _format_caption,
    _format_batch_content,
    _output_filename,
    _parse_coursaa_course_content,
    _parse_selection,
    _send_document_with_flood_wait,
)


def test_fetches_courses_from_coursaa_category_pages():
    pages = {
        "https://coursaa-main.vercel.app/": (
            '<a href="/category/alpha">Alpha</a>'
            '<a href="/category/sigma">Sigma</a>'
            '<a href="/category/broken">Broken</a>'
        ),
        "https://coursaa-main.vercel.app/category/alpha": (
            '<a href="/courses/alpha-batch-3"><img src="https://img.example/alpha.jpg">'
            "<h2>Alpha Batch 3.0</h2></a>"
        ),
        "https://coursaa-main.vercel.app/category/sigma": (
            '<a href="/batches/sigma-10"><h2>Sigma 10</h2></a>'
        ),
    }

    class FakeResponse:
        status = 200

        def __init__(self, body):
            self.body = body

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def text(self):
            return self.body

    class FakeSession:
        def get(self, url, **kwargs):
            return FakeResponse(pages[url])

    batches = asyncio.run(apnacollege.fetch_apna_batches(FakeSession()))

    assert batches == [
        {
            "id": "alpha-batch-3",
            "slug": "alpha-batch-3",
            "name": "Alpha Batch 3.0",
            "categories": ["alpha"],
            "thumbnail": "https://img.example/alpha.jpg",
            "originalPrice": "N/A",
        },
        {
            "id": "sigma-10",
            "slug": "sigma-10",
            "name": "Sigma 10",
            "categories": ["sigma"],
            "thumbnail": "",
            "originalPrice": "N/A",
        },
    ]


def test_parses_coursaa_course_page_sections_and_video_urls():
    course_content = {
        "id": "alpha-batch-3",
        "title": "Alpha Batch 3.0",
        "sections": [
            {
                "title": "Course Introduction",
                "lessons": [
                    {
                        "id": "lesson-1",
                        "title": "Path to Placement",
                        "type": "video",
                        "url": "https://fast.wistia.com/embed/medias/example.m3u8m",
                    }
                ],
            }
        ],
    }
    flight_payload = [
        1,
        '9:["$","$L13",null,{"content":' + json.dumps(course_content) + "}]",
    ]
    page = f"<script>self.__next_f.push({json.dumps(flight_payload)})</script>"

    assert _parse_coursaa_course_content(page) == {
        "lesson-1": {
            "heading": "Course Introduction",
            "title": "Path to Placement",
            "url": "https://fast.wistia.com/embed/medias/example.m3u8",
        }
    }


def test_parse_selection_accepts_numbers_ids_and_all():
    batches = [
        {"id": "alpha", "name": "Alpha", "categories": ["alpha"]},
        {"id": "beta", "name": "Beta", "categories": ["sigma"]},
    ]

    assert _parse_selection("2 alpha", batches) == [batches[1], batches[0]]
    assert _parse_selection("all", batches) == batches


def test_parse_selection_deduplicates_duplicate_ids_for_all():
    batch = {"id": "alpha", "name": "Alpha", "categories": ["alpha"]}

    assert _parse_selection("all", [batch, batch.copy()]) == [batch]


def test_parse_selection_expands_apna_categories_and_deduplicates():
    batches = [
        {"id": "sigma-11", "name": "Sigma 11", "categories": ["sigma"]},
        {"id": "sigma-10", "name": "Sigma 10", "categories": ["sigma"]},
        {"id": "alpha-3", "name": "Alpha 3", "categories": ["alpha"]},
    ]

    assert _parse_selection("sigma", batches) == batches[:2]


def test_format_batch_content_preserves_coursaa_sections_and_numbering():
    batch = {
        "name": "Example Batch",
        "id": "example-batch",
    }
    lectures = {
        "one": {
            "heading": "Course Introduction",
            "title": "Path to Placement",
            "url": "https://example.test/1.m3u8",
        },
        "two": {
            "heading": "Course Introduction",
            "title": "What will you learn?",
            "url": "https://example.test/2.m3u8",
        },
        "three": {
            "heading": "Prerequisites",
            "title": "Prerequisites",
            "url": "https://example.test/3.m3u8",
        },
    }

    lines, videos, docs, skipped = _format_batch_content(batch, lectures)

    assert lines == [
        "[ Course Introduction ] ( Path to Placement ) Path to Placement Lecture 1 : https://example.test/1.m3u8",
        "[ Course Introduction ] ( What will you learn? ) What will you learn? Lecture 2 : https://example.test/2.m3u8",
        "[ Prerequisites ] ( Prerequisites ) Prerequisites Lecture 1 : https://example.test/3.m3u8",
    ]
    assert (videos, docs, skipped) == (3, 0, 0)


def test_appends_batch_thumbnail_as_the_final_txt_line():
    batch = {
        "id": "alpha-batch-3",
        "name": "Alpha Batch 3.0",
        "thumbnail": "https://img.example/alpha.jpg",
    }
    lectures = {
        "one": {
            "heading": "Course Introduction",
            "title": "Path to Placement",
            "url": "https://example.test/1.m3u8",
        }
    }

    lines, *_ = _format_batch_content(batch, lectures)

    assert lines[-1] == "batch thumbnail: https://img.example/alpha.jpg"


def test_output_filename_has_apna_college_prefix_and_safe_batch_name():
    assert _output_filename("AI/ML Batch") == "Apna College - AI_ML Batch.txt"


def test_batch_send_interval_is_ten_seconds():
    assert apnacollege.BATCH_SEND_INTERVAL_SECONDS == 10


def test_caption_matches_pw_pro_style():
    caption = _format_caption(
        {"id": "alpha-1", "name": "Alpha Batch", "originalPrice": 0},
        video_count=12,
        pdf_count=3,
    )

    assert caption == (
        "<code>Apna College - Alpha Batch</code>\n\n"
        "🆔 Batch ID : <code>alpha-1</code>\n\n"
        "💸 Price : <code>0</code>\n\n"
        "🎬 Videos: 12 | 📁 Docs: 3"
    )


def test_caption_links_batch_thumbnail_like_kgs_pro():
    caption = _format_caption(
        {"id": "alpha-1", "name": "Alpha Batch", "originalPrice": 0},
        video_count=1,
        pdf_count=0,
        thumbnail_url="https://img.example/alpha.jpg?a=1&b=2",
    )

    assert caption.endswith(
        '🎬 Videos: 1 | 📁 Docs: 0 | '
        '<a href="https://img.example/alpha.jpg?a=1&amp;b=2">🖼</a>'
    )


def test_send_document_waits_for_floodwait_and_rewinds_document(monkeypatch):
    class FakeFloodWait(Exception):
        value = 25

    async def run_test():
        waits = []
        attempts = []
        document = BytesIO(b"batch output")
        document.read()

        async def fake_sleep(seconds):
            waits.append(seconds)

        async def fake_send(**kwargs):
            attempts.append(kwargs["document"].tell())
            if len(attempts) == 1:
                raise FakeFloodWait()
            return "sent"

        monkeypatch.setattr(apnacollege, "FloodWait", FakeFloodWait)
        monkeypatch.setattr(apnacollege.asyncio, "sleep", fake_sleep)
        result = await _send_document_with_flood_wait(
            fake_send, document=document
        )

        assert result == "sent"
        assert waits == [25]
        assert attempts == [0, 0]

    asyncio.run(run_test())
