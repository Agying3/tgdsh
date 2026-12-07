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
                "database": str(root / "data" / "observer.sqlite3"),
                "session": str(root / "data" / "telethon"),
                "capture_dir": str(root / "data" / "captures"),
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
        self.assertTrue(Path(wr.DEFAULTS["capture_dir"]).is_dir())
        self.assertEqual(json.loads(wr.CONFIG.read_text(encoding="utf-8"))["scan_limit"], 200)
        with self.assertRaises(FileExistsError):
            wr.init_config()

    def test_config_rejects_invalid_worker_count(self):
        wr.CONFIG.write_text(json.dumps({"workers": 0}), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "workers"):
            wr.load_config()

    def test_status_reports_stale_pid_as_stopped(self):
        wr.CONFIG.write_text("{}", encoding="utf-8")
        wr.PID.write_text("999999999", encoding="ascii")
        with patch.object(wr, "process_alive", return_value=False):
            self.assertEqual(wr.status(), 0)

    def test_stop_reports_unavailable_without_terminating_process(self):
        self.assertEqual(wr.stop(), 2)
        self.assertFalse(wr.STOP.exists())

    def test_start_fails_closed_until_integrated(self):
        wr.CONFIG.write_text("{}", encoding="utf-8")
        self.assertEqual(wr.start(), 2)
        self.assertFalse(wr.PID.exists())


if __name__ == "__main__":
    unittest.main()
