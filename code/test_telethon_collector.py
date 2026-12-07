import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from telethon_collector import fetch_message_page
from runtime_lock import runtime_lock


class FakeClient:
    def __init__(self, rows):
        self.rows = rows
        self.calls = []

    def iter_messages(self, entity, **kwargs):
        self.calls.append(kwargs)
        async def generate():
            for row in self.rows:
                yield row
        return generate()


class CollectorTests(unittest.TestCase):
    def test_initial_baseline_uses_latest_window_and_returns_oldest_first(self):
        client = FakeClient([SimpleNamespace(id=9), SimpleNamespace(id=8), SimpleNamespace(id=7)])
        rows = asyncio.run(fetch_message_page(client, "group", 0, 3))
        self.assertEqual([row.id for row in rows], [7, 8, 9])
        self.assertEqual(client.calls, [{"limit": 3}])

    def test_incremental_fetch_excludes_cursor_and_keeps_oldest_first(self):
        client = FakeClient([SimpleNamespace(id=11), SimpleNamespace(id=12)])
        rows = asyncio.run(fetch_message_page(client, "group", 10, 2))
        self.assertEqual([row.id for row in rows], [11, 12])
        self.assertEqual(client.calls, [{"limit": 2, "min_id": 10, "reverse": True}])

    def test_runtime_lock_rejects_second_owner(self):
        with patch("runtime_lock.LOCK_PATH", __import__("pathlib").Path("/tmp/telegram-observer-test.lock")):
            with patch.dict("os.environ", {"TELEGRAM_OBSERVER_LOCK_HELD": "1"}, clear=False):
                with runtime_lock():
                    with self.assertRaises(RuntimeError):
                        with runtime_lock():
                            pass


if __name__ == "__main__":
    unittest.main()
