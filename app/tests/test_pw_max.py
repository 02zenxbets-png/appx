import asyncio

from Extractor.modules import pwmax


def test_items_supports_pw_max_public_api_shapes():
    assert pwmax._items({"success": True, "data": [{"batchId": "batch-1"}]}) == [
        {"batchId": "batch-1"}
    ]
    assert pwmax._items({"data": {"topics": [{"slug": "topic-1"}]}}) == [
        {"slug": "topic-1"}
    ]


def test_pdf_url_uses_get_pdf_storage_fields():
    assert pwmax._pdf_url({
        "baseUrl": "https://static.pw.live/",
        "key": "folder/lesson.pdf",
    }) == "https://static.pw.live/folder/lesson.pdf"
    assert pwmax._pdf_url({"url": "https://cdn.example/lesson.pdf"}) == (
        "https://cdn.example/lesson.pdf"
    )


def test_fetch_all_items_paginates_subject_info():
    async def run_test():
        requested = []
        responses = [
            {"data": [{"slug": "topic-1"}]},
            {"data": [{"slug": "topic-2"}]},
            {"data": []},
        ]

        async def request_json(session, endpoint, params):
            requested.append((endpoint, params))
            return responses.pop(0)

        original = pwmax._request_json
        pwmax._request_json = request_json
        try:
            result = await pwmax._fetch_all_items(
                None,
                "SubjectInfo",
                {"BatchId": "batch-1", "SubjectId": "physics-749210"},
            )
        finally:
            pwmax._request_json = original

        assert [item["slug"] for item in result] == ["topic-1", "topic-2"]
        assert [params["page"] for _, params in requested] == [1, 2, 3]
        assert all(endpoint == "SubjectInfo" for endpoint, _ in requested)

    asyncio.run(run_test())


def test_pdf_records_accepts_single_get_pdf_result():
    assert pwmax._pdf_records({
        "data": {"name": "Lesson.pdf", "key": "lesson.pdf"}
    }) == [{"name": "Lesson.pdf", "key": "lesson.pdf"}]


def test_search_results_match_pw_login_batch_list_format():
    result = pwmax._format_search_results(
        [
            {
                "batchId": "batch-1",
                "batchName": "Arjuna <JEE>",
                "batchPrice": 0,
            },
            {"batchId": "batch-2", "batchName": "Lakshya JEE", "batchPrice": 4999},
        ],
        page=2,
        total_pages=6,
    )

    assert "<b>BATCH ID ➤ BATCH NAME</b>" in result
    assert "<code>batch-1</code> - <b>Arjuna &lt;JEE&gt;</b> ✳️ ₹0" in result
    assert "<code>batch-2</code> - <b>Lakshya JEE</b> ✳️ ₹4999" in result
    assert "<code>batch-1,batch-2</code>" in result


def test_extract_batch_uses_penpencil_for_videos_and_getpdf_for_notes(monkeypatch):
    async def run_test():
        requested_note_types = []
        video_calls = []
        pdf_calls = []

        class Progress:
            async def update(self, text):
                pass

        async def get_batch(session, batch_id, token_state):
            assert batch_id == "batch-1"
            assert token_state.token == "access-token"
            return {
                "name": "Arjuna JEE",
                "fee": {"total": 3500},
                "subjects": [{
                    "_id": "subject-entry-1",
                    "subject": "Physics",
                    "slug": "physics-749210",
                }],
            }

        async def get_subjects(session, batch_id, token_state):
            return [{
                "id": "subject-entry-1",
                "name": "Physics",
                "topic_info_id": "physics-object-id",
            }]

        async def get_topics(session, batch_id, subject_id, token_state):
            assert subject_id == "subject-entry-1"
            return [{
                "id": "topic-object-id",
                "name": "Mathematical Tools",
                "slug": "mathematical-tools-348515",
            }]

        async def get_video_content(
            session, batch_id, subject_id, topic_id, token_state, **kwargs
        ):
            video_calls.append((batch_id, subject_id, topic_id, kwargs))
            return {
                "videos": [{
                    "name": "Lecture 1",
                    "url": "https://video.example/lecture.mpd",
                    "child_id": "video-child-1",
                }]
            }, False

        async def fetch_note_items(session, endpoint, params):
            assert endpoint == "TopicInfo"
            requested_note_types.append(params["ContentType"])
            return [{"_id": f"pdf-{params['ContentType']}", "topic": "Notes"}]

        async def fetch_pdf(session, batch_id, subject_id, item):
            pdf_calls.append((batch_id, subject_id, item["_id"]))
            return [{
                "name": f"{item['_id']}.pdf",
                "baseUrl": "https://static.pw.live/",
                "key": f"{item['_id']}.pdf",
            }]

        monkeypatch.setattr(pwmax, "_get_penpencil_batch", get_batch)
        monkeypatch.setattr(pwmax, "_get_penpencil_subjects", get_subjects)
        monkeypatch.setattr(pwmax, "_get_penpencil_topics", get_topics)
        monkeypatch.setattr(
            pwmax, "_get_chapter_schedule_content", get_video_content
        )
        monkeypatch.setattr(pwmax, "_fetch_all_items", fetch_note_items)
        monkeypatch.setattr(pwmax, "_fetch_pdf", fetch_pdf)

        result, videos, pdfs, price = await pwmax._extract_batch(
            None,
            {"batchId": "batch-1"},
            pwmax.TokenState("access-token"),
            Progress(),
        )

        assert videos == 1
        assert pdfs == 2
        assert price == "₹3500"
        assert "https://video.example/lecture.mpd" in result
        assert "https://static.pw.live/pdf-notes.pdf" in result
        assert "https://static.pw.live/pdf-DppNotes.pdf" in result
        assert requested_note_types == ["notes", "DppNotes"]
        assert len(video_calls) == 1
        assert video_calls[0][:3] == (
            "batch-1", "subject-entry-1", "topic-object-id"
        )
        assert video_calls[0][3]["content_types"] == ("videos",)
        assert pdf_calls == [
            ("batch-1", "physics-749210", "pdf-notes"),
            ("batch-1", "physics-749210", "pdf-DppNotes"),
        ]

    asyncio.run(run_test())


def test_penpencil_helpers_use_pw_pro_endpoints(monkeypatch):
    async def run_test():
        requested_urls = []
        responses = {
            "https://api.penpencil.co/v3/batches/batch-1/details": (
                200, {"data": {"name": "Batch", "subjects": []}}
            ),
            "https://api.penpencil.co/v1/batches/batch-1/subjects?page=1": (
                200,
                {"data": [{
                    "_id": "subject-entry",
                    "subjectId": {"_id": "subject-object", "name": "Physics"},
                }]},
            ),
            "https://api.penpencil.co/v1/batches/batch-1/subjects?page=2": (
                200, {"data": []}
            ),
            "https://api.penpencil.co/v2/batches/batch-1/subject/"
            "subject-entry/topics?page=1": (
                200,
                {"data": [{
                    "_id": "topic-object",
                    "name": "Chapter",
                    "slug": "chapter-123",
                }]},
            ),
            "https://api.penpencil.co/v2/batches/batch-1/subject/"
            "subject-entry/topics?page=2": (200, {"data": []}),
        }

        async def api_get(session, url, token_state, sem=None):
            requested_urls.append(url)
            return responses[url]

        monkeypatch.setattr(pwmax, "_api_get", api_get)
        token = pwmax.TokenState("access-token")
        batch = await pwmax._get_penpencil_batch(None, "batch-1", token)
        subjects = await pwmax._get_penpencil_subjects(None, "batch-1", token)
        topics = await pwmax._get_penpencil_topics(
            None, "batch-1", "subject-entry", token
        )

        assert batch["name"] == "Batch"
        assert subjects[0] == {
            "id": "subject-entry",
            "name": "Physics",
            "topic_info_id": "subject-object",
            "slug": "",
        }
        assert topics == [{
            "id": "topic-object",
            "name": "Chapter",
            "slug": "chapter-123",
        }]
        assert requested_urls == list(responses)

    asyncio.run(run_test())
