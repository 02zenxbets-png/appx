import asyncio
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import Extractor.modules.tw_pro as tw_pro


def test_normalizes_courses_from_public_api_and_skips_duplicates():
    courses = tw_pro._normalize_courses(
        {
            "state": True,
            "data": [
                {
                    "id": "course-1",
                    "title": "First Course",
                    "banner": "https://img.example/first.jpg",
                },
                {"id": "course-1", "title": "Duplicate"},
                {"id": "", "title": "Missing ID"},
                {"id": "course-2", "title": "Second Course"},
            ],
        }
    )

    assert courses == [
        {
            "id": "course-1",
            "title": "First Course",
            "thumbnail": "https://img.example/first.jpg",
        },
        {"id": "course-2", "title": "Second Course", "thumbnail": ""},
    ]


def test_rejects_unsuccessful_api_status():
    try:
        tw_pro._api_data(
            {"state": 403, "msg": "Access denied", "data": None},
            "courses",
        )
    except RuntimeError as error:
        assert "unsuccessful response" in str(error)
    else:
        raise AssertionError("Expected failed API state to be rejected")


def test_formats_course_list_with_all_selection_ids():
    lines = tw_pro._format_course_list(
        [
            {"id": "course-1", "title": "First Course"},
            {"id": "course-2", "title": "Second Course"},
        ]
    )

    assert lines[-2] == "ALL COURSE IDS (comma-separated):"
    assert lines[-1] == "course-1,course-2"


def test_appends_batch_thumbnail_as_the_final_txt_line():
    thumbnail = "https://img.example/banner.jpg"
    assert tw_pro._append_course_thumbnail(
        ["[English] (Basics) Lecture 1 : https://video.example/1"],
        thumbnail,
    ) == [
        "[English] (Basics) Lecture 1 : https://video.example/1",
        f"batch thumbnail: {thumbnail}",
    ]


def test_fetches_courses_from_endpoint_without_trailing_slash(monkeypatch):
    async def fetch_json(session, semaphore, path):
        assert path == "/courses"
        return {"state": True, "data": [{"id": "c1", "title": "Course"}]}

    monkeypatch.setattr(tw_pro, "_fetch_json", fetch_json)
    courses = asyncio.run(
        tw_pro._fetch_courses(None, asyncio.Semaphore(1))
    )

    assert courses == [
        {"id": "c1", "title": "Course", "thumbnail": ""}
    ]


def test_extracts_lectures_class_notes_and_handwriting_notes(monkeypatch):
    async def fetch_json(session, semaphore, path):
        if path == "/topic-and-section?courseId=course-1":
            return {
                "state": True,
                "data": {
                    "topics": [
                        {
                            "topicId": "topic-1",
                            "topicName": "English",
                            "sections": [],
                        }
                    ]
                },
            }
        if path == "/topics/topic-1/classes?courseId=course-1":
            return {
                "state": True,
                "data": {
                    "classes": [
                        {
                            "title": "Lecture 1",
                            "class_link": "/not-an-http-url",
                            "link": "https://video.example/1",
                            "subTopic": {"subTopicName": "Basics of English"},
                            "classPdf": [
                                {
                                    "title": "Class Notes",
                                    "uploadPdf": "",
                                    "link": "https://cdn.example/class.pdf",
                                },
                                {
                                    "title": "Hand Written Notes",
                                    "uploadPdf": "https://cdn.example/handwriting.pdf",
                                },
                            ],
                        }
                    ]
                },
            }
        raise AssertionError(f"Unexpected API path: {path}")

    monkeypatch.setattr(tw_pro, "_fetch_json", fetch_json)
    result = asyncio.run(
        tw_pro._extract_course_lines(
            None, asyncio.Semaphore(2), "course-1"
        )
    )

    assert result == (
        [
            "[English] (Basics of English) Lecture 1 : "
            "https://video.example/1",
            "[English] (Basics of English) Class Notes - Class Notes : "
            "https://cdn.example/class.pdf",
            "[English] (Basics of English) Handwriting Notes - "
            "Hand Written Notes : https://cdn.example/handwriting.pdf",
        ],
        1,
        1,
        1,
    )


def test_fails_course_extraction_if_topic_request_fails(monkeypatch):
    async def fetch_json(session, semaphore, path):
        if path == "/topic-and-section?courseId=course-1":
            return {
                "state": True,
                "data": {
                    "topics": [
                        {"topicId": "topic-1", "topicName": "English"},
                        {"topicId": "topic-2", "topicName": "Math"},
                    ]
                },
            }
        if path == "/topics/topic-1/classes?courseId=course-1":
            raise RuntimeError("temporary API error")
        if path == "/topics/topic-2/classes?courseId=course-1":
            return {"state": True, "data": {"classes": []}}
        raise AssertionError(f"Unexpected API path: {path}")

    monkeypatch.setattr(tw_pro, "_fetch_json", fetch_json)
    try:
        asyncio.run(
            tw_pro._extract_course_lines(
                None, asyncio.Semaphore(2), "course-1"
            )
        )
    except RuntimeError as error:
        assert "Could not fetch all TW Pro topics" in str(error)
    else:
        raise AssertionError("Expected incomplete topic fetch to fail")
