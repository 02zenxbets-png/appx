import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from Extractor.modules.futurekul_pro import (
    _course_classes,
    _normalize_batches,
    _select_batches,
)


def test_normalizes_and_selects_batches_from_both_pages():
    batches = _normalize_batches(
        [
            {
                "state": 200,
                "data": [
                    {"id": "101", "title": "Batch A"},
                    {"id": "102", "title": "Batch B"},
                ],
            },
            {
                "state": 200,
                "data": [
                    {"id": "102", "title": "Duplicate"},
                    {"id": "103", "title": "Batch C"},
                ],
            },
        ]
    )

    assert batches == [
        {"id": "101", "title": "Batch A"},
        {"id": "102", "title": "Batch B"},
        {"id": "103", "title": "Batch C"},
    ]
    assert _select_batches(batches, "103, 1, 103") == [
        batches[2],
        batches[0],
    ]
    assert _select_batches(batches, "all") == batches
    assert _select_batches(batches, "unknown") == []


def test_includes_all_classes_and_groups_each_teacher_together():
    lines = _course_classes(
        {
            "state": 200,
            "data": {
                "free_class": [
                    {
                        "id": "free-1",
                        "teacher_name": "Teacher A",
                        "custom_tag_1": "Math",
                        "class_name": "<p>Class A1</p>",
                        "link": "https://cdn.example/a1.m3u8",
                    },
                    {
                        "id": "free-2",
                        "teacher_name": "Teacher B",
                        "custom_tag_1": "Science",
                        "class_name": "<p>Class B1</p>",
                        "link": "https://cdn.example/b1.m3u8",
                    },
                ],
                "paid_class": [
                    {
                        "topic": "All Classes",
                        "class": [
                            {
                                "id": "paid-1",
                                "teacher_name": "Teacher A",
                                "custom_tag_1": "Math",
                                "class_name": "<p>Class A2</p>",
                                "link": "https://cdn.example/a2.m3u8",
                            },
                            {
                                "id": "paid-2",
                                "teacher_name": "Teacher C",
                                "custom_tag_1": "Polity",
                                "class_name": "<p>Class C1</p>",
                                "link": "https://cdn.example/c1.m3u8",
                            },
                        ],
                    }
                ],
            },
        }
    )

    assert lines == [
        "[ Teacher A ] ( Math ) Class A1 : https://cdn.example/a1.m3u8",
        "[ Teacher A ] ( Math ) Class A2 : https://cdn.example/a2.m3u8",
        "[ Teacher B ] ( Science ) Class B1 : https://cdn.example/b1.m3u8",
        "[ Teacher C ] ( Polity ) Class C1 : https://cdn.example/c1.m3u8",
    ]


def test_skips_classes_without_video_url_and_removes_duplicate_class_ids():
    lines = _course_classes(
        {
            "data": {
                "free_class": [
                    {
                        "id": "1",
                        "teacher_name": "Teacher",
                        "custom_tag_1": "Tag",
                        "class_name": "Class",
                        "link": "https://cdn.example/video.m3u8",
                    },
                    {
                        "id": "1",
                        "teacher_name": "Teacher",
                        "custom_tag_1": "Tag",
                        "class_name": "Duplicate",
                        "link": "https://cdn.example/duplicate.m3u8",
                    },
                    {
                        "id": "2",
                        "teacher_name": "Teacher",
                        "class_name": "No URL",
                        "link": "",
                    },
                ]
            }
        }
    )

    assert lines == [
        "[ Teacher ] ( Tag ) Class : https://cdn.example/video.m3u8"
    ]
