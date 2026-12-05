import asyncio
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import Extractor.modules.unacademy_course_name as unacademy


def test_normalizes_teachers_and_courses_without_duplicates():
    teachers = unacademy._normalize_teachers(
        [
            {
                "first_name": "Ravi",
                "last_name": "Kumar",
                "username": "ravi09",
                "topics_display": "Quantitative Aptitude",
            },
            {"first_name": "Duplicate", "username": "RAVI09"},
            {"first_name": "No Username"},
        ]
    )
    courses = unacademy._normalize_courses(
        [
            {"uid": "BURLYKYM", "name": "Arithmetic", "permalink": "https://course"},
            {"uid": "BURLYKYM", "name": "Duplicate"},
            {"uid": "", "name": "No UID"},
        ]
    )

    assert teachers == [
        {
            "username": "ravi09",
            "name": "Ravi Kumar",
            "topic": "Quantitative Aptitude",
        }
    ]
    assert courses == [
        {"uid": "BURLYKYM", "name": "Arithmetic", "url": "https://course"}
    ]


def test_selects_by_number_identifier_or_name():
    items = [
        {"uid": "XNDUS", "name": "CAT"},
        {"uid": "YOTUH", "name": "NEET UG"},
    ]

    assert unacademy._select_item(items, "2", "uid") == items[1]
    assert unacademy._select_item(items, "XNDUS", "uid") == items[0]
    assert unacademy._select_item(items, "cat", "uid") == items[0]
    assert unacademy._select_item(items, "unknown", "uid") is None


def test_parses_direct_unacademy_course_url():
    url = (
        "https://unacademy.com/course/"
        "comprehensive-course-on-environment-ecology-257/NOPCSR1F"
    )

    assert unacademy._course_from_url(url) == {
        "uid": "NOPCSR1F",
        "name": "Comprehensive Course On Environment Ecology",
        "url": url,
    }


def test_rejects_non_course_or_non_unacademy_urls():
    assert (
        unacademy._course_from_url("https://example.com/course/course-name/NOPCSR1F")
        is None
    )
    assert (
        unacademy._course_from_url(
            "https://unacademy.com/lesson/course-name/NOPCSR1F"
        )
        is None
    )
    assert (
        unacademy._course_from_url(
            "http://unacademy.com/course/course-name/NOPCSR1F"
        )
        is None
    )


def test_direct_course_url_does_not_require_a_teacher_selection(monkeypatch):
    class FakeStatus:
        def __init__(self):
            self.edits = []
            self.deleted = False

        async def edit_text(self, text, **kwargs):
            self.edits.append(text)

        async def delete(self):
            self.deleted = True

    class FakeMessage:
        chat = type("Chat", (), {"id": 123})()

        def __init__(self):
            self.status_messages = []
            self.replies = []

        async def reply_text(self, text, **kwargs):
            status = FakeStatus()
            status.edits.append(text)
            self.status_messages.append(status)
            return status

        async def reply_document(self, **kwargs):
            self.replies.append(kwargs)

    class FakeSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    class FakeConnector:
        def __init__(self, **kwargs):
            pass

    message = FakeMessage()
    url = (
        "https://unacademy.com/course/"
        "comprehensive-course-on-environment-ecology-257/NOPCSR1F"
    )

    async def ask_selection(*args, **kwargs):
        return url

    async def fetch_pages(*args, **kwargs):
        return []

    monkeypatch.setattr(unacademy.aiohttp, "TCPConnector", FakeConnector)
    monkeypatch.setattr(
        unacademy.aiohttp,
        "ClientSession",
        lambda **kwargs: FakeSession(),
    )
    monkeypatch.setattr(unacademy, "_ask_selection", ask_selection)
    monkeypatch.setattr(unacademy, "_fetch_pages", fetch_pages)

    asyncio.run(
        unacademy.process_unacademy_course_name(
            None,
            message,
            1,
        )
    )

    assert any(
        "Official Unacademy course page" in edit
        for status in message.status_messages
        for edit in status.edits
    )
    assert not message.replies


def test_selects_multiple_items_by_comma_separated_numbers():
    items = [
        {"uid": "first", "name": "First"},
        {"uid": "second", "name": "Second"},
        {"uid": "third", "name": "Third"},
        {"uid": "fourth", "name": "Fourth"},
    ]

    assert unacademy._select_items(items, "1, 2,4,2", "uid") == [
        items[0],
        items[1],
        items[3],
    ]
    assert unacademy._select_items(items, "1,,4", "uid") is None
    assert unacademy._select_items(items, "1,5", "uid") is None


def test_lists_public_lessons_and_notes_with_downloadable_webm_urls():
    entries = [
        {
            "value": {
                "title": "Allowed",
                "for_plus": True,
                "relative_link": "/lesson/allowed/R3C0RD1NG9",
                "live_class": {
                    "video_url": (
                        "https://player.uacdn.net/liveweb/v4034/index.html"
                        "?replay=true&uid=A1B2C3D4E5F6G7H8I9J0&chat_id=R3C0RD1NG9"
                    ),
                    "slides_pdf": {
                        "no_annotation": "https://cdn.example/allowed.pdf"
                    },
                },
            }
        },
        {
            "value": {
                "title": "Plus lesson",
                "for_plus": True,
                "is_downloadable": False,
                "relative_link": "/lesson/plus/PLUSV1D30",
                "live_class": {
                    "video_url": (
                        "https://player.uacdn.net/liveweb/v4034/index.html"
                        "?replay=true&uid=K1L2M3N4O5P6Q7R8S9T0&chat_id=PLUSV1D30"
                    ),
                    "slides_pdf": {
                        "no_annotation": "https://cdn.example/plus.pdf"
                    },
                },
            }
        },
        {
            "value": {
                "title": "Not downloadable",
                "for_plus": False,
                "is_downloadable": False,
                "relative_link": "/lesson/not-downloadable/LOCK3DV1D30",
                "live_class": {
                    "video_url": (
                        "https://player.uacdn.net/liveweb/v4034/index.html"
                        "?replay=true&uid=U1V2W3X4Y5Z6A7B8C9D0&chat_id=LOCK3DV1D30"
                    ),
                    "slides_pdf": {
                        "no_annotation": "https://cdn.example/locked.pdf"
                    },
                },
            }
        },
        {
            "value": {
                "title": "Private",
                "is_public": False,
                "for_plus": False,
                "is_downloadable": True,
                "relative_link": "/lesson/private/PR1VAT3V1D",
                "live_class": {
                    "video_url": "https://player.uacdn.net/liveweb/",
                },
            }
        },
    ]

    lines, videos, notes = unacademy._course_lines(
        entries,
        "Teacher Name",
        "Course Name",
    )

    assert lines == [
        "[ Teacher Name ] (Course Name) video Allowed: "
        "https://uamedia.uacdn.net/lesson-raw/"
        "A1B2C3D4E5F6G7H8I9J0/output.webm",
        "[ Teacher Name ] (Course Name) Class Notes Allowed: "
        "https://cdn.example/allowed.pdf",
        "[ Teacher Name ] (Course Name) video Plus lesson: "
        "https://uamedia.uacdn.net/lesson-raw/"
        "K1L2M3N4O5P6Q7R8S9T0/output.webm",
        "[ Teacher Name ] (Course Name) Class Notes Plus lesson: "
        "https://cdn.example/plus.pdf",
        "[ Teacher Name ] (Course Name) video Not downloadable: "
        "https://uamedia.uacdn.net/lesson-raw/"
        "U1V2W3X4Y5Z6A7B8C9D0/output.webm",
        "[ Teacher Name ] (Course Name) Class Notes Not downloadable: "
        "https://cdn.example/locked.pdf",
    ]
    assert (videos, notes) == (3, 3)


def test_ignores_non_unacademy_lesson_permalink():
    lines, videos, notes = unacademy._course_lines(
        [
            {
                "value": {
                    "title": "External",
                    "is_public": True,
                    "permalink": "https://not-unacademy.example/lesson",
                    "live_class": {},
                }
            }
        ],
        "Teacher",
        "Course",
    )

    assert lines == []
    assert (videos, notes) == (0, 0)


def test_builds_webm_for_downloadable_video_and_pdf_urls():
    lines, videos, notes = unacademy._course_lines(
        [
            {
                "value": {
                    "title": "Recorded lesson",
                    "relative_link": "/lesson/recorded/R3C0RD1NG9",
                    "live_class": {
                        "video_url": (
                            "https://player.uacdn.net/liveweb/v4034/index.html"
                            "?replay=true&uid=E1F2G3H4I5J6K7L8M9N0&chat_id=R3C0RD1NG9"
                        ),
                        "slides_pdf": {
                            "no_annotation": "https://player.uacdn.net/slides_pdf/RECUID123456789012345/notes.pdf",
                            "with_annotation": "https://player.uacdn.net/slides_pdf/RECUID123456789012345/annotated.pdf",
                        },
                    },
                }
            }
        ],
        "Teacher",
        "Course",
    )

    assert lines[0] == (
        "[ Teacher ] (Course) video Recorded lesson: "
        "https://uamedia.uacdn.net/lesson-raw/"
        "E1F2G3H4I5J6K7L8M9N0/output.webm"
    )
    assert lines[1] == (
        "[ Teacher ] (Course) Class Notes Recorded lesson: "
        "https://player.uacdn.net/slides_pdf/RECUID123456789012345/notes.pdf"
    )
    assert lines[2] == (
        "[ Teacher ] (Course) Class Notes Recorded lesson: "
        "https://player.uacdn.net/slides_pdf/RECUID123456789012345/annotated.pdf"
    )
    assert (videos, notes) == (1, 2)


def test_fetches_all_pages_using_next_offset(monkeypatch):
    requests = []

    async def get_json(session, semaphore, url):
        requests.append(url)
        if "offset=0" in url:
            return {
                "count": 2,
                "next": "https://api.unacademy.com/?limit=1&offset=1",
                "results": [{"uid": "first"}],
            }
        return {"count": 2, "next": None, "results": [{"uid": "second"}]}

    monkeypatch.setattr(unacademy, "_get_json", get_json)
    results = asyncio.run(
        unacademy._fetch_pages(
            None,
            asyncio.Semaphore(1),
            "lectures",
            uid="course",
        )
    )

    assert [item["uid"] for item in results] == ["first", "second"]
    assert "action=lectures" in requests[0]
    assert "uid=course" in requests[0]
    assert "offset=1" in requests[1]


def test_uses_site_goal_catalogue_and_selection_lists():
    assert unacademy.GOALS["XNDUS"] == "CAT"
    assert len(unacademy.GOALS) >= 50
    output = unacademy._selection_file(
        "Teachers",
        [{"username": "ravi09", "name": "Ravi Kumar"}],
        "username",
        "teachers.txt",
    )

    assert output.name == "teachers.txt"
    assert output.getvalue().decode() == "Teachers\n\n1. Ravi Kumar — ravi09"
