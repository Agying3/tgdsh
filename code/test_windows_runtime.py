"""Offline tests for Windows runtime configuration and process controls."""
import json
import tempfile
import unittest
from pathlib import Path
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
                                       "session", "lock_file", "pid_file", "stop_file"})
        with self.assertRaises(FileExistsError):
            wr.init_config()

    def test_config_rejects_invalid_scan_interval(self):
        wr.CONFIG.write_text(json.dumps({"interval_seconds": 0}), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "interval_seconds"):
            wr.load_config()

    def test_status_reports_stale_pid_as_stopped(self):
        wr.CONFIG.write_text("{}", encoding="utf-8")
        wr.PID.write_text("999999999", encoding="ascii")
        missing_runtime = Path(self.tmp.name) / "missing_telethon_runtime.py"
        with patch.object(wr, "RUNTIME_SCRIPT", missing_runtime), \
                patch.object(wr, "process_alive", return_value=False):
            self.assertEqual(wr.status(), 0)

    def test_stop_reports_unavailable_without_runtime_module(self):
        missing_runtime = Path(self.tmp.name) / "missing_telethon_runtime.py"
        with patch.object(wr, "RUNTIME_SCRIPT", missing_runtime):
            self.assertEqual(wr.stop(), 2)
        self.assertFalse(wr.STOP.exists())

    def test_stop_delegates_to_resident_runtime(self):
        runtime_script = Path(self.tmp.name) / "telethon_runtime.py"
        Path(runtime_script).write_text("", encoding="utf-8")
        with patch.object(wr, "RUNTIME_SCRIPT", Path(runtime_script)), patch.object(
                wr.subprocess, "run", return_value=type("Result", (), {"returncode": 0})()) as run:
            self.assertEqual(wr.stop(), 0)
        args = run.call_args.args[0]
        self.assertEqual(args[args.index("stop")], "stop")

    def test_start_fails_closed_until_resident_runtime_is_integrated(self):
        wr.CONFIG.write_text("{}", encoding="utf-8")
        missing_runtime = Path(self.tmp.name) / "missing_telethon_runtime.py"
        with patch.object(wr, "RUNTIME_SCRIPT", missing_runtime):
            self.assertEqual(wr.start(), 2)
        self.assertFalse(wr.PID.exists())

    def test_start_delegates_to_resident_runtime_only(self):
        wr.CONFIG.write_text("{}", encoding="utf-8")
        runtime_script = Path(self.tmp.name) / "telethon_runtime.py"
        Path(runtime_script).write_text("", encoding="utf-8")
        with patch.object(wr, "RUNTIME_SCRIPT", Path(runtime_script)), patch.object(
                wr.subprocess, "run", return_value=type("Result", (), {"returncode": 0})()) as run:
            self.assertEqual(wr.start(), 0)
        args = run.call_args.args[0]
        self.assertEqual(args[args.index("start")], "start")
        self.assertIn("telethon_runtime.py", args[1])
        self.assertNotIn("telethon_collector.py", " ".join(args))

    def test_status_delegates_to_resident_runtime(self):
        runtime_script = self.tmp.name + "\\telethon_runtime.py"
        Path(runtime_script).write_text("", encoding="utf-8")
        with patch.object(wr, "RUNTIME_SCRIPT", Path(runtime_script)), patch.object(
                wr.subprocess, "run", return_value=type("Result", (), {"returncode": 0})()) as run:
            self.assertEqual(wr.status(), 0)
        args = run.call_args.args[0]
        self.assertEqual(args[args.index("status")], "status")


if __name__ == "__main__":
    unittest.main()
