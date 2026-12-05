import asyncio
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from Extractor.modules import PwPro


def test_fetch_topic_list_fetches_pages_in_parallel_and_restores_order(monkeypatch):
    async def run_test():
        active_requests = 0
        max_active_requests = 0
        requested_pages = []
        requested_queries = []

        async def api_get(sess, url, token_state, sem=None):
            nonlocal active_requests, max_active_requests
            query = parse_qs(urlparse(url).query)
            page = int(query["page"][0])
            requested_queries.append(query)
            requested_pages.append(page)
            active_requests += 1
            max_active_requests = max(max_active_requests, active_requests)
            try:
                await asyncio.sleep(0.01)
            finally:
                active_requests -= 1

            if page in (1, 2):
                return 200, {"data": [{"page": 3 - page}]}
            return 200, {"data": []}

        monkeypatch.setattr(PwPro, "_api_get", api_get)

        items, incomplete = await PwPro._fetch_topic_list(
            None,
            "batch-1",
            "subject-1",
            "chapter-1",
            PwPro.TokenState("token"),
        )

        assert incomplete is False
        assert [item["page"] for item in items] == [1, 2]
        assert set(requested_pages) == set(range(1, 6))
        assert all(set(query) == {"tag", "page"} for query in requested_queries)
        assert max_active_requests == PwPro.PAGE_FETCH_CONCURRENCY

    asyncio.run(run_test())


def test_fetch_topic_list_restores_top_to_bottom_chapter_order(monkeypatch):
    async def run_test():
        async def api_get(sess, url, token_state, sem=None):
            page = int(parse_qs(urlparse(url).query)["page"][0])
            if page == 1:
                return 200, {
                    "data": [{"topic": f"Lecture {number}"} for number in range(5, 0, -1)]
                }
            return 200, {"data": []}

        monkeypatch.setattr(PwPro, "_api_get", api_get)

        items, incomplete = await PwPro._fetch_topic_list(
            None,
            "batch-1",
            "subject-1",
            "chapter-1",
            PwPro.TokenState("token"),
        )

        assert incomplete is False
        assert [item["topic"] for item in items] == [
            f"Lecture {number}" for number in range(1, 6)
        ]

    asyncio.run(run_test())


def test_fetch_topic_list_adds_content_type_when_requested(monkeypatch):
    async def run_test():
        requested_url = None

        async def api_get(sess, url, token_state, sem=None):
            nonlocal requested_url
            requested_url = url
            return 200, {"data": []}

        monkeypatch.setattr(PwPro, "_api_get", api_get)
        items, incomplete = await PwPro._fetch_topic_list(
            None,
            "batch-1",
            "subject-1",
            "chapter-1",
            PwPro.TokenState("token"),
            content_type="notes",
        )

        assert items == []
        assert incomplete is False
        assert parse_qs(urlparse(requested_url).query) == {
            "tag": ["chapter-1"],
            "page": ["1"],
            "contentType": ["notes"],
        }

    asyncio.run(run_test())


def test_subjects_use_penpencil_endpoint_and_keep_subject_slugs(monkeypatch):
    async def run_test():
        requested_urls = []

        async def api_get(sess, url, token_state, sem=None):
            requested_urls.append(url)
            if "page=1" in url:
                return 200, {"data": [
                    {
                        "_id": "subject-1",
                        "subjectId": {
                            "_id": "subject-db-1",
                            "name": "Math",
                            "slug": "math-123",
                        },
                    },
                    {
                        "_id": "subject-2",
                        "subjectId": "subject-db-2",
                        "subjectName": "Physics",
                        "slug": "physics-456",
                    },
                ]}
            return 200, {"data": []}

        monkeypatch.setattr(PwPro, "_api_get", api_get)

        subjects = await PwPro._get_subjects(
            None, "batch-1", PwPro.TokenState("token")
        )

        assert subjects == [
            {
                "id": "subject-1",
                "name": "Math",
                "topic_info_id": "subject-db-1",
                "slug": "math-123",
            },
            {
                "id": "subject-2",
                "name": "Physics",
                "topic_info_id": "subject-db-2",
                "slug": "physics-456",
            },
        ]
        assert requested_urls == [
            f"{PwPro.BASE_URL}/v1/batches/batch-1/subjects?page=1",
            f"{PwPro.BASE_URL}/v1/batches/batch-1/subjects?page=2",
        ]

    asyncio.run(run_test())


def test_topics_use_rex_subject_info_and_paginate(monkeypatch):
    async def run_test():
        requested_urls = []

        async def api_get(sess, url, token_state, sem=None):
            page = int(parse_qs(urlparse(url).query)["page"][0])
            requested_urls.append(url)
            if page == 1:
                return 200, {
                    "data": [{
                        "_id": "chapter-1",
                        "name": "One",
                        "slug": "one-slug",
                    }]
                }
            if page == 2:
                return 200, {"data": [{"_id": "chapter-2", "name": "Two"}]}
            return 200, {"data": []}

        monkeypatch.setattr(PwPro, "_api_get", api_get)

        topics = await PwPro._get_topics(
            None, "batch-1", "subject-entry", PwPro.TokenState("token")
        )

        assert topics == [
            {"id": "chapter-1", "name": "One", "slug": "one-slug"},
            {"id": "chapter-2", "name": "Two"},
        ]
        assert len(requested_urls) == 3
        for page, requested_url in enumerate(requested_urls, start=1):
            parsed_url = urlparse(requested_url)
            assert parsed_url.netloc == "api.penpencil.co"
            assert parsed_url.path == (
                "/v2/batches/batch-1/subject/subject-entry/topics"
            )
            assert parse_qs(parsed_url.query) == {"page": [str(page)]}

    asyncio.run(run_test())


def test_topics_preserve_per_chapter_content_counts(monkeypatch):
    async def run_test():
        async def api_get(sess, url, token_state, sem=None):
            page = int(parse_qs(urlparse(url).query)["page"][0])
            if page == 1:
                return 200, {"data": [{
                    "_id": "chapter-1",
                    "name": "Demo Videos",
                    "videos": 0,
                    "lectureVideos": 0,
                    "notes": 0,
                    "exercises": 0,
                }]}
            return 200, {"data": []}

        monkeypatch.setattr(PwPro, "_api_get", api_get)
        topics = await PwPro._get_topics(
            None, "batch-1", "subject-entry", PwPro.TokenState("token")
        )

        assert topics == [{
            "id": "chapter-1",
            "name": "Demo Videos",
            "videos": 0,
            "lectureVideos": 0,
            "notes": 0,
            "exercises": 0,
        }]

    asyncio.run(run_test())


def test_content_page_safety_limit_marks_batch_incomplete(monkeypatch):
    async def run_test():
        monkeypatch.setattr(PwPro, "MAX_CONTENT_PAGES", 5)
        monkeypatch.setattr(PwPro, "PAGE_FETCH_CONCURRENCY", 2)
        requested_pages = []

        async def api_get(sess, url, token_state, sem=None):
            page = int(parse_qs(urlparse(url).query)["page"][0])
            requested_pages.append(page)
            return 200, {"data": [{"_id": f"schedule-{page}"}]}

        monkeypatch.setattr(PwPro, "_api_get", api_get)

        items, incomplete = await PwPro._fetch_topic_list(
            None,
            "batch-1",
            "subject-1",
            "chapter-1",
            PwPro.TokenState("token"),
        )

        assert incomplete is True
        assert len(items) == 5
        assert sorted(requested_pages) == [1, 2, 3, 4, 5]

    asyncio.run(run_test())


def test_api_get_enforces_per_batch_request_cap():
    async def run_test():
        active_requests = 0
        max_active_requests = 0

        class Response:
            status = 200

            async def __aenter__(self):
                nonlocal active_requests, max_active_requests
                active_requests += 1
                max_active_requests = max(max_active_requests, active_requests)
                await asyncio.sleep(0.01)
                return self

            async def __aexit__(self, *args):
                nonlocal active_requests
                active_requests -= 1

            async def text(self):
                return '{"data": []}'

        class Session:
            def get(self, *args, **kwargs):
                return Response()

        token_state = PwPro.TokenState("token")
        token_state.api_current_rps = 1_000_000_000.0
        results = await asyncio.gather(
            *(
                PwPro._api_get(Session(), f"https://example.test/{index}", token_state)
                for index in range(8)
            )
        )

        assert all(status == 200 for status, _ in results)
        assert max_active_requests == PwPro.PAGE_FETCH_CONCURRENCY

    asyncio.run(run_test())


def test_api_get_retries_rate_limit_with_single_token(monkeypatch):
    async def run_test():
        request_tokens = []
        responses = [429] * 35 + [200]

        class Response:
            def __init__(self, status):
                self.status = status

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                pass

            async def text(self):
                return '{"data": []}'

        class Session:
            def get(self, url, headers, **kwargs):
                request_tokens.append(headers["Authorization"])
                return Response(responses.pop(0))

        monkeypatch.setattr(PwPro, "_auth_hdr", lambda token: {"Authorization": token})
        monkeypatch.setattr(PwPro, "RATE_LIMIT_BACKOFF_SECONDS", 0)

        token_state = PwPro.TokenState("token-1")
        token_state.api_current_rps = 1_000_000_000.0
        status, _ = await PwPro._api_get(
            Session(), "https://example.test/resource", token_state
        )

        assert status == 200
        assert len(request_tokens) == 36
        assert request_tokens == ["token-1"] * 36

    asyncio.run(run_test())


def test_api_get_uses_batch_exponential_429_cooldown(monkeypatch):
    async def run_test():
        request_tokens = []
        waits = []
        responses = [429, 429, 429, 200]
        clock = [0.0]

        class Response:
            def __init__(self, status):
                self.status = status

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                pass

            async def text(self):
                return '{"data": []}'

        class Session:
            def get(self, url, headers, **kwargs):
                request_tokens.append(headers["Authorization"])
                return Response(responses.pop(0))

        async def record_sleep(seconds):
            waits.append(seconds)
            clock[0] += seconds

        monkeypatch.setattr(PwPro, "_auth_hdr", lambda token: {"Authorization": token})
        monkeypatch.setattr(PwPro.asyncio, "sleep", record_sleep)
        monkeypatch.setattr(PwPro, "_monotonic", lambda: clock[0])

        token_state = PwPro.TokenState("token-1")
        status, _ = await PwPro._api_get(
            Session(), "https://example.test/resource", token_state
        )

        assert status == 200
        assert waits == [45, 90, 180]
        assert request_tokens == ["token-1"] * 4

    asyncio.run(run_test())


def test_api_get_honors_retry_after_header(monkeypatch):
    async def run_test():
        waits = []
        clock = [0.0]
        responses = [429, 200]

        class Response:
            def __init__(self, status):
                self.status = status
                self.headers = {"Retry-After": "75"} if status == 429 else {}

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                pass

            async def text(self):
                return '{"data": []}'

        class Session:
            def get(self, *args, **kwargs):
                return Response(responses.pop(0))

        async def record_sleep(seconds):
            waits.append(seconds)
            clock[0] += seconds

        monkeypatch.setattr(PwPro, "_auth_hdr", lambda token: {"Authorization": token})
        monkeypatch.setattr(PwPro.asyncio, "sleep", record_sleep)
        monkeypatch.setattr(PwPro, "_monotonic", lambda: clock[0])

        token_state = PwPro.TokenState("token")
        token_state.api_current_rps = 1_000_000_000.0
        status, _ = await PwPro._api_get(
            Session(), "https://example.test/resource", token_state
        )

        assert status == 200
        assert waits == [75]

    asyncio.run(run_test())


def test_batch_limiter_starts_at_two_rps_and_ramps_after_successes():
    async def run_test():
        assert PwPro.API_START_RPS == 2.0
        token_state = PwPro.TokenState("token")

        for _ in range(PwPro.API_RAMP_SUCCESS_COUNT - 1):
            await PwPro._record_api_response(token_state, 200)
        assert token_state.api_current_rps == 2.0

        await PwPro._record_api_response(token_state, 200)
        assert token_state.api_current_rps == 2.25

        await PwPro._record_api_response(token_state, 429)
        assert token_state.api_current_rps == 1.125

    asyncio.run(run_test())


def test_batch_limiter_paces_requests_at_current_rate(monkeypatch):
    async def run_test():
        waits = []
        clock = [0.0]

        async def record_sleep(seconds):
            waits.append(seconds)
            clock[0] += seconds

        monkeypatch.setattr(PwPro, "_monotonic", lambda: clock[0])
        monkeypatch.setattr(PwPro.asyncio, "sleep", record_sleep)
        token_state = PwPro.TokenState("token")

        await PwPro._wait_for_api_slot(token_state)
        await PwPro._wait_for_api_slot(token_state)
        await PwPro._wait_for_api_slot(token_state)

        assert waits == [0.5, 0.5]

    asyncio.run(run_test())


def test_rate_limit_cooldown_isolated_per_batch(monkeypatch):
    async def run_test():
        clock = [0.0]
        waits = []

        async def record_sleep(seconds):
            waits.append(seconds)
            clock[0] += seconds

        monkeypatch.setattr(PwPro, "_monotonic", lambda: clock[0])
        monkeypatch.setattr(PwPro.asyncio, "sleep", record_sleep)
        first_batch = PwPro.TokenState("first")
        second_batch = PwPro.TokenState("second")

        await PwPro._record_api_response(first_batch, 429)
        await PwPro._wait_for_api_slot(second_batch)

        assert first_batch.api_cooldown_until == 45.0
        assert second_batch.api_cooldown_until == 0.0
        assert waits == []

    asyncio.run(run_test())


def test_extraction_token_states_are_independent():
    first = PwPro.TokenState("first-token", "first-refresh")
    second = PwPro.TokenState("second-token", "second-refresh")

    first.access = "refreshed-first-token"

    assert first is not second
    assert first.access == "refreshed-first-token"
    assert second.access == "second-token"
    assert second.refresh == "second-refresh"


def test_batch_token_states_share_credentials_but_not_api_limits():
    login_state = PwPro.TokenState("login-token", "refresh-token")
    first_batch = login_state.for_batch()
    second_batch = login_state.for_batch()

    first_batch.access = "refreshed-token"
    first_batch.api_current_rps = 0.5
    first_batch.api_cooldown_until = 45.0

    assert second_batch.access == "refreshed-token"
    assert second_batch.refresh == "refresh-token"
    assert second_batch.lock is first_batch.lock
    assert second_batch.api_sem is not first_batch.api_sem
    assert second_batch.api_current_rps == PwPro.API_START_RPS
    assert second_batch.api_cooldown_until == 0.0


def test_api_get_waits_30_seconds_and_retries_unauthorized(monkeypatch):
    async def run_test():
        request_tokens = []
        waits = []

        class Response:
            def __init__(self, status):
                self.status = status

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                pass

            async def text(self):
                return '{"data": []}'

        class Session:
            def __init__(self):
                self.statuses = iter((401, 200))

            def get(self, url, headers, **kwargs):
                request_tokens.append(headers["Authorization"])
                return Response(next(self.statuses))

        monkeypatch.setattr(PwPro, "_auth_hdr", lambda token: {"Authorization": token})

        async def ensure_fresh_token(*args, **kwargs):
            return False

        async def sleep(seconds):
            waits.append(seconds)

        monkeypatch.setattr(PwPro, "_ensure_fresh_token", ensure_fresh_token)
        monkeypatch.setattr(PwPro.asyncio, "sleep", sleep)

        token_state = PwPro.TokenState("token-1")
        token_state.api_current_rps = 1_000_000_000.0
        status, _ = await PwPro._api_get(
            Session(), "https://example.test/resource", token_state
        )

        assert status == 200
        assert request_tokens == ["token-1", "token-1"]
        assert waits == [30]

    asyncio.run(run_test())


def test_get_subjects_surfaces_api_auth_failure(monkeypatch):
    async def run_test():
        async def api_get(*args, **kwargs):
            return 401, {"message": "unauthorized"}

        monkeypatch.setattr(PwPro, "_api_get", api_get)

        try:
            await PwPro._get_subjects(
                None, "batch-1", PwPro.TokenState("token")
            )
        except PwPro.PwProAPIError as error:
            assert "HTTP 401" in str(error)
        else:
            raise AssertionError("Expected API auth failure to be surfaced")

    asyncio.run(run_test())


def test_fetch_topic_list_surfaces_api_error_in_http_200_response(monkeypatch):
    async def run_test():
        async def api_get(*args, **kwargs):
            return 200, {
                "success": False,
                "message": "Batch access denied",
            }

        monkeypatch.setattr(PwPro, "_api_get", api_get)

        try:
            await PwPro._fetch_topic_list(
                None,
                "batch-1",
                "subject-1",
                "chapter-1",
                PwPro.TokenState("token"),
            )
        except PwPro.PwProAPIError as error:
            assert "Batch access denied" in str(error)
        else:
            raise AssertionError("Expected API error payload to be surfaced")

    asyncio.run(run_test())
