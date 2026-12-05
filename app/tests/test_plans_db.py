import asyncio
import unittest
from datetime import datetime
from unittest.mock import AsyncMock, patch

from Extractor.core.mongo import plans_db


class PremiumDatabaseTests(unittest.TestCase):
    def test_add_premium_upserts_existing_and_new_users(self):
        async def run():
            fake_collection = type("FakeCollection", (), {})()
            fake_collection.update_one = AsyncMock()
            expiry = datetime(2026, 10, 20)

            with patch.object(plans_db, "db", fake_collection):
                await plans_db.add_premium(12345, expiry)
                await plans_db.add_premium(12345, expiry)

            self.assertEqual(fake_collection.update_one.await_count, 2)
            for call in fake_collection.update_one.await_args_list:
                self.assertEqual(
                    call.args,
                    ({"_id": 12345}, {"$set": {"expire_date": expiry}}),
                )
                self.assertEqual(call.kwargs, {"upsert": True})

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
