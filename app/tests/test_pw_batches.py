import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from Extractor.modules import pw_batches


class PwBatchesTests(unittest.IsolatedAsyncioTestCase):
    async def test_fetches_all_pages_from_catalogue(self):
        requested_urls = []
        batches = [
            {"_id": f"batch-{index}", "name": f"Batch {index}"}
            for index in range(51)
        ]
        batches[-1] = {"_id": "batch-49", "name": "Batch 49"}

        async def get_page(_session, page):
            requested_urls.append(page)
            start = (page - 1) * pw_batches.PAGE_LIMIT
            end = start + pw_batches.PAGE_LIMIT
            return {
                "success": True,
                "total": len(batches),
                "data": batches[start:end],
            }

        with patch.object(pw_batches, "_get_page", get_page):
            result = await pw_batches._get_all_batches(None)

        self.assertEqual(len(result), 50)
        self.assertEqual(requested_urls, [1, 2])

    async def test_page_request_uses_public_batch_catalogue_url(self):
        class FakeResponse:
            status = 200

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_):
                return None

            async def text(self):
                return json.dumps({"success": True, "total": 0, "data": []})

        class FakeSession:
            def __init__(self):
                self.requested_url = None

            def get(self, url, **_kwargs):
                self.requested_url = url
                return FakeResponse()

        session = FakeSession()
        await pw_batches._get_page(session, 1)

        parsed_url = urlparse(session.requested_url)
        self.assertEqual(parsed_url.netloc, "a.pimaxer.in")
        self.assertEqual(parsed_url.path, "/v1/batches")
        self.assertEqual(
            parse_qs(parsed_url.query),
            {"page": ["1"], "limit": ["50"]},
        )

    def test_formats_batch_id_name_and_customer_price(self):
        text = pw_batches._format_batches([{
            "_id": "batch-id",
            "name": "Batch Name",
            "fee": {
                "iapConfig": {
                    "price": {
                        "attributes": {"customerPrice": "4899.0"},
                    },
                },
            },
        }])

        self.assertEqual(
            text,
            "batch-id ➣ Batch Name ☘️ ₹4899",
        )

    def test_uses_listed_price_when_customer_price_is_missing(self):
        text = pw_batches._format_batches([{
            "_id": "batch-id",
            "name": "Paid batch",
            "price": {"price": 499, "total": 399},
        }])

        self.assertEqual(
            text,
            "batch-id ➣ Paid batch ☘️ ₹499",
        )

    def test_customer_price_takes_precedence_over_listed_price(self):
        text = pw_batches._format_batches([{
            "_id": "batch-id",
            "name": "Batch Name",
            "price": {"price": 4800},
            "fee": {
                "iapConfig": {
                    "price": {
                        "attributes": {"customerPrice": "4899.0"},
                    },
                },
            },
        }])

        self.assertEqual(
            text,
            "batch-id ➣ Batch Name ☘️ ₹4899",
        )

    async def test_process_sends_formatted_text_file(self):
        batch = {
            "_id": "batch-id",
            "name": "Batch Name",
            "fee": {
                "iapConfig": {
                    "price": {
                        "attributes": {"customerPrice": "4899.0"},
                    },
                },
            },
        }

        class FakeSession:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *_):
                return None

        class FakeProgress:
            deleted = False

            async def delete(self):
                self.deleted = True

        class FakeMessage:
            chat = SimpleNamespace(id=123)

            def __init__(self):
                self.progress = FakeProgress()

            async def reply_text(self, _text):
                return self.progress

        class FakeClient:
            def __init__(self):
                self.document_text = None
                self.document_path = None

            async def send_document(self, _chat_id, document, **_kwargs):
                self.document_path = document
                self.document_text = Path(document).read_text(encoding="utf-8")

        message = FakeMessage()
        client = FakeClient()
        with (
            patch.object(pw_batches.aiohttp, "ClientSession", return_value=FakeSession()),
            patch.object(pw_batches, "_get_all_batches", return_value=[batch]),
        ):
            await pw_batches.process_pw_batches(client, message)

        self.assertEqual(
            client.document_text,
            "batch-id ➣ Batch Name ☘️ ₹4899",
        )
        self.assertTrue(message.progress.deleted)
        self.assertFalse(Path(client.document_path).exists())

    async def test_incomplete_pagination_raises_error(self):
        async def get_page(_session, page):
            return {
                "success": True,
                "total": 51,
                "data": [{"_id": "batch-1"}] if page == 1 else [],
            }

        with patch.object(pw_batches, "_get_page", get_page):
            with self.assertRaisesRegex(
                pw_batches.PwBatchesAPIError,
                "1 of 51 batches",
            ):
                await pw_batches._get_all_batches(None)


if __name__ == "__main__":
    unittest.main()
