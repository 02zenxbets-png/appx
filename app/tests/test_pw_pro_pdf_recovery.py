import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from Extractor.modules import PwPro


def test_video_url_comes_from_schedule_without_video_api_request(monkeypatch):
    async def run_test():
        async def fail_if_called(*args, **kwargs):
            raise AssertionError("schedule video resolution must not call another API")

        monkeypatch.setattr(PwPro, "_api_get", fail_if_called)

        resolved = await PwPro._resolve_video_item(
            None,
            {
                "_id": "schedule-1",
                "topic": "Lecture 1",
                "videoDetails": {
                    "id": "video-1",
                    "videoUrl": "https://video.example/lecture.mpd",
                },
            },
            PwPro.TokenState("token"),
        )

        assert resolved == {
            "name": "Lecture 1",
            "url": "https://video.example/lecture.mpd",
            "child_id": "video-1",
        }

    asyncio.run(run_test())


def test_missing_schedule_video_url_uses_video_api_fallback(monkeypatch):
    async def run_test():
        requested_urls = []

        async def api_get(sess, url, token_state, sem=None):
            requested_urls.append(url)
            return 200, {"data": {"videoUrl": "https://video.example/fallback.mpd"}}

        monkeypatch.setattr(PwPro, "_api_get", api_get)

        resolved = await PwPro._resolve_video_item(
            None,
            {
                "_id": "schedule-1",
                "topic": "Lecture 1",
                "videoDetails": {"id": "video-1"},
            },
            PwPro.TokenState("token"),
        )

        assert requested_urls == [
            f"{PwPro.BASE_URL}/v1/videos/video-1"
        ]
        assert resolved == {
            "name": "Lecture 1",
            "url": "https://video.example/fallback.mpd",
            "child_id": "video-1",
        }

    asyncio.run(run_test())


def test_missing_video_content_id_does_not_reuse_schedule_id():
    resolved = asyncio.run(
        PwPro._resolve_video_item(
            None,
            {
                "_id": "schedule-1",
                "topic": "Lecture",
                "url": "https://video.example/lecture.mpd",
                "videoDetails": {},
            },
            PwPro.TokenState("token"),
        )
    )

    assert resolved == {
        "name": "Lecture",
        "url": "https://video.example/lecture.mpd",
        "child_id": "",
    }


def test_video_api_502_skips_video_without_failing_chapter(monkeypatch):
    async def run_test():
        requested_urls = []

        async def fetch_topic_list(
            sess, batch_id, entry_id, topic_id, token_state, sem=None,
            content_type=None,
        ):
            return [{"_id": "schedule-1"}], False

        async def get_schedule_details(*args, **kwargs):
            return {
                "_id": "schedule-1",
                "topic": "Lecture 1",
                "videoDetails": {"id": "video-1"},
            }

        async def api_get(sess, url, token_state, sem=None):
            requested_urls.append(url)
            return 502, {}

        monkeypatch.setattr(PwPro, "_fetch_topic_list", fetch_topic_list)
        monkeypatch.setattr(PwPro, "_get_schedule_details", get_schedule_details)
        monkeypatch.setattr(PwPro, "_api_get", api_get)

        sections, incomplete = await PwPro._get_chapter_schedule_content(
            None,
            "batch-1",
            "subject-1",
            "chapter-1",
            PwPro.TokenState("token"),
        )

        assert requested_urls == [
            f"{PwPro.BASE_URL}/v1/videos/video-1"
        ]
        assert sections["videos"] == []
        assert incomplete is False

    asyncio.run(run_test())


def test_schedule_details_supply_class_notes_and_dpp_attachments(monkeypatch):
    async def run_test():
        async def fetch_topic_list(
            sess, batch_id, entry_id, topic_id, token_state, sem=None,
            content_type=None,
        ):
            return [{"_id": "schedule-1"}], False

        async def get_schedule_details(*args, **kwargs):
            return {
                "_id": "schedule-1",
                "topic": "Lecture 1",
                "homeworkIds": [{
                    "topic": "Class Notes",
                    "attachmentIds": [{
                        "baseUrl": "https://files.example/",
                        "key": "class-notes.pdf",
                        "name": "Class Notes.pdf",
                    }],
                }],
                "dpp": {"homeworkIds": [{
                    "topic": "DPP Notes",
                    "attachmentIds": [{
                        "baseUrl": "https://files.example/",
                        "key": "dpp-notes.pdf",
                        "name": "DPP Notes.pdf",
                    }],
                }]},
            }

        monkeypatch.setattr(PwPro, "_fetch_topic_list", fetch_topic_list)
        monkeypatch.setattr(PwPro, "_get_schedule_details", get_schedule_details)

        sections, incomplete = await PwPro._get_chapter_schedule_content(
            None,
            "batch-1",
            "subject-entry-1",
            "topic-id-1",
            PwPro.TokenState("token"),
        )

        assert sections["notes"] == [{
            "name": "Class Notes",
            "url": "https://files.example/class-notes.pdf",
        }]
        assert sections["DppNotes"] == [{
            "name": "DPP Notes",
            "url": "https://files.example/dpp-notes.pdf",
        }]
        assert incomplete is False

    asyncio.run(run_test())


def test_chapter_without_lecture_fetches_notes_content_type(monkeypatch):
    async def run_test():
        list_calls = []

        async def fetch_topic_list(
            sess, batch_id, entry_id, topic_id, token_state, sem=None,
            content_type=None,
        ):
            list_calls.append(content_type)
            if content_type == "notes":
                return [{"_id": "notes-schedule"}], False
            return [{"_id": "empty-schedule"}], False

        async def get_schedule_details(
            sess, batch_id, entry_id, schedule_id, token_state, sem=None
        ):
            if schedule_id == "notes-schedule":
                return {
                    "_id": schedule_id,
                    "topic": "Chapter Notes",
                    "homeworkIds": [{
                        "topic": "Class Notes",
                        "attachmentIds": [{
                            "baseUrl": "https://files.example/",
                            "key": "chapter-notes.pdf",
                            "name": "Chapter Notes.pdf",
                        }],
                    }],
                }
            return {"_id": schedule_id}

        monkeypatch.setattr(PwPro, "_fetch_topic_list", fetch_topic_list)
        monkeypatch.setattr(PwPro, "_get_schedule_details", get_schedule_details)

        sections, incomplete = await PwPro._get_chapter_schedule_content(
            None,
            "batch-1",
            "subject-1",
            "chapter-1",
            PwPro.TokenState("token"),
        )

        assert list_calls == [None, "notes"]
        assert sections == {
            "videos": [],
            "notes": [{
                "name": "Class Notes",
                "url": "https://files.example/chapter-notes.pdf",
            }],
            "DppNotes": [],
            "DppVideos": [],
        }
        assert incomplete is False

    asyncio.run(run_test())


def test_schedule_details_supply_lecture_dpp_video_and_pdfs(monkeypatch):
    async def run_test():
        schedule_list_calls = []
        detail_calls = []

        async def fetch_topic_list(
            sess, batch_id, entry_id, topic_id, token_state, sem=None,
            content_type=None,
        ):
            schedule_list_calls.append((batch_id, entry_id, topic_id))
            return [{"_id": "lecture-schedule"}, {"_id": "dpp-schedule"}], False

        async def get_schedule_details(
            sess, batch_id, entry_id, schedule_id, token_state, sem=None
        ):
            detail_calls.append(schedule_id)
            if schedule_id == "lecture-schedule":
                return {
                    "_id": "lecture-content",
                    "topic": "Lecture 1",
                    "isVideoLecture": True,
                    "url": "https://video.example/lecture-video.mpd",
                    "videoDetails": {"id": "lecture-video"},
                    "homeworkIds": [{
                        "topic": "Class Notes",
                        "attachmentIds": [{
                            "baseUrl": "https://files.example/",
                            "key": "class-notes.pdf",
                            "name": "Class Notes.pdf",
                        }],
                    }],
                }
            return {
                "_id": "dpp-content",
                "topic": "DPP 1",
                "isDPPNotes": True,
                "isDPPVideos": True,
                "url": "https://video.example/dpp-video.mpd",
                "videoDetails": {"id": "dpp-video"},
                "homeworkIds": [{
                    "topic": "DPP Notes",
                    "attachmentIds": [{
                        "baseUrl": "https://files.example/",
                        "key": "dpp-notes.pdf",
                        "name": "DPP Notes.pdf",
                    }],
                }],
            }

        async def resolve_video_item(sess, item, token_state, sem=None):
            video_id = item.get("videoDetails", {}).get("id")
            return {
                "name": item.get("topic"),
                "url": f"https://video.example/{video_id}.mpd",
                "child_id": video_id,
            }

        monkeypatch.setattr(PwPro, "_fetch_topic_list", fetch_topic_list)
        monkeypatch.setattr(PwPro, "_get_schedule_details", get_schedule_details)
        monkeypatch.setattr(PwPro, "_resolve_video_item", resolve_video_item)

        sections, incomplete = await PwPro._get_chapter_schedule_content(
            None,
            "batch-1",
            "subject-1",
            "chapter-1",
            PwPro.TokenState("token"),
        )

        assert schedule_list_calls == [("batch-1", "subject-1", "chapter-1")]
        assert len(detail_calls) == 2
        assert set(detail_calls) == {"lecture-schedule", "dpp-schedule"}
        assert sections["videos"] == [{
            "name": "Lecture 1",
            "url": "https://video.example/lecture-video.mpd",
            "child_id": "lecture-video",
            "schedule_id": "lecture-schedule",
        }]
        assert sections["notes"] == [{
            "name": "Class Notes",
            "url": "https://files.example/class-notes.pdf",
        }]
        assert sections["DppNotes"] == [{
            "name": "DPP Notes",
            "url": "https://files.example/dpp-notes.pdf",
        }]
        assert sections["DppVideos"] == [{
            "name": "DPP 1",
            "url": "https://video.example/dpp-video.mpd",
            "child_id": "dpp-video",
            "schedule_id": "dpp-schedule",
        }]
        assert incomplete is False

    asyncio.run(run_test())


def test_failed_schedule_details_marks_chapter_incomplete(monkeypatch):
    async def run_test():
        async def fetch_topic_list(
            sess, batch_id, entry_id, topic_id, token_state, sem=None,
            content_type=None,
        ):
            return [{"_id": "schedule-1"}], False

        async def get_schedule_details(*args, **kwargs):
            raise PwPro.PwProAPIError("Schedule details fetch failed (HTTP 503)")

        monkeypatch.setattr(PwPro, "_fetch_topic_list", fetch_topic_list)
        monkeypatch.setattr(PwPro, "_get_schedule_details", get_schedule_details)

        sections, incomplete = await PwPro._get_chapter_schedule_content(
            None,
            "batch-1",
            "subject-1",
            "chapter-1",
            PwPro.TokenState("token"),
        )

        assert all(not items for items in sections.values())
        assert incomplete is True

    asyncio.run(run_test())


def test_missing_schedule_video_url_uses_video_id_fallback(monkeypatch):
    async def run_test():
        async def fetch_topic_list(
            sess, batch_id, entry_id, topic_id, token_state, sem=None,
        ):
            return [{"_id": "schedule-1"}], False

        async def get_schedule_details(*args, **kwargs):
            return {
                "_id": "schedule-1",
                "topic": "Lecture",
                "videoDetails": {"id": "video-1"},
            }

        async def api_get(sess, url, token_state, sem=None):
            assert url == f"{PwPro.BASE_URL}/v1/videos/video-1"
            return 200, {
                "data": {"videoUrl": "https://video.example/fallback.mpd"}
            }

        monkeypatch.setattr(PwPro, "_fetch_topic_list", fetch_topic_list)
        monkeypatch.setattr(PwPro, "_get_schedule_details", get_schedule_details)
        monkeypatch.setattr(PwPro, "_api_get", api_get)

        sections, incomplete = await PwPro._get_chapter_schedule_content(
            None,
            "batch-1",
            "subject-1",
            "chapter-1",
            PwPro.TokenState("token"),
        )

        assert sections["videos"] == [{
            "name": "Lecture",
            "url": "https://video.example/fallback.mpd",
            "child_id": "video-1",
            "schedule_id": "schedule-1",
        }]
        assert not sections["notes"]
        assert not sections["DppNotes"]
        assert not sections["DppVideos"]
        assert incomplete is False

    asyncio.run(run_test())
