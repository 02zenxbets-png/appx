import asyncio
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import Extractor.modules.kgs_2_0_pro as kgs_2_0_pro


def test_normalizes_public_kgs_batch_list():
    batches = kgs_2_0_pro._normalize_kgs_batches(
        [
            {
                "id": 1159,
                "title": "Super TET",
                "image_thumb": "https://img.example/thumb.jpg",
                "image_large": "https://img.example/large.jpg",
                "start_at": "2026-02-10",
            },
            {"id": 1159, "title": "Duplicate"},
            {"id": 1160, "title": "Second"},
            {"id": None, "title": "Missing ID"},
        ]
    )

    assert batches == [
        {
            "id": "1159",
            "title": "Super TET",
            "thumbnail": "https://img.example/large.jpg",
            "started": "2026-02-10",
        },
        {"id": "1160", "title": "Second", "thumbnail": "", "started": ""},
    ]


def test_kgs_batch_list_ends_with_all_comma_separated_ids():
    lines = kgs_2_0_pro._format_kgs_batch_list([
        {"id": "1159", "title": "Super TET"},
        {"id": "1160", "title": "Second"},
    ])

    assert lines[-2] == "ALL BATCH IDS (comma-separated):"
    assert lines[-1] == "1159,1160"


def test_builds_kgs_caption_with_date_and_linked_thumbnail_emoji():
    caption = kgs_2_0_pro._build_caption(
        "Class 11 <Offline>",
        "982",
        "2026-02-10",
        33,
        107,
        "https://img.example/batch.jpg?a=1&b=2",
    )

    assert caption == (
        "<code>KGS Pro - Class 11 &lt;Offline&gt;</code>\n\n"
        "🆔 Batch ID : <code>982</code>\n\n"
        "💫 Started : <code>2026-02-10</code>\n\n"
        '🎬 Videos: 33 | 📁 Docs: 107 | '
        '<a href="https://img.example/batch.jpg?a=1&amp;b=2">🖼</a>'
    )


def test_appends_selected_batch_thumbnail_as_the_final_txt_line():
    thumbnail_url = "https://img.example/selected-batch.jpg"
    output = kgs_2_0_pro._append_batch_thumbnail(
        [
            "[English] Lecture: https://video/lecture.mp4",
            "[English] Notes: https://cdn/notes.pdf",
        ],
        thumbnail_url,
    )

    assert output == [
        "[English] Lecture: https://video/lecture.mp4",
        "[English] Notes: https://cdn/notes.pdf",
        f"batch thumbnail: {thumbnail_url}",
    ]


def test_uses_kgs_gamma_api_for_classroom_requests(monkeypatch):
    async def fetch_json(session, semaphore, url):
        assert url == "https://kgs-gamma.vercel.app/api/classroom/1224"
        return {"classroom": [{"id": 15314, "name": "Polity By Himanshu Sir"}]}

    monkeypatch.setattr(kgs_2_0_pro, "_get_json", fetch_json)
    classrooms = asyncio.run(
        kgs_2_0_pro._fetch_classrooms(None, asyncio.Semaphore(1), "1224")
    )

    assert classrooms == [{"id": 15314, "name": "Polity By Himanshu Sir"}]


def test_restarts_entire_batch_on_fallback_when_primary_fails(monkeypatch):
    requested_urls = []

    async def fetch_json(session, semaphore, url):
        requested_urls.append(url)
        path = url.removeprefix(kgs_2_0_pro.KGS_API).removeprefix(
            kgs_2_0_pro.KGS_FALLBACK_API
        )
        if url.startswith(kgs_2_0_pro.KGS_API) and path == "/lesson/10":
            raise RuntimeError("primary API unavailable")
        if path == "/classroom/1159":
            return {"classroom": [{"id": 10, "name": "English"}]}
        if path == "/lesson/10":
            return {"videos": [{"id": 20, "name": "Lecture"}], "notes": []}
        if path == "/video/20":
            return {"video_url": "https://cdn.example/lecture.mp4"}
        raise AssertionError(f"Unexpected API URL: {url}")

    monkeypatch.setattr(kgs_2_0_pro, "_get_json", fetch_json)
    lines, videos, pdfs = asyncio.run(
        kgs_2_0_pro._extract_batch_with_fallback(
            None, asyncio.Semaphore(1), "1159"
        )
    )

    assert requested_urls == [
        "https://kgs-gamma.vercel.app/api/classroom/1159",
        "https://kgs-gamma.vercel.app/api/lesson/10",
        "https://studyapkmodkgs.vercel.app/api/classroom/1159",
        "https://studyapkmodkgs.vercel.app/api/lesson/10",
        "https://studyapkmodkgs.vercel.app/api/video/20",
    ]
    assert lines == ["[English] Lecture : https://cdn.example/lecture.mp4"]
    assert (videos, pdfs) == (1, 0)


def test_uses_fallback_kgs_api_when_primary_payload_is_invalid(monkeypatch):
    requested_urls = []

    async def fetch_json(session, semaphore, url):
        requested_urls.append(url)
        if url.startswith(kgs_2_0_pro.KGS_API):
            return {"error": "invalid classroom response"}
        return {"classroom": []}

    monkeypatch.setattr(kgs_2_0_pro, "_get_json", fetch_json)
    classrooms = asyncio.run(
        kgs_2_0_pro._extract_batch_with_fallback(
            None, asyncio.Semaphore(1), "1224"
        )
    )

    assert requested_urls == [
        "https://kgs-gamma.vercel.app/api/classroom/1224",
        "https://studyapkmodkgs.vercel.app/api/classroom/1224",
    ]
    assert classrooms == ([], 0, 0)


def test_prefers_kgs_video_urls_in_requested_order():
    preferred_cases = [
        (
            {
                "m3u8_url": "https://cdn.example/video.m3u8",
                "mp4_url": "https://cdn.example/video.mp4",
                "yt_url": "https://youtube.example/video",
            },
            "https://cdn.example/video.m3u8",
        ),
        (
            {
                "m3u8_url": "",
                "mp4_url": "https://cdn.example/video.mp4",
                "yt_url": "https://youtube.example/video",
            },
            "https://cdn.example/video.mp4",
        ),
        (
            {
                "m3u8_url": "",
                "mp4_url": "",
                "yt_url": "https://youtube.example/video",
            },
            "https://youtube.example/video",
        ),
        (
            {"video_url": "https://legacy.example/video.mp4"},
            "https://legacy.example/video.mp4",
        ),
    ]

    for detail, expected_url in preferred_cases:
        assert kgs_2_0_pro._preferred_video_url(detail) == expected_url


def test_sorts_lectures_ascending_and_keeps_each_pdf_attached(monkeypatch):
    async def fetch_json(session, semaphore, path, *, api_base):
        if path == "/classroom/1159":
            return {
                "classroom": [
                    {"id": 14393, "name": "English"},
                ]
            }
        if path == "/lesson/14393":
            return {
                "videos": [
                    {"id": 708200, "name": "Lecture - 20", "pdfs": []},
                    {
                        "id": 708966,
                        "name": "Lecture - 19",
                        "pdfs": [{"title": "Lecture notes", "url": "https://cdn/notes.pdf"}],
                    },
                    {"id": 708217, "name": "Lecture - 18", "pdfs": []},
                ],
                "notes": [
                    {"id": 698471, "name": "PDF NOTES - Prepositions", "type": "pdf"}
                ],
            }
        if path == "/video/708966":
            return {
                "hd_video_url": "https://youtube/lecture19",
                "video_url": "https://video/lecture19.mp4",
                "pdfs": [{"title": "Lecture notes", "url": "https://cdn/notes.pdf"}],
            }
        if path == "/video/708217":
            return {
                "hd_video_url": "https://youtube/lecture18",
                "video_url": "https://video/lecture18.mp4",
                "pdfs": None,
            }
        if path == "/video/708200":
            return {
                "hd_video_url": "https://youtube/lecture20",
                "video_url": "https://video/lecture20.mp4",
                "pdfs": None,
            }
        if path == "/video/698471":
            return {"m3u8_url": "", "mp4_url": "https://cdn/prepositions.pdf"}
        raise AssertionError(f"Unexpected API path: {path}")

    monkeypatch.setattr(kgs_2_0_pro, "_fetch_json", fetch_json)
    lines, videos, pdfs = asyncio.run(
        kgs_2_0_pro._extract_batch_lines(
            None,
            asyncio.Semaphore(5),
            "1159",
        )
    )

    assert lines == [
        "[English] Lecture - 18 : https://video/lecture18.mp4 & https://youtube/lecture18",
        "[English] Lecture - 19 : https://video/lecture19.mp4 & https://youtube/lecture19",
        "[English] Lecture notes: https://cdn/notes.pdf",
        "[English] Lecture - 20 : https://video/lecture20.mp4 & https://youtube/lecture20",
        "[English] PDF NOTES - Prepositions: https://cdn/prepositions.pdf",
    ]
    assert (videos, pdfs) == (3, 2)


def test_reverses_api_order_without_parsing_titles(monkeypatch):
    async def fetch_json(session, semaphore, path, *, api_base):
        if path == "/classroom/1159":
            return {"classroom": [{"id": 14393, "name": "History"}]}
        if path == "/lesson/14393":
            return {
                "videos": [
                    {"id": 4, "name": "Fundamental Rights"},
                    {"id": 3, "name": "Constitution"},
                    {"id": 2, "name": "Polity Basics"},
                    {"id": 1, "name": "Introduction"},
                ],
                "notes": [],
            }
        if path.startswith("/video/"):
            item_id = path.rsplit("/", 1)[-1]
            return {"video_url": f"https://video/chapter-{item_id}.mp4"}
        raise AssertionError(f"Unexpected API path: {path}")

    monkeypatch.setattr(kgs_2_0_pro, "_fetch_json", fetch_json)
    lines, videos, pdfs = asyncio.run(
        kgs_2_0_pro._extract_batch_lines(
            None,
            asyncio.Semaphore(5),
            "1159",
        )
    )

    assert lines == [
        "[History] Introduction : https://video/chapter-1.mp4",
        "[History] Polity Basics : https://video/chapter-2.mp4",
        "[History] Constitution : https://video/chapter-3.mp4",
        "[History] Fundamental Rights : https://video/chapter-4.mp4",
    ]
    assert (videos, pdfs) == (4, 0)


def test_continues_when_one_classroom_lesson_fails(monkeypatch, caplog):
    async def fetch_json(session, semaphore, path, *, api_base):
        if path == "/classroom/1159":
            return {
                "classroom": [
                    {"id": 1, "name": "Unavailable"},
                    {"id": 2, "name": "Available"},
                    {"id": 3, "name": "Next Subject"},
                ]
            }
        if path == "/lesson/1":
            raise RuntimeError("temporary API error")
        if path == "/lesson/2":
            return {
                "videos": [{"id": 10, "name": "Lecture"}],
                "notes": [],
            }
        if path == "/lesson/3":
            return {
                "videos": [{"id": 11, "name": "Next lecture"}],
                "notes": [],
            }
        if path == "/video/10":
            return {
                "hd_video_url": "https://youtube/available",
                "video_url": "https://video/available.mp4",
            }
        if path == "/video/11":
            return {"video_url": "https://video/next.mp4"}
        raise AssertionError(f"Unexpected API path: {path}")

    monkeypatch.setattr(kgs_2_0_pro, "_fetch_json", fetch_json)
    lines, videos, pdfs = asyncio.run(
        kgs_2_0_pro._extract_batch_lines(
            None,
            asyncio.Semaphore(5),
            "1159",
        )
    )

    assert lines == [
        "[Available] Lecture : https://video/available.mp4 & https://youtube/available",
        "[Next Subject] Next lecture : https://video/next.mp4",
    ]
    assert (videos, pdfs) == (2, 0)
    assert "Could not fetch a KGS classroom lesson" in caplog.text


def test_fetches_all_lesson_details_concurrently_and_keeps_subject_order(monkeypatch):
    detail_barrier = asyncio.Event()
    active_details = 0
    max_active_details = 0

    async def fetch_json(session, semaphore, path, *, api_base):
        nonlocal active_details, max_active_details
        if path == "/classroom/1159":
            return {
                "classroom": [
                    {"id": 1, "name": "First"},
                    {"id": 2, "name": "Second"},
                ]
            }
        if path == "/lesson/1":
            return {
                "videos": [{"id": 10, "name": "Lecture 1"}],
                "notes": [{"id": 11, "name": "PDF NOTES 1"}],
            }
        if path == "/lesson/2":
            return {
                "videos": [{"id": 20, "name": "Lecture 2"}],
                "notes": [{"id": 21, "name": "PDF NOTES 2"}],
            }
        if path.startswith("/video/"):
            item_id = path.rsplit("/", 1)[-1]
            active_details += 1
            max_active_details = max(max_active_details, active_details)
            if active_details == 4:
                detail_barrier.set()
            try:
                await asyncio.wait_for(detail_barrier.wait(), timeout=1)
                return {
                    "video_url": f"https://cdn/{item_id}.pdf"
                    if item_id in {"11", "21"}
                    else f"https://cdn/{item_id}.mp4"
                }
            finally:
                active_details -= 1
        raise AssertionError(f"Unexpected API path: {path}")

    monkeypatch.setattr(kgs_2_0_pro, "_fetch_json", fetch_json)
    lines, videos, pdfs = asyncio.run(
        kgs_2_0_pro._extract_batch_lines(
            None,
            asyncio.Semaphore(5),
            "1159",
        )
    )

    assert lines == [
        "[First] Lecture 1 : https://cdn/10.mp4",
        "[First] PDF NOTES 1: https://cdn/11.pdf",
        "[Second] Lecture 2 : https://cdn/20.mp4",
        "[Second] PDF NOTES 2: https://cdn/21.pdf",
    ]
    assert (videos, pdfs) == (2, 2)
    assert max_active_details == 4
