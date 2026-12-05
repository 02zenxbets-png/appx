import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from Extractor.modules.studyiqwl import _search_items, _sequence_search_results


def test_search_items_recursively_collects_unique_courses():
    courses = _search_items({
        "data": {
            "courseList": [
                {"courseId": 9902, "courseTitle": "UPSC Foundation"},
                {"courseId": "9902", "courseTitle": "Duplicate"},
                {"batchId": 9903, "batchName": "NEET Course"},
            ]
        }
    })

    assert [course.get("courseId") or course.get("batchId") for course in courses] == [
        9902,
        9903,
    ]


def test_sequence_search_results_prefers_closer_ordered_title_matches():
    results = [
        {"courseTitle": "UPSC Live Foundation Course"},
        {"courseTitle": "UPSC Foundation Live Course"},
    ]

    assert _sequence_search_results(results, "upsc foundation") == [
        results[1],
        results[0],
    ]
