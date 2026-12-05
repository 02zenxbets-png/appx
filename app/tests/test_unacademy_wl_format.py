import asyncio
from datetime import datetime, timezone
from pathlib import Path
import sys
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from Extractor.modules.unacademy_wl import (
    _build_urls,
    _fetch_batch_info,
    _fetch_schedule,
    _format_batch_caption,
)


def test_batch_caption_matches_pw_login_layout_with_price_fallback():
    caption = _format_batch_caption(
        "Udaan & GATE <2027>",
        "I4JZ9YZJ",
        "",
        12,
        8,
        True,
    )

    assert caption == (
        "<code>Unacademy Pro - Udaan &amp; GATE &lt;2027&gt;</code>\n\n"
        "🆔 Batch ID : <code>I4JZ9YZJ</code>\n\n"
        "💸 Price : <code>N/A</code>\n\n"
        "🎬 Videos: 12 | 📁 Docs: 8 🖼️"
    )


def test_fetch_batch_info_uses_name_from_batch_page_data(monkeypatch):
    async def api_json(session, url):
        return None

    async def fetch_html(url):
        assert url == "https://unacademy.com/batch/course-slug/BATCH01"
        return (
            "<title>Slug-derived title | Unacademy</title>"
            '<script id="__NEXT_DATA__" type="application/json">'
            '{"props":{"pageProps":{"fallbackData":{"batchDetails":'
            '{"name":"Proper API Batch Name"}}}}}</script>'
        )

    monkeypatch.setattr("Extractor.modules.unacademy_wl._api_json", api_json)
    monkeypatch.setattr("Extractor.modules.unacademy_wl._fetch_html", fetch_html)

    title, price = asyncio.run(
        _fetch_batch_info(None, "BATCH01", "course-slug")
    )

    assert title == "Proper API Batch Name"
    assert price == ""


def test_fetch_schedule_paginates_past_classes_and_deduplicates_uids(monkeypatch):
    calls = []

    def item(rank, uid):
        return {
            "rank": rank,
            "properties": {
                "uid": uid,
                "name": f"Class {uid}",
                "live_at": "2025-02-01T12:00:00Z",
            },
            "topic_groups": [{"name": "Polity"}],
        }

    async def api_json(session, url):
        params = parse_qs(urlparse(url).query)
        past = params["past"][0]
        rank = int(params["rank"][0])
        calls.append((past, rank))
        if past == "False":
            return {"results": [item(1, "CURR0001")]}
        if rank == 999999:
            return {"results": [item(i, f"PAST{i:04d}") for i in range(101, 151)]}
        if rank == 100:
            return {"results": [item(99, "PAST0101"), item(100, "PAST0151")]}
        raise AssertionError(f"Unexpected past rank cursor: {rank}")

    monkeypatch.setattr("Extractor.modules.unacademy_wl._api_json", api_json)
    lessons = asyncio.run(_fetch_schedule(None, "XHFZ4IRU"))

    assert calls == [("False", 1), ("True", 999999), ("True", 100)]
    assert len(lessons) == 52
    assert len({lesson["class_uid"] for lesson in lessons}) == 52
    assert sum(lesson["class_uid"] == "PAST0101" for lesson in lessons) == 1


def test_build_urls_uses_pw_pro_content_line_format():
    lessons = [
        {
            "is_past": True,
            "section": "Polity",
            "class_uid": "VQRLODO6",
            "title": "Directive Principles",
            "live_at": datetime(2025, 2, 1, 12, tzinfo=timezone.utc),
            "rec_uid": "ABCDEFGHIJKLMNOPQRST",
        }
    ]

    lines, video_count, pdf_count, no_recording = _build_urls(
        lessons,
        {"VQRLODO6": "ABCDEFGHIJKLMNOPQRST"},
        {
            "ABCDEFGHIJKLMNOPQRST": [
                (
                    "notes.pdf",
                    "https://player.uacdn.net/slides_pdf/ABCDEFGHIJKLMNOPQRST/notes.pdf",
                )
            ]
        },
    )

    assert lines == [
        "[ Polity ] (Directive Principles) Directive Principles 2025-02-01 : "
        "https://uamedia.uacdn.net/lesson-raw/ABCDEFGHIJKLMNOPQRST/output.webm",
        "[ Polity ] (Directive Principles) Directive Principles 2025-02-01 : "
        "https://player.uacdn.net/slides_pdf/ABCDEFGHIJKLMNOPQRST/notes.pdf",
    ]
    assert (video_count, pdf_count, no_recording) == (1, 1, [])


def test_build_urls_groups_chapters_and_orders_numbered_lessons():
    lessons = [
        {
            "is_past": True,
            "section": "Chemistry",
            "class_uid": "CHAP1P1",
            "title": "L-01 | Chapter One",
            "live_at": datetime(2026, 4, 15, tzinfo=timezone.utc),
        },
        {
            "is_past": True,
            "section": "Chemistry",
            "class_uid": "CHAP2P1",
            "title": "Chapter Two - Part 1",
            "live_at": datetime(2026, 4, 16, tzinfo=timezone.utc),
        },
        {
            "is_past": True,
            "section": "Chemistry",
            "class_uid": "CHAP1P3",
            "title": "L-03 | Chapter One",
            "live_at": datetime(2026, 4, 17, tzinfo=timezone.utc),
        },
        {
            "is_past": True,
            "section": "Chemistry",
            "class_uid": "CHAP2P2",
            "title": "Chapter Two - Part 2",
            "live_at": datetime(2026, 4, 18, tzinfo=timezone.utc),
        },
        {
            "is_past": True,
            "section": "Chemistry",
            "class_uid": "CHAP1P2",
            "title": "L-02 | Chapter One",
            "live_at": datetime(2026, 4, 19, tzinfo=timezone.utc),
        },
    ]
    class_to_rec = {lesson["class_uid"]: lesson["class_uid"] for lesson in lessons}

    lines, video_count, pdf_count, no_recording = _build_urls(
        lessons, class_to_rec, {}
    )

    assert [line.rsplit("/", 2)[-2] for line in lines[::3]] == [
        "CHAP1P1",
        "CHAP1P2",
        "CHAP1P3",
        "CHAP2P1",
        "CHAP2P2",
    ]
    assert video_count == 5
    assert pdf_count == 10
    assert no_recording == []


def test_build_urls_orders_parenthesized_and_roman_part_titles():
    titles = [
        ("BASIC001", "Basic Counting principles (Part-1)"),
        ("SPATIAL1", "Spatial Aptitude Part I"),
        ("BASIC003", "Basic Counting Principles (Part-3)"),
        ("SPATIAL3", "Spatial Aptitude Part III"),
        ("BASIC002", "Basic Counting principles (Part-2)"),
        ("SPATIAL2", "Spatial Aptitude Part II"),
    ]
    lessons = [
        {
            "is_past": True,
            "section": "CS & IT",
            "class_uid": uid,
            "title": title,
            "live_at": datetime(2026, 2, day, tzinfo=timezone.utc),
        }
        for day, (uid, title) in enumerate(titles, 1)
    ]
    class_to_rec = {lesson["class_uid"]: lesson["class_uid"] for lesson in lessons}

    lines, *_ = _build_urls(lessons, class_to_rec, {})

    assert [line.rsplit("/", 2)[-2] for line in lines[::3]] == [
        "BASIC001",
        "BASIC002",
        "BASIC003",
        "SPATIAL1",
        "SPATIAL2",
        "SPATIAL3",
    ]