"""Offline contract checks between Windows setup and the resident runtime."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import windows_runtime as windows
from telethon_runtime import RuntimeConfig


class WindowsRuntimeIntegrationTests(unittest.TestCase):
    def test_windows_generated_config_drives_resident_status_and_stop(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir) / "DSHTargetBot"
            config_path = root / "config.json"
            data_dir = root / "data"
            defaults = windows.DEFAULTS | {
                "root": str(root),
                "database": str(data_dir / "telegram-observation.sqlite3"),
                "audit_database": str(data_dir / "command-entry.sqlite3"),
                "outbox": str(data_dir / "private-notify.sqlite3"),
                "state_database": str(data_dir / "runtime-state.sqlite3"),
                "session": str(data_dir / "telethon"),
                "lock_file": str(root / "runtime.lock"),
                "pid_file": str(root / "runtime.pid"),
                "stop_file": str(root / "runtime.stop"),
            }

            with patch.object(windows, "ROOT", root), \
                    patch.object(windows, "CONFIG", config_path), \
                    patch.object(windows, "DATA", data_dir), \
                    patch.object(windows, "DEFAULTS", defaults):
                windows.init_config()

            runtime_config = RuntimeConfig.from_dict(json.loads(config_path.read_text(encoding="utf-8")))
            self.assertEqual(runtime_config.interval_seconds, 1020)
            for name in ("database", "audit_database", "outbox", "state_database", "session",
                         "lock_file", "pid_file", "stop_file"):
                self.assertTrue(Path(getattr(runtime_config, name)).is_relative_to(root), name)

            runtime_script = Path(__file__).with_name("telethon_runtime.py")
            base_command = [sys.executable, str(runtime_script), "--config", str(config_path)]
            status = subprocess.run(base_command[:2] + ["status"] + base_command[2:],
                                    cwd=runtime_script.parent, check=True, capture_output=True,
                                    text=True, timeout=10)
            status_data = json.loads(status.stdout)
            self.assertFalse(status_data["running"])
            self.assertFalse(status_data["stop_requested"])

            subprocess.run(base_command[:2] + ["stop"] + base_command[2:], cwd=runtime_script.parent,
                           check=True, capture_output=True, text=True, timeout=10)
            stopped = subprocess.run(base_command[:2] + ["status"] + base_command[2:],
                                     cwd=runtime_script.parent, check=True, capture_output=True,
                                     text=True, timeout=10)
            self.assertTrue(json.loads(stopped.stdout)["stop_requested"])
            self.assertTrue((root / "runtime.stop").exists())


if __name__ == "__main__":
    unittest.main()
