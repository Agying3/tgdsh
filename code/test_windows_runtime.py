"""Offline tests for Windows runtime configuration and process controls."""
import json
import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import windows_runtime as wr


class WindowsRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.patches = [
            patch.object(wr, "ROOT", root),
            patch.object(wr, "CONFIG", root / "config.json"),
            patch.object(wr, "DATA", root / "data"),
            patch.object(wr, "PID", root / "worker.pid"),
            patch.object(wr, "STOP", root / "worker.stop"),
            patch.object(wr, "LOCK", root / "worker.lock"),
            patch.object(wr, "LOG", root / "worker.log"),
            patch.object(wr, "DEFAULTS", wr.DEFAULTS | {
                "root": str(root),
                "database": str(root / "data" / "observer.sqlite3"),
                "session": str(root / "data" / "telethon"),
                "audit_database": str(root / "data" / "command-entry.sqlite3"),
                "outbox": str(root / "data" / "private-notify.sqlite3"),
                "state_database": str(root / "data" / "runtime-state.sqlite3"),
                "lock_file": str(root / "runtime.lock"),
                "pid_file": str(root / "runtime.pid"),
                "stop_file": str(root / "runtime.stop"),
                "log_file": str(root / "runtime.log"),
            }),
        ]
        for item in self.patches:
            item.start()

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.tmp.cleanup()

    def test_init_creates_user_config_and_runtime_directories(self):
        wr.init_config()
        self.assertTrue(wr.DATA.is_dir())
        config = json.loads(wr.CONFIG.read_text(encoding="utf-8"))
        self.assertEqual(config["scan_limit"], 200)
        self.assertEqual(config["interval_seconds"], 1020)
        self.assertEqual(set(config), {"root", "interval_seconds", "scan_limit", "groups_file",
                                       "database", "audit_database", "outbox", "state_database",
                                       "session", "lock_file", "pid_file", "stop_file", "log_file"})
        with self.assertRaises(FileExistsError):
            wr.init_config()

    def test_config_rejects_invalid_scan_interval(self):
        wr.CONFIG.write_text(json.dumps({"interval_seconds": 0}), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "interval_seconds"):
            wr.load_config()

    def test_config_rejects_private_path_escape(self):
        wr.CONFIG.write_text(json.dumps({"database": str(Path(self.tmp.name).parent / "outside.sqlite3")}), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "database"):
            wr.load_config()

    def test_config_rejects_log_path_escape(self):
        wr.CONFIG.write_text(json.dumps({"log_file": str(Path(self.tmp.name).parent / "runtime.log")}), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "log_file"):
            wr.load_config()

    def test_status_reports_missing_config_without_delegating(self):
        output = io.StringIO()
        with patch.object(wr, "RUNTIME_SCRIPT", Path(self.tmp.name) / "telethon_runtime.py"), redirect_stdout(output):
            self.assertEqual(wr.status(), 0)
        payload = json.loads(output.getvalue())
        self.assertFalse(payload["configured"])
        self.assertIn("未初始化", payload["message"])

    def test_status_missing_config_is_safe_when_runtime_file_exists(self):
        runtime_script = Path(self.tmp.name) / "telethon_runtime.py"
        runtime_script.write_text("", encoding="utf-8")
        with patch.object(wr, "RUNTIME_SCRIPT", runtime_script), patch.object(wr.subprocess, "run") as run:
            self.assertEqual(wr.status(), 0)
        run.assert_not_called()

    def test_status_reports_stale_pid_as_stopped(self):
        wr.CONFIG.write_text("{}", encoding="utf-8")
        wr.PID.write_text("999999999", encoding="ascii")
        with patch.object(wr, "process_alive", return_value=False):
            self.assertEqual(wr.status(), 0)

    def test_stop_reports_unavailable_without_runtime_module(self):
        self.assertEqual(wr.stop(), 2)
        self.assertFalse(wr.STOP.exists())

    def test_stop_reports_uninitialized_config_without_delegating(self):
        with patch.object(wr, "RUNTIME_SCRIPT", Path(self.tmp.name) / "telethon_runtime.py"), \
                redirect_stderr(io.StringIO()):
            self.assertEqual(wr.stop(), 2)

    def test_stop_delegates_to_resident_runtime(self):
        wr.CONFIG.write_text("{}", encoding="utf-8")
        runtime_script = self.tmp.name + "\\telethon_runtime.py"
        Path(runtime_script).write_text("", encoding="utf-8")
        with patch.object(wr, "RUNTIME_SCRIPT", Path(runtime_script)), patch.object(
                wr.subprocess, "run", return_value=type("Result", (), {"returncode": 0})()) as run:
            self.assertEqual(wr.stop(), 0)
        args = run.call_args.args[0]
        self.assertEqual(args[args.index("stop")], "stop")

    def test_login_maps_credentials_and_private_session_path(self):
        calls = {}

        class FakeClient:
            def __init__(self, session, api_id, api_hash, proxy=None):
                calls.update(session=session, api_id=api_id, api_hash=api_hash, proxy=proxy)

            def start(self):
                calls["started"] = True

            def disconnect(self):
                calls["disconnected"] = True

        wr.init_config()
        with patch.dict(os.environ, {"TELEGRAM_API_ID": "12345", "TELEGRAM_API_HASH": "hash"}, clear=False), \
                patch.dict(sys.modules, {"telethon": SimpleNamespace(TelegramClient=FakeClient)}):
            self.assertEqual(wr.login(), 0)
        self.assertEqual(calls["api_id"], 12345)
        self.assertEqual(calls["api_hash"], "hash")
        self.assertEqual(Path(calls["session"]).parent, wr.DATA)
        self.assertTrue(calls["started"])
        self.assertTrue(calls["disconnected"])
        self.assertNotIn("hash", wr.CONFIG.read_text(encoding="utf-8"))

    def test_login_requires_credentials_without_contacting_telethon(self):
        wr.init_config()
        with patch.dict(os.environ, {}, clear=True), patch.dict(sys.modules, {"telethon": None}):
            self.assertEqual(wr.login(), 2)

    def test_start_fails_closed_until_resident_runtime_is_integrated(self):
        wr.CONFIG.write_text("{}", encoding="utf-8")
        self.assertEqual(wr.start(), 2)
        self.assertFalse(wr.PID.exists())

    def test_start_requires_credentials_before_launch(self):
        wr.CONFIG.write_text("{}", encoding="utf-8")
        runtime_script = Path(self.tmp.name) / "telethon_runtime.py"
        runtime_script.write_text("", encoding="utf-8")
        with patch.object(wr, "RUNTIME_SCRIPT", runtime_script), patch.object(wr, "ensure_private_dirs"), \
                patch.dict(os.environ, {}, clear=True), \
                patch.object(wr.subprocess, "run") as run:
            self.assertEqual(wr.start(), 2)
        run.assert_not_called()

    def test_start_delegates_to_resident_runtime_only(self):
        wr.CONFIG.write_text("{}", encoding="utf-8")
        runtime_script = self.tmp.name + "\\telethon_runtime.py"
        Path(runtime_script).write_text("", encoding="utf-8")
        with patch.object(wr, "RUNTIME_SCRIPT", Path(runtime_script)), patch.dict(
                os.environ, {"TELEGRAM_API_ID": "123", "TELEGRAM_API_HASH": "abc"}), patch.object(
                wr.subprocess, "run", return_value=type("Result", (), {"returncode": 0})()) as run:
            self.assertEqual(wr.start(), 0)
        args = run.call_args.args[0]
        self.assertEqual(args[args.index("start")], "start")
        self.assertIn("telethon_runtime.py", args[1])
        self.assertNotIn("telethon_collector.py", " ".join(args))
        self.assertEqual(args[args.index("--config") + 1], str(wr.CONFIG))
        self.assertNotIn("TELEGRAM_API_HASH", " ".join(args))

    def test_status_delegates_to_resident_runtime(self):
        wr.CONFIG.write_text("{}", encoding="utf-8")
        runtime_script = self.tmp.name + "\\telethon_runtime.py"
        Path(runtime_script).write_text("", encoding="utf-8")
        with patch.object(wr, "RUNTIME_SCRIPT", Path(runtime_script)), patch.object(
                wr.subprocess, "run", return_value=type("Result", (), {"returncode": 0})()) as run:
            self.assertEqual(wr.status(), 0)
        args = run.call_args.args[0]
        self.assertEqual(args[args.index("status")], "status")


if __name__ == "__main__":
    unittest.main()
