import asyncio
import sys
from io import BytesIO
from pathlib import Path
import zipfile

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import Extractor.modules.next_topper_pro as next_topper_pro
from Extractor.modules.next_topper_pro import (
    _batch_list_filename,
    _content_detail_link,
    _find_nested_value,
    _normalize_batches,
    _select_batches,
)


def test_batch_list_filename_uses_app_name_for_next_topper_and_mission_jeet():
    assert _batch_list_filename("KGS 2.0 Pro") == "All KGS Batches.txt"
    assert _batch_list_filename("Next Topper Pro") == (
        "All Next Topper Pro Batches.txt"
    )
    assert _batch_list_filename("Mission Jeet Pro") == (
        "All Mission Jeet Pro Batches.txt"
    )


def test_normalizes_new_and_old_batches_without_duplicate_ids():
    batches = _normalize_batches(
        {
            "new": [
                {"id": 107, "title": "Batch A", "thumbnail": "https://img/a.jpg"},
                {"id": 108, "title": "Batch B"},
            ],
            "old": [{"id": 107, "title": "Duplicate"}],
        }
    )

    assert [batch["id"] for batch in batches] == ["107", "108"]
    assert batches[0]["thumbnail"] == "https://img/a.jpg"


def test_mission_jeet_fixed_batch_names_are_loaded_from_details(monkeypatch):
    from Extractor.modules.mission_jeet_pro import (
        MISSION_JEET_API,
        MISSION_JEET_BATCH_IDS,
    )

    calls = []

    async def fetch_details(session, semaphore, course_id, api_base, rc):
        calls.append((course_id, api_base, rc))
        return {
            "data": [
                {
                    "data": [
                        {
                            "layout_data": [
                                {
                                    "id": int(course_id),
                                    "title": f"Mission batch {course_id}",
                                    "thumbnail": f"https://img/{course_id}.jpg",
                                }
                            ]
                        }
                    ]
                }
            ]
        }

    monkeypatch.setattr(
        next_topper_pro, "_fetch_batch_details", fetch_details
    )
    batches = asyncio.run(
        next_topper_pro._fetch_fixed_batches(
            None,
            asyncio.Semaphore(4),
            MISSION_JEET_BATCH_IDS,
            MISSION_JEET_API,
            None,
        )
    )

    assert [batch["id"] for batch in batches] == ["152", "151", "185", "184"]
    assert [batch["title"] for batch in batches] == [
        "Mission batch 152",
        "Mission batch 151",
        "Mission batch 185",
        "Mission batch 184",
    ]
    assert all(call[1:] == (MISSION_JEET_API, None) for call in calls)


def test_api_url_can_omit_rc_for_mission_jeet():
    url = next_topper_pro._api_url(
        "https://rolexcoderz.com/MissionJeet/content/api.php",
        {"course_id": "152", "action": "details"},
        None,
    )

    assert url == (
        "https://rolexcoderz.com/MissionJeet/content/api.php"
        "?course_id=152&action=details"
    )


def test_selects_batches_by_id_or_number_and_deduplicates():
    batches = [
        {"id": "107", "title": "Batch A"},
        {"id": "108", "title": "Batch B"},
    ]

    assert _select_batches(batches, "108, 1, 108") == [batches[1], batches[0]]
    assert _select_batches(batches, "all") == batches
    assert _select_batches(batches, "missing") == []


def test_finds_nested_mrp_and_thumbnail_values():
    details = {
        "data": [
            {
                "layout_data": [
                    {
                        "mrp": "3999.00",
                        "thumbnail": "https://img.example/batch.jpg",
                    }
                ]
            }
        ]
    }

    assert _find_nested_value(details, ("mrp",)) == "3999.00"
    assert _find_nested_value(details, ("thumbnail", "image")) == (
        "https://img.example/batch.jpg"
    )


def test_converts_remote_batch_thumbnail_to_telegram_compatible_jpeg():
    original = BytesIO()
    Image.new("RGB", (800, 400), "blue").save(original, format="PNG")

    thumbnail = next_topper_pro._make_document_thumbnail(original.getvalue())

    assert thumbnail is not None
    assert thumbnail.name == "thumbnail.jpg"
    with Image.open(thumbnail) as image:
        assert image.format == "JPEG"
        assert image.width <= 320
        assert image.height <= 320
    assert thumbnail.tell() <= next_topper_pro.MAX_THUMBNAIL_BYTES


def test_ignores_invalid_thumbnail_data():
    assert next_topper_pro._make_document_thumbnail(b"not an image") is None


def test_fetches_remote_thumbnail_without_treating_url_as_local_path():
    image = BytesIO()
    Image.new("RGB", (120, 80), "green").save(image, format="JPEG")

    class FakeContent:
        async def read(self, size):
            return image.getvalue()[:size]

    class FakeResponse:
        status = 200
        content = FakeContent()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

    class FakeSession:
        def __init__(self):
            self.requested_url = None

        def get(self, url):
            self.requested_url = url
            return FakeResponse()

    session = FakeSession()
    thumbnail = asyncio.run(
        next_topper_pro._fetch_document_thumbnail(
            session,
            asyncio.Semaphore(1),
            "https://cdn.example/batch.jpg",
        )
    )

    assert session.requested_url == "https://cdn.example/batch.jpg"
    assert thumbnail is not None
    assert thumbnail.name == "thumbnail.jpg"


def test_identifies_folders_with_no_video_pdf_or_child_folders():
    assert next_topper_pro._is_empty_media_folder(
        {
            "data": {
                "content_counts": {
                    "video": {"free": 0, "paid": 0},
                    "pdf": {"free": 0, "paid": 0},
                    "folders": {"total": 0, "direct": 0},
                }
            }
        }
    )
    assert not next_topper_pro._is_empty_media_folder(
        {
            "data": {
                "content_counts": {
                    "video": {"free": 0, "paid": 0},
                    "pdf": {"free": 0, "paid": 0},
                    "folders": {"total": 2, "direct": 2},
                }
            }
        }
    )
    assert not next_topper_pro._is_empty_media_folder(
        {
            "data": {
                "content_counts": {
                    "video": {"free": 0, "paid": 0},
                    "pdf": {"free": 0, "paid": 0},
                    "test": {"free": 0, "paid": 1},
                    "folders": {"total": 0, "direct": 0},
                }
            }
        }
    )


def test_extracts_only_video_and_pdf_detail_links():
    assert _content_detail_link(
        {"type": "video", "url": "https://cdn.example/lesson.m3u8"}
    ) == ("video", "https://cdn.example/lesson.m3u8")
    assert _content_detail_link(
        {"type": "pdf", "url": "https://cdn.example/notes"}
    ) == ("pdf", "https://cdn.example/notes")
    assert _content_detail_link(
        {"type": "test", "url": "https://cdn.example/test"}
    ) is None


def test_renders_test_questions_options_and_escapes_html():
    test_name, rendered = next_topper_pro._render_test_html(
        {
            "data": {
                "test_name": "Chemistry <Test>",
                "duration_minutes": 45,
                "sections": [
                    {
                        "section_name": "Section A",
                        "questions": [
                            {
                                "question_order": 1,
                                "correct_option": "option_a",
                                "languages": {
                                    "english": {
                                        "question_text": "<script>alert(1)</script>",
                                        "option_a": "A < B",
                                        "option_b": "Option B",
                                    }
                                },
                            }
                        ],
                    }
                ],
            }
        },
        "Chemistry",
        "Basic Concepts",
    )

    assert test_name == "Chemistry <Test>"
    assert "<h1>Chemistry &lt;Test&gt;</h1>" in rendered
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in rendered
    assert "<script>alert(1)</script>" not in rendered
    assert "A &lt; B" in rendered
    assert "Question 1" in rendered
    assert 'type="radio"' in rendered
    assert 'data-duration-seconds="2700"' in rendered
    assert 'data-correct="A"' in rendered
    assert "Submit test" in rendered
    assert "setInterval" in rendered


def test_uses_test_duration_metadata_and_default_duration():
    assert next_topper_pro._test_duration_seconds({"duration": "01:30:00"}) == 5400
    assert next_topper_pro._test_duration_seconds({}) == 3600


def test_builds_one_zip_with_tests_in_their_batch_folders():
    first = next_topper_pro._TestExport(
        "1", "Test One", "Math", "Algebra", "<html>one</html>"
    )
    second = next_topper_pro._TestExport(
        "2", "Test Two", "Science", "Physics", "<html>two</html>"
    )

    archive = next_topper_pro._build_tests_zip(
        "Next Topper Pro", [("Batch A", first), ("Batch B", second)]
    )

    with zipfile.ZipFile(archive) as zip_file:
        assert zip_file.namelist() == [
            "Batch A/Math - Algebra - Test One - 1.html",
            "Batch B/Science - Physics - Test Two - 2.html",
        ]
        assert zip_file.read(zip_file.namelist()[0]).decode() == "<html>one</html>"
        assert zip_file.read(zip_file.namelist()[1]).decode() == "<html>two</html>"


def test_renders_nested_test_sections():
    _, rendered = next_topper_pro._render_test_html(
        {
            "data": {
                "test_name": "Nested Test",
                "sections": [
                    {
                        "section_name": "Main",
                        "questions": [],
                        "sub_sections": [
                            {
                                "section_name": "Part A",
                                "questions": [
                                    {
                                        "languages": {
                                            "english": {
                                                "question_text": "Nested question",
                                                "option_a": "Option",
                                            }
                                        }
                                    }
                                ],
                            }
                        ],
                    }
                ],
            }
        },
        "Chemistry",
        "",
    )

    assert "<h3>Part A</h3>" in rendered
    assert "Nested question" in rendered


def test_treats_api_data_not_found_as_an_empty_folder(monkeypatch):
    class FakeResponse:
        status = 200

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

        async def json(self, content_type=None):
            return {
                "success": True,
                "responseCode": 404,
                "message": "Data not found",
                "data": None,
            }

    class FakeSession:
        def get(self, url):
            return FakeResponse()

    rows = asyncio.run(
        next_topper_pro._fetch_content_page(
            FakeSession(), asyncio.Semaphore(1), "101", "20301", 1
        )
    )

    assert rows == []


def test_retries_transient_api_responses_with_backoff_without_warning(
    monkeypatch, caplog
):
    class FakeResponse:
        headers = {}

        def __init__(self, status, payload):
            self.status = status
            self.payload = payload

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

        async def json(self, content_type=None):
            return self.payload

    class FakeSession:
        def __init__(self):
            self.responses = [
                FakeResponse(503, {}),
                FakeResponse(200, {"success": True, "data": []}),
            ]

        def get(self, url):
            return self.responses.pop(0)

    async def run_test():
        delays = []

        async def fake_sleep(delay):
            delays.append(delay)

        monkeypatch.setattr(next_topper_pro.asyncio, "sleep", fake_sleep)
        payload = await next_topper_pro._get_json(
            FakeSession(), asyncio.Semaphore(1), "https://api.example.test/content"
        )
        assert payload == {"success": True, "data": []}
        assert delays == [2.5]

    asyncio.run(run_test())
    assert "API request retry" not in caplog.text


def test_recursively_extracts_files_with_subject_and_chapter(monkeypatch):
    content_by_folder = {
        None: [{"type": "folder", "entity_id": "1", "title": "Chemistry"}],
        "1": [{"type": "folder", "entity_id": "2", "title": "Hydrocarbons"}],
        "2": [
            {"type": "folder", "entity_id": "4", "title": "PDF"},
            {"type": "folder", "entity_id": "3", "title": "Video"},
        ],
        "3": [
            {
                "type": "file",
                "entity_id": "5",
                "title": "Lesson 5",
                "data": {"vdc_id": "video-id"},
            },
            *[
                {
                    "type": "file",
                    "entity_id": str(lesson_number),
                    "title": f"Lesson {lesson_number}",
                    "data": {"vdc_id": "video-id"},
                }
                for lesson_number in (4, 3, 2, 1)
            ],
        ],
        "4": [
            {
                "type": "file",
                "entity_id": str(lesson_number + 10),
                "title": f"Hydrocarbons | L{lesson_number}",
            }
            for lesson_number in (5, 4, 3, 2, 1)
        ],
    }

    async def fetch_all_content(
        session, semaphore, course_id, folder_id=None, api_base=None, rc=None
    ):
        return content_by_folder[folder_id]

    async def fetch_content_detail(
        session, semaphore, course_id, item, api_base=None, rc=None
    ):
        if item["entity_id"] in {"1", "2", "3", "4", "5"}:
            return "video", f"https://cdn.example/lesson-{item['title'][-1]}.m3u8"
        return "pdf", f"https://cdn.example/notes-{item['title'][-1]}.pdf"

    monkeypatch.setattr(next_topper_pro, "_fetch_all_content", fetch_all_content)
    monkeypatch.setattr(next_topper_pro, "_fetch_content_detail", fetch_content_detail)

    lines, videos, pdfs, skipped, tests = asyncio.run(
        next_topper_pro._extract_content(
            None, asyncio.Semaphore(4), "107"
        )
    )

    assert lines == [
        *[
            f"[Chemistry] (Hydrocarbons) Lesson {number}: "
            f"https://cdn.example/lesson-{number}.m3u8"
            for number in range(1, 6)
        ],
        *[
            f"[Chemistry] (Hydrocarbons) Hydrocarbons | L{number}: "
            f"https://cdn.example/notes-{number}.pdf"
            for number in range(1, 6)
        ],
    ]
    assert (videos, pdfs, skipped) == (5, 5, 0)
    assert tests == []


def test_groups_flat_subject_video_and_pdf_folders_by_chapter(monkeypatch):
    content_by_folder = {
        None: [{"type": "folder", "entity_id": "subject", "title": "Physics"}],
        "subject": [
            {"type": "folder", "entity_id": "pdfs", "title": "PDF"},
            {"type": "folder", "entity_id": "videos", "title": "Video"},
        ],
        "videos": [
            {"type": "file", "entity_id": "v2", "title": "AC & EM Waves | L2"},
            {"type": "file", "entity_id": "v1", "title": "AC & EM Waves | L1"},
            {"type": "file", "entity_id": "v4", "title": "Electric Charges & Fields"},
            {"type": "file", "entity_id": "v3", "title": "Atom & Nuclei"},
        ],
        "pdfs": [
            {"type": "file", "entity_id": "p2", "title": "AC & EM Waves | L2"},
            {"type": "file", "entity_id": "p1", "title": "AC & EM Waves | L1"},
            {"type": "file", "entity_id": "p4", "title": "Electric Charge & Fields"},
            {"type": "file", "entity_id": "p3", "title": "Atom & Nuclei"},
        ],
    }

    async def fetch_all_content(
        session, semaphore, course_id, folder_id=None, api_base=None, rc=None
    ):
        return content_by_folder[folder_id]

    async def fetch_content_detail(
        session, semaphore, course_id, item, api_base=None, rc=None
    ):
        kind = "video" if item["entity_id"].startswith("v") else "pdf"
        return kind, f"https://cdn.example/{item['entity_id']}"

    monkeypatch.setattr(next_topper_pro, "_fetch_all_content", fetch_all_content)
    monkeypatch.setattr(next_topper_pro, "_fetch_content_detail", fetch_content_detail)

    lines, videos, pdfs, skipped, tests = asyncio.run(
        next_topper_pro._extract_content(
            None, asyncio.Semaphore(4), "122"
        )
    )

    assert lines == [
        "[Physics] (AC & EM Waves) AC & EM Waves | L1: https://cdn.example/v1",
        "[Physics] (AC & EM Waves) AC & EM Waves | L2: https://cdn.example/v2",
        "[Physics] (AC & EM Waves) AC & EM Waves | L1: https://cdn.example/p1",
        "[Physics] (AC & EM Waves) AC & EM Waves | L2: https://cdn.example/p2",
        "[Physics] (Atom & Nuclei) Atom & Nuclei: https://cdn.example/v3",
        "[Physics] (Atom & Nuclei) Atom & Nuclei: https://cdn.example/p3",
        "[Physics] (Electric Charges & Fields) Electric Charges & Fields: "
        "https://cdn.example/v4",
        "[Physics] (Electric Charges & Fields) Electric Charge & Fields: "
        "https://cdn.example/p4",
    ]
    assert (videos, pdfs, skipped) == (4, 4, 0)
    assert tests == []


def test_skips_failed_content_items_without_aborting_subject(monkeypatch):
    content_by_folder = {
        None: [{"type": "folder", "entity_id": "subject", "title": "Physics"}],
        "subject": [{"type": "folder", "entity_id": "videos", "title": "Video"}],
        "videos": [
            {"type": "file", "entity_id": "failed", "title": "Broken lecture"},
            {"type": "file", "entity_id": "good", "title": "Good lecture"},
        ],
    }

    async def fetch_all_content(
        session, semaphore, course_id, folder_id=None, api_base=None, rc=None
    ):
        return content_by_folder[folder_id]

    async def fetch_content_detail(
        session, semaphore, course_id, item, api_base=None, rc=None
    ):
        if item["entity_id"] == "failed":
            raise RuntimeError("temporary API issue")
        return "video", "https://cdn.example/good.m3u8"

    monkeypatch.setattr(next_topper_pro, "_fetch_all_content", fetch_all_content)
    monkeypatch.setattr(next_topper_pro, "_fetch_content_detail", fetch_content_detail)

    lines, videos, pdfs, skipped, tests = asyncio.run(
        next_topper_pro._extract_content(
            None, asyncio.Semaphore(4), "122"
        )
    )

    assert lines == [
        "[Physics] (Good lecture) Good lecture: https://cdn.example/good.m3u8"
    ]
    assert (videos, pdfs, skipped) == (1, 0, 1)
    assert tests == []


def test_extracts_test_items_as_html_documents(monkeypatch):
    content_by_folder = {
        None: [{"type": "folder", "entity_id": "chem", "title": "Chemistry"}],
        "chem": [
            {"type": "folder", "entity_id": "chapter", "title": "Basic Concepts"},
        ],
        "chapter": [
            {
                "type": "test",
                "entity_id": "49",
                "title": "Some Basic Concepts of Chemistry",
                "data": {"id": 49, "test_name": "Some Basic Concepts"},
            }
        ],
    }

    async def fetch_all_content(
        session, semaphore, course_id, folder_id=None, api_base=None, rc=None
    ):
        return content_by_folder[folder_id]

    async def fetch_test_export(
        session, semaphore, item, subject, chapter, api_base=None, rc=None
    ):
        return next_topper_pro._TestExport(
            test_id=str(item["entity_id"]),
            test_name="Some Basic Concepts",
            subject=subject,
            chapter=chapter,
            html_content="<html>test</html>",
        )

    monkeypatch.setattr(next_topper_pro, "_fetch_all_content", fetch_all_content)
    monkeypatch.setattr(next_topper_pro, "_fetch_test_export", fetch_test_export)

    _, videos, pdfs, skipped, tests = asyncio.run(
        next_topper_pro._extract_content(None, asyncio.Semaphore(4), "107")
    )

    assert (videos, pdfs, skipped) == (0, 0, 0)
    assert len(tests) == 1
    assert tests[0].test_id == "49"
    assert tests[0].subject == "Chemistry"
    assert tests[0].chapter == "Basic Concepts"
    assert tests[0].html_content == "<html>test</html>"
