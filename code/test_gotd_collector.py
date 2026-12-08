import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from gotd_collector import (GotdCollector, GroupSpec, TgCliProcess, TgCliProtocolError,
                            build_argv, load_groups, parse_jsonl)
from telegram_store import TelegramStore


class FakeProcess:
    def __init__(self, outputs, failures=None):
        self.outputs = outputs
        self.failures = failures or set()
        self.calls = []

    def __call__(self, argv, **kwargs):
        self.calls.append((argv, kwargs))
        operation = next(token for token in argv if token in {"folders", "chats", "history", "watch"})
        if operation in self.failures:
            raise subprocess.CalledProcessError(2, argv)
        class Result:
            stdout = self.outputs.get(operation, "")
        return Result()


class GotdCollectorTests(unittest.TestCase):
    def test_only_read_operations_are_buildable(self):
        self.assertEqual(build_argv("tg.exe", "folders"), ["tg.exe", "--output", "json", "folders", "list"])
        self.assertEqual(build_argv("tg.exe", "chats"), ["tg.exe", "--output", "json", "chats", "list"])
        self.assertEqual(build_argv("tg.exe", "history", peer="-1", limit=3),
                         ["tg.exe", "--output", "json", "history", "-1", "--limit", "3"])
        self.assertEqual(build_argv("tg.exe", "watch", peer="-1"),
                         ["tg.exe", "--output", "json", "watch", "-1"])
        with self.assertRaises(ValueError): build_argv("tg.exe", "send")

    def test_jsonl_protocol_and_unknown_fields_are_isolated(self):
        rows = parse_jsonl('{"id":1,"text":"x","future_field":true}\n')
        self.assertEqual(rows[0]["id"], 1)
        with self.assertRaises(TgCliProtocolError): parse_jsonl("not-json\n")

    def test_nested_from_fields_keep_message_when_sender_id_is_missing(self):
        group = GroupSpec("@demo", "demo")
        row = {"id": 3, "date": "now", "text": "hello", "from": {"name": "Alice", "username": "alice"}}
        normalized = __import__("gotd_collector").normalize_message(row, group)
        self.assertEqual(normalized["sender"], "Alice")
        self.assertEqual(normalized["sender_peer"], "")
        self.assertTrue(normalized["identity_weak"])

    def test_disabled_groups_are_filtered(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "groups.json"
            path.write_text(json.dumps({"groups": [{"peer": "-1", "enabled": True}, {"peer": "-2", "enabled": False}]}), encoding="utf-8")
            self.assertEqual([g.peer for g in load_groups(path)], ["-1"])

    def test_fake_batch_persists_and_advances_cursor_only_after_success(self):
        outputs = {"folders": '{"name":"groups"}\n', "chats": '{"peer":"-1"}\n',
                   "history": '{"id":1,"sender_id":7,"text":"hello","date":"t1"}\n'}
        fake = FakeProcess(outputs)
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "obs.sqlite3"
            result = GotdCollector(process=TgCliProcess(runner=fake)).collect_batch([GroupSpec("-1", "g")], db)
            self.assertEqual([i["message_id"] for i in result.items], ["1"])
            store = TelegramStore(db)
            self.assertEqual(store.group_cursor("-1"), 1)
            store.close()
            fake.failures.add("history")
            failed = GotdCollector(process=TgCliProcess(runner=fake)).collect_batch([GroupSpec("-1", "g")], db)
            self.assertEqual(failed.report[0]["status"], "failed")
            store = TelegramStore(db)
            self.assertEqual(store.group_cursor("-1"), 1)
            store.close()

    def test_watch_uses_read_only_array(self):
        fake = FakeProcess({"watch": '{"id":2,"text":"live"}\n'})
        GotdCollector(process=TgCliProcess(runner=fake)).watch("-1")
        self.assertEqual(fake.calls[0][0], ["tg.exe", "--output", "json", "watch", "-1"])
        self.assertTrue(all(call[1]["shell"] is False for call in fake.calls))


if __name__ == "__main__": unittest.main()
