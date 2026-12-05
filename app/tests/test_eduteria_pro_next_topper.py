import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from Extractor.modules.eduteria_pro_next_topper import (
    _get_json,
    _course_links,
    _normalize_courses,
    _select_courses,
)


def test_get_json_includes_server_message_for_http_errors():
    class Response:
        status = 403

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

        async def text(self, errors=None):
            return "<html>Access denied</html>"

    class Session:
        def get(self, url, params=None):
            return Response()

    try:
        asyncio.run(
            _get_json(Session(), asyncio.Semaphore(1), "https://api.example/courses")
        )
    except RuntimeError as error:
        assert str(error) == (
            "API returned HTTP 403: https://api.example/courses: "
            "<html>Access denied</html>"
        )
    else:
        raise AssertionError("Expected HTTP errors to be raised")


def test_normalizes_and_selects_courses_by_id_or_number():
    courses = _normalize_courses(
        {
            "batches": [
                {"id": 42892, "title": "Batch A"},
                {"id": "42893", "title": "Batch B"},
                {"id": "42892", "title": "Duplicate"},
                {"id": "missing-name"},
                None,
            ],
        }
    )

    assert courses == [
        {"id": "42892", "title": "Batch A"},
        {"id": "42893", "title": "Batch B"},
    ]
    assert _select_courses(courses, "42893, 1, 42893") == [
        courses[1],
        courses[0],
    ]
    assert _select_courses(courses, "all") == courses
    assert _select_courses(courses, "unknown") == []


def test_eduteria_batch_fetch_uses_new_batches_endpoint():
    import Extractor.modules.eduteria_pro_next_topper as eduteria

    assert eduteria.BATCHES_URL == (
        "https://studyapkmod-eduteria.vercel.app/eduteria/batches"
    )


def test_fetches_every_lecture_regardless_of_lock_flags(monkeypatch):
    calls = []

    async def get_json(session, semaphore, url, params=None):
        calls.append((url, params))
        if url.endswith("/subjects"):
            return {"success": True, "data": [{"id": 1935, "name": "Physics"}]}
        if url.endswith("/topics"):
            return {"success": True, "data": [{"id": 441808, "name": "Waves"}]}
        if url.endswith("/lectures"):
            return {
                "success": True,
                "data": [
                    {
                        "name": "Lecture 1",
                        "vdcId": "video-1",
                        "isLocked": False,
                        "originalLocked": False,
                    },
                    {
                        "name": "Lecture 2",
                        "vdcId": "video-locked",
                        "isLocked": True,
                        "originalLocked": False,
                    },
                ],
            }
        return {
            "success": True,
            "url": "https://cdn.example/video.m3u8",
        }

    import Extractor.modules.eduteria_pro_next_topper as eduteria

    monkeypatch.setattr(eduteria, "_get_json", get_json)
    lines, skipped = asyncio.run(
        _course_links(None, asyncio.Semaphore(1), "42892")
    )

    assert lines == [
        "[Physics] (Waves) Lecture 1: https://cdn.example/video.m3u8",
        "[Physics] (Waves) Lecture 2: https://cdn.example/video.m3u8",
    ]
    assert skipped == 0
    assert [
        call for call in calls if call[0] == eduteria.VIDEO_URL
    ] == [
        (eduteria.VIDEO_URL, {"id": "video-1"}),
        (eduteria.VIDEO_URL, {"id": "video-locked"}),
    ]
