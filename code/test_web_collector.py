"""Offline tests for Telegram Web collection; no browser or network."""
import asyncio
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import web_collector as wc


def message(mid, peer="-123"):
    return {"mid": str(mid), "peer": peer, "ts": 1000000 + mid,
            "sender_peer": "55", "sender": "buyer", "text": f"message {mid}"}


class FakeBrowser:
    pages = []
    opened = []
    folders = []

    def __init__(self, cdp):
        self.page = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    async def open_group(self, needle, peer):
        self.opened.append(peer)
        self.folders.append(self.folder_name)
        self.page = 0
        return True, "group"

    async def messages(self):
        return {"header": "group", "messages": self.pages[self.page]}

    async def load_more(self, rounds):
        self.page = min(self.page + rounds, len(self.pages) - 1)


class WebCollectorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name)
        self.db = self.path / "messages.sqlite3"
        conn = sqlite3.connect(self.db)
        conn.execute("CREATE TABLE messages(group_peer TEXT,message_id TEXT,message_time TEXT)")
        conn.execute("INSERT INTO messages VALUES('-123','100','old')")
        conn.commit()
        conn.close()
        FakeBrowser.opened = []
        FakeBrowser.folders = []

    def tearDown(self):
        self.tmp.cleanup()

    def collect(self, pages, groups=None, scroll=5):
        FakeBrowser.pages = pages
        if groups is None:
            groups = [{"peer": "-123", "name": "group", "handle": ""}]
        with patch.object(wc, "Browser", FakeBrowser):
            return asyncio.run(wc.collect(groups, "unused", scroll, self.db, "自选群"))

    def save(self, items):
        conn = sqlite3.connect(self.db)
        conn.executemany("INSERT INTO messages VALUES(?,?,?)",
                         [(i["group_peer"], i["message_id"], i["time"]) for i in items])
        conn.commit()
        conn.close()

    def test_config_disabled_and_folder_compatibility(self):
        config = self.path / "groups.json"
        config.write_text(json.dumps({"folder": "采购群", "groups": [
            {"peer": "-123", "name": "on"},
            {"peer": "-456", "name": "off", "enabled": False}]}), encoding="utf-8")
        groups = wc.load_groups(config)
        self.assertEqual(wc.load_folder_name(config), "采购群")
        self.assertEqual([g["peer"] for g in wc.only_enabled(groups)], ["-123"])
        self.assertEqual(wc.only_enabled([groups[1]]), [])
        config.write_text('{"groups": []}', encoding="utf-8")
        self.assertEqual(wc.load_folder_name(config), "groups")
        self.collect([[message(100)]], groups=groups)
        self.assertEqual(FakeBrowser.opened, ["-123"])
        self.assertEqual(FakeBrowser.folders, ["自选群"])

    def test_paged_backlog_is_delivered_oldest_first_without_skips(self):
        pages = [[message(i) for i in range(181, 201)],
                 [message(i) for i in range(141, 181)],
                 [message(i) for i in range(101, 141)], [message(100)]]
        all_ids = []
        for _ in range(3):
            items, report = self.collect(pages)
            ids = [int(i["message_id"]) for i in items]
            all_ids.extend(ids)
            self.assertEqual(report[0]["newest_mid"], ids[-1])
            self.save(items)
        self.assertEqual(all_ids, list(range(101, 201)))

    def test_unreached_cursor_fails_closed(self):
        items, report = self.collect([[message(i) for i in range(150, 181)]], scroll=1)
        self.assertEqual(items, [])
        self.assertEqual(report[0]["status"], "failed")
        self.assertTrue(report[0]["gap_suspected"])
        self.assertEqual(wc.known_cursors(self.db)["-123"]["max_mid"], 100)

    def test_failed_group_never_returns_partial_messages(self):
        bad = message(102)
        bad["ts"] = "invalid"
        items, report = self.collect([[message(100), message(101), bad]])
        self.assertEqual(items, [])
        self.assertEqual(report[0]["status"], "failed")

    def test_missing_timestamp_or_wrong_peer_fails_closed(self):
        missing = message(101)
        missing["ts"] = 0
        for bad in (missing, message(101, peer="-999")):
            items, report = self.collect([[message(100), bad, message(102)]])
            self.assertEqual(items, [])
            self.assertEqual(report[0]["status"], "failed")

    def test_round_limit_preserves_per_group_cursor_order(self):
        pages = [[message(i) for i in range(100, 111)]]
        with patch.object(wc, "MAX_TOTAL", 3):
            items, report = self.collect(pages)
        self.assertEqual([i["message_id"] for i in items], ["101", "102", "103"])
        self.assertEqual(report[0]["newest_mid"], 103)
        self.assertEqual(report[0]["remaining"], 7)

    def test_search_does_not_use_keyboard_or_message_input(self):
        class SearchBrowser(wc.Browser):
            def __init__(self):
                self.expressions = []
                self.calls = []

            async def js(self, expression):
                self.expressions.append(expression)
                return False

            async def call(self, method, params=None):
                self.calls.append(method)

        br = SearchBrowser()
        self.assertFalse(asyncio.run(br._open_via_search("name", "-123")))
        self.assertIn(".sidebar-left input.input-search-input", br.expressions[0])
        self.assertEqual(br.calls, [])
        self.assertNotIn("Input.insertText", Path(wc.__file__).read_text(encoding="utf-8"))

    def test_search_results_require_matching_peer(self):
        br = wc.Browser("unused")
        with patch.object(br, "js", new=AsyncMock(side_effect=[True, None])) as js, \
             patch.object(br, "call", new=AsyncMock()) as call, \
             patch.object(wc.asyncio, "sleep", new=AsyncMock()):
            self.assertFalse(asyncio.run(br._open_via_search("buyer", "-123")))
        self.assertIn("data-peer-id", js.await_args_list[1].args[0])
        self.assertIn("=== want", js.await_args_list[1].args[0])
        call.assert_not_awaited()

    def test_private_peer_is_not_opened(self):
        br = wc.Browser("unused")
        with patch.object(br, "_open_via_folder") as folder, patch.object(br, "_open_via_search") as search:
            self.assertEqual(asyncio.run(br.open_group("user", "12345")), (False, "not_group_or_private"))
            folder.assert_not_called()
            search.assert_not_called()

    def test_unreadable_cursor_database_is_not_treated_as_empty(self):
        broken = self.path / "broken.sqlite3"
        broken.write_bytes(b"not sqlite")
        with self.assertRaises(sqlite3.DatabaseError):
            wc.known_cursors(broken)


if __name__ == "__main__":
    unittest.main()
