import asyncio
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import Extractor.modules.rwa_pro as rwa_pro


class _FakeResponse:
    status = 200
    payload = {"data": [{"id": 9, "name": "Physics"}]}

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, traceback):
        return None

    async def json(self, content_type=None):
        return self.payload


class _FakeSession:
    def __init__(self, payload=None):
        self.request = None
        self.payload = payload

    def get(self, url, *, params):
        self.request = (url, params)
        response = _FakeResponse()
        if self.payload is not None:
            response.payload = self.payload
        return response


def test_normalizes_rwa_batch_catalog_and_skips_duplicate_or_invalid_rows():
    batches = rwa_pro._normalize_rwa_batches(
        {
            "new": [
                {
                    "id": 333,
                    "title": "RWA Class 12",
                    "thumbnail": "https://img.example/12.jpg",
                },
                {"id": 333, "title": "Duplicate"},
                {"id": None, "title": "Missing ID"},
                "not a batch",
            ]
        }
    )

    assert batches == [
        {
            "id": "333",
            "title": "RWA Class 12",
            "thumbnail": "https://img.example/12.jpg",
        }
    ]


def test_formats_all_batch_ids_in_catalog():
    lines = rwa_pro._format_rwa_batch_list(
        [
            {"id": "333", "title": "First"},
            {"id": "444", "title": "Second"},
        ]
    )

    assert lines[0] == "RWA Pro"
    assert lines[-2] == "ALL BATCH IDS (comma-separated):"
    assert lines[-1] == "333,444"


def test_appends_selected_batch_thumbnail_as_the_final_txt_line():
    thumbnail = "https://img.example/batch.jpg"
    output = rwa_pro._append_batch_thumbnails(
        ["[History] Lecture: courseid=545&videoid=88"],
        [{"id": "545", "title": "History", "thumbnail": thumbnail}],
    )

    assert output == [
        "[History] Lecture: courseid=545&videoid=88",
        f"batch thumbnail: {thumbnail}",
    ]


def test_appends_all_selected_thumbnails_after_content_lines():
    output = rwa_pro._append_batch_thumbnails(
        ["[History] Lecture: courseid=545&videoid=88"],
        [
            {"id": "545", "thumbnail": "https://img.example/first.jpg"},
            {"id": "546", "thumbnail": "https://img.example/second.jpg"},
        ],
    )

    assert output[-2:] == [
        "batch thumbnail: https://img.example/first.jpg",
        "batch thumbnail: https://img.example/second.jpg",
    ]


def test_builds_single_batch_caption_in_pw_pro_style():
    assert rwa_pro._build_rwa_caption(
        [
            {
                "id": "545",
                "title": "History <लक्ष्य>",
                "thumbnail": "https://img.example/batch.jpg?a=1&b=2",
            }
        ],
        video_count=12,
        pdf_count=4,
    ) == (
        "<code>RWA Pro - History &lt;लक्ष्य&gt;</code>\n\n"
        "🆔 Batch ID : <code>545</code>\n\n"
        "💫 Started : <code>N/A</code>\n\n"
        '🎬 Videos: 12 | 📁 Docs: 4 | '
        '<a href="https://img.example/batch.jpg?a=1&amp;b=2">🖼</a>'
    )


def test_builds_multi_batch_caption_with_selected_ids():
    assert rwa_pro._build_rwa_caption(
        [
            {"id": "545", "title": "First"},
            {"id": "546", "title": "Second"},
        ],
        video_count=6,
        pdf_count=2,
    ) == (
        "<code>RWA Pro - Multiple Batches</code>\n\n"
        "🆔 Batch ID : <code>545,546</code>\n\n"
        "💫 Started : <code>N/A</code>\n\n"
        "🎬 Videos: 6 | 📁 Docs: 2"
    )


def test_names_output_file_after_single_batch():
    assert rwa_pro._rwa_output_filename(
        [{"id": "545", "title": "NDA 2/2026 (लक्ष्य बैच)"}]
    ) == "RWA - NDA 2_2026 (लक्ष्य बैच).txt"


def test_uses_multiple_batches_name_for_multi_batch_output():
    assert rwa_pro._rwa_output_filename(
        [
            {"id": "545", "title": "First"},
            {"id": "546", "title": "Second"},
        ]
    ) == "RWA - Multiple Batches.txt"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("abc123456789012345678901", "abc123456789012345678901"),
        ("token=abc123456789012345678901", "abc123456789012345678901"),
        (" TOKEN = abc123456789012345678901 ", "abc123456789012345678901"),
    ],
)
def test_parses_raw_or_key_value_token(value, expected):
    assert rwa_pro._parse_token(value) == expected


def test_rejects_empty_or_short_token():
    with pytest.raises(ValueError, match="Invalid token"):
        rwa_pro._parse_token("token=")


def test_extracts_subjects_from_common_api_response_shapes():
    subjects = [{"id": 9, "name": "Physics"}]

    assert rwa_pro._subject_items({"data": subjects}) == subjects
    assert rwa_pro._subject_items({"result": {"subjects": subjects}}) == subjects
    assert rwa_pro._subject_items(subjects) == subjects


def test_fetches_subjects_using_user_token_and_course_id():
    session = _FakeSession()
    token = "test-token-value-not-a-real-credential"
    subjects = asyncio.run(
        rwa_pro._fetch_subjects(
            session, asyncio.Semaphore(1), "333", token
        )
    )

    assert session.request == (
        rwa_pro.RWA_API_URL,
        {"action": "subjects", "courseid": "333", "token": token},
    )
    assert subjects == [{"id": 9, "name": "Physics"}]


def test_fetches_topics_using_user_token_course_and_subject_ids():
    topics_payload = {"topics": [{"id": 21, "title": "Kinematics"}]}
    session = _FakeSession(topics_payload)
    token = "test-token-value-not-a-real-credential"
    topics = asyncio.run(
        rwa_pro._fetch_topics(
            session, asyncio.Semaphore(1), "333", "1981", token
        )
    )

    assert session.request == (
        rwa_pro.RWA_API_URL,
        {
            "action": "topics",
            "courseid": "333",
            "subjectid": "1981",
            "token": token,
        },
    )
    assert topics == topics_payload["topics"]


def test_fetches_concepts_using_user_token_course_subject_and_topic_ids():
    concepts_payload = {"concepts": [{"id": 31, "name": "Uniform Motion"}]}
    session = _FakeSession(concepts_payload)
    token = "test-token-value-not-a-real-credential"
    concepts = asyncio.run(
        rwa_pro._fetch_concepts(
            session,
            asyncio.Semaphore(1),
            "333",
            "1981",
            "24374",
            token,
        )
    )

    assert session.request == (
        rwa_pro.RWA_API_URL,
        {
            "action": "concepts",
            "courseid": "333",
            "subjectid": "1981",
            "topicid": "24374",
            "token": token,
        },
    )
    assert concepts == concepts_payload["concepts"]


def test_fetches_video_records_with_all_parent_ids_and_start_offset():
    videos_payload = {
        "videos": [
            {"id": 4, "title": "Lecture 1", "video_url": "https://cdn/video.m3u8"}
        ]
    }
    session = _FakeSession(videos_payload)
    token = "test-token-value-not-a-real-credential"
    videos = asyncio.run(
        rwa_pro._fetch_videos(
            session,
            asyncio.Semaphore(1),
            "333",
            "1981",
            "24374",
            "1",
            token,
        )
    )

    assert session.request == (
        rwa_pro.RWA_API_URL,
        {
            "action": "videos",
            "courseid": "333",
            "subjectid": "1981",
            "topicid": "24374",
            "conceptid": "1",
            "start": "0",
            "token": token,
        },
    )
    assert videos == videos_payload["videos"]


def test_prefers_latest_pdf_link2_and_falls_back_to_pdf_link():
    assert rwa_pro._select_video_pdf(
        {
            "pdf_link": "https://cdn.example/notes.pdf?signature=valid",
            "pdf_link2": "https://cdn.example/latest.pdf?Expires=9999999999&Signature=abc",
        }
    ) == "https://cdn.example/latest.pdf?Expires=9999999999&Signature=abc"
    assert rwa_pro._select_video_pdf(
        {
            "pdf_link": "https://cdn.example/not-a-pdf",
            "pdf_link2": "https://cdn.example/backup-notes.pdf",
        }
    ) == "https://cdn.example/backup-notes.pdf"
    assert rwa_pro._select_video_pdf(
        {
            "pdf_link": "https://cdn.example/notes.pdf",
            "pdf_link2": "https://pdflink.com",
        }
    ) == "https://cdn.example/notes.pdf"


def test_formats_video_and_class_pdf_in_pw_pro_line_format():
    lines = rwa_pro._format_video_lines(
        {
            "Lectureid": 88,
            "Class": "Lec 1",
            "pdf_link": "invalid",
            "pdf_link2": "https://cdn.example/class.pdf",
        },
        "Physics",
        "Kinematics",
        "545",
    )

    assert lines == [
        "[Physics] (Kinematics) Lec 1: "
        "https://karvabhaiya.com/video/courseid=545&videoid=88",
        "[Physics] (Kinematics) Lec 1: "
        "https://karvabhaiya.com/pdf/courseid=545&videoid=88",
    ]


def test_formats_live_rwa_video_fields_in_pw_pro_style():
    live_video = {
        "id": "286503",
        "Title": "History By Nitin Sir || बौद्ध धर्म",
        "pdf_link": "https://example.invalid/no-pdf",
        "pdf_link2": "https://example.invalid/class.pdf",
    }

    assert rwa_pro._format_video_lines(
        live_video, "History", "Buddhism", "545"
    ) == [
        "[History] (Buddhism) History By Nitin Sir || बौद्ध धर्म: "
        "https://karvabhaiya.com/video/courseid=545&videoid=286503",
        "[History] (Buddhism) History By Nitin Sir || बौद्ध धर्म: "
        "https://karvabhaiya.com/pdf/courseid=545&videoid=286503",
    ]


def test_extracts_live_rwa_lowercase_parent_ids():
    assert rwa_pro._item_id(
        {"subjectid": "3060"},
        ("id", "_id", "subject_id", "subjectId", "subjectid"),
    ) == "3060"
    assert rwa_pro._item_id(
        {"topicid": "36655"},
        ("id", "_id", "topic_id", "topicId", "topicid"),
    ) == "36655"
    assert rwa_pro._item_id(
        {"conceptid": "1"},
        ("id", "_id", "concept_id", "conceptId", "conceptid"),
    ) == "1"
