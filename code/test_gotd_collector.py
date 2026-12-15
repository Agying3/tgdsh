import json
import io
import subprocess
import sys
from unittest.mock import patch
import tempfile
import threading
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
        self.assertEqual(build_argv("tg.exe", "history", peer="@demo", prefix=["--config", "x.yaml", "--proxy", "socks5://127.0.0.1:1"])[1:5], ["--config", "x.yaml", "--proxy", "socks5://127.0.0.1:1"])
        with self.assertRaises(ValueError): build_argv("tg.exe", "chats", prefix=["--shell", "x"])

    def test_jsonl_protocol_and_unknown_fields_are_isolated(self):
        rows = parse_jsonl('{"id":1,"text":"x","future_field":true}\n')
        self.assertEqual(rows[0]["id"], 1)
        with self.assertRaises(TgCliProtocolError): parse_jsonl("not-json\n")

    def test_pretty_history_envelope_expands_to_message_rows(self):
        raw = json.dumps({"schema": "tg.history.v1", "data": {
            "peer": "-1", "messages": [{"id": 4, "text": "message", "from": {"id": 8}}]}},
            ensure_ascii=False, indent=2)
        self.assertEqual(parse_jsonl(raw), [{"id": 4, "text": "message", "from": {"id": 8}}])

    def test_history_validates_type_and_id_before_returning_messages(self):
        row = {"id": 4, "text": "message"}
        fake = FakeProcess({"history": json.dumps({"data": {
            "peer": {"type": "user", "id": 9}, "messages": [row]}})})
        client = TgCliProcess(runner=fake)
        self.assertEqual(client.read("history", peer="id:9", expected_peer=("user", "9")), [row])
        with self.assertRaises(TgCliProtocolError):
            client.read("history", peer="id:9", expected_peer=("channel", "9"))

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

    @unittest.skipUnless(sys.platform == "win32", "Windows console behavior")
    def test_background_reads_and_watch_have_no_console_window(self):
        probe = [sys.executable, "-c", "import ctypes,json; print(json.dumps(dict("
                 "window=bool(ctypes.windll.kernel32.GetConsoleWindow()))))"]
        client = TgCliProcess()
        with patch("gotd_collector.build_argv", return_value=probe):
            self.assertEqual(client.read("chats"), [{"window": False}])
            with client.open_watch() as stream:
                stdout, _ = stream.communicate(timeout=5)
                self.assertEqual(stream.returncode, 0)
                self.assertEqual(json.loads(stdout), {"window": False})

    def test_watch_failure_does_not_log_command_or_message(self):
        from gotd_collector import GotdWatchService
        client = TgCliProcess()
        watcher = GotdWatchService(client, {("channel", "1"): GroupSpec("g")}, None)
        watcher.on_status = lambda *_: watcher.stop_event.set()
        with patch.object(client, "open_watch", side_effect=OSError("private data")), \
             self.assertLogs("gotd_collector", level="WARNING") as logs:
            watcher._run()
        self.assertIn("OSError", logs.output[0])
        self.assertNotIn("private data", str(logs.output))

    def test_watch_uses_read_only_array(self):
        calls = []
        class Stream:
            stdout = io.StringIO('{"id":2,"text":"live"}\n')
            def wait(self): return 0
            def poll(self): return 0
        def popen(argv, **kwargs):
            calls.append((argv, kwargs))
            return Stream()
        stream = GotdCollector(process=TgCliProcess("tg.exe", popen=popen)).watch("-1")
        self.assertIsInstance(stream.stdout, io.StringIO)
        self.assertEqual(calls[0][0], ["tg.exe", "--output", "json", "watch", "-1"])
        self.assertFalse(calls[0][1]["shell"])

    def test_watch_service_streams_only_the_configured_group(self):
        calls = []
        class Stream:
            def __init__(self):
                self.stdout = io.StringIO(
                    '{"peer":{"type":"channel","id":1},"message":{"id":2,"out":false,"from":{"id":9},"text":"new","date":123}}\n'
                    '{"peer":{"type":"user","id":1},"message":{"id":3,"out":false,"text":"private"}}\n'
                    '{"peer":{"type":"channel","id":2},"message":{"id":4,"out":false,"text":"outside"}}\n'
                    '{"message":{"id":5,"out":false,"text":"missing peer"}}\n'
                    '{"peer":{"type":"channel","id":1},"message":{"id":6,"out":false,"media":"photo"}}\n'
                    '{"peer":{"type":"user","id":11},"message":{"id":7,"out":false,"text":"operator query"}}\n')
            def wait(self, timeout=None): return 0
            def poll(self): return 0
            def terminate(self): pass
            def kill(self): pass
        def popen(argv, **kwargs):
            calls.append((argv, kwargs))
            return Stream()
        items, statuses = [], []
        disconnected = threading.Event()
        operator = threading.Event()
        operator_messages = []
        def on_message(item):
            items.append(item)
        def on_status(peer, status, error):
            statuses.append((peer, status, error))
            if status == "disconnected":
                disconnected.set()
        runner = FakeProcess({"chats": '{"data":{"chats":[{"peer":{"type":"channel","id":1,"username":"Allowed"}},{"peer":{"type":"user","id":2,"username":"unresolved"}}]}}'})
        process = TgCliProcess("tg.exe", popen=popen, runner=runner)
        service = GotdCollector(process=process).watch_service(
            [GroupSpec("allowed", "allowed"), GroupSpec("@unresolved")], on_message,
            on_status=on_status,
            operator_id="11", on_operator_activity=operator.set,
            on_operator_message=operator_messages.append,
            reconnect_delay=10)
        service.start()
        try:
            self.assertTrue(disconnected.wait(2))
        finally:
            service.stop()
        self.assertEqual([(item["group_peer"], item["message_id"], item["text"]) for item in items],
                         [("allowed", "2", "new")])
        self.assertEqual([call[0] for call in calls], [["tg.exe", "--output", "json", "watch"]])
        self.assertFalse(calls[0][1]["shell"])
        self.assertIn(("allowed", "watching", None), statuses)
        self.assertTrue(operator.is_set())
        self.assertEqual([(m["id"], m["text"], m["from"]["id"]) for m in operator_messages],
                         [(7, "operator query", 11)])

    def test_rejected_event_clears_after_next_valid_group_message(self):
        from gotd_collector import GotdWatchService
        class Stream:
            stdout = io.StringIO(
                '{"peer":{"type":"channel","id":1},"message":{"out":false,"text":"missing id"}}\n'
                '{"peer":{"type":"channel","id":1},"message":{"id":2,"out":false,"text":"valid"}}\n')
        statuses, items = [], []
        service = GotdWatchService(None, {("channel", "1"): GroupSpec("g", "group")}, items.append,
                                   on_status=lambda *args: statuses.append(args))
        self.assertTrue(service._read_events(Stream()))
        self.assertEqual([event[1] for event in statuses], ["event_rejected", "watching"])
        self.assertEqual([item["message_id"] for item in items], ["2"])

    def test_one_shot_work_terminates_watch_before_getting_access(self):
        from gotd_collector import GotdWatchService
        calls = []
        class Stream:
            def poll(self): return None
            def terminate(self): calls.append("stop")
            def wait(self, timeout): calls.append("wait")
        watcher = GotdWatchService(None, {}, None)
        watcher.proc = Stream()
        with watcher.exclusive():
            calls.append("one-shot request")
        self.assertEqual(calls, ["stop", "wait", "one-shot request"])


if __name__ == "__main__": unittest.main()
