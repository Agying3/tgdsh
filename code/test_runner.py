import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent


class RunnerTests(unittest.TestCase):
    def test_missing_telegram_credentials_skip_observer_and_preserve_artifacts(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = os.environ.copy()
            env.pop("TELEGRAM_API_ID", None)
            env.pop("TELEGRAM_API_HASH", None)
            env["TMPDIR"] = tmp
            env["TELEGRAM_OBSERVER_LOCK"] = str(Path(tmp) / "lock")
            proc = subprocess.run([str(ROOT / "run_telethon_observer.sh")], cwd=ROOT, env=env, capture_output=True, text=True)
            self.assertEqual(proc.returncode, 2)
            self.assertIn('"observer_skipped":true', proc.stderr)
            self.assertEqual(list(Path(tmp).glob("telegram-observer-telethon.*.jsonl")), [])


if __name__ == "__main__":
    unittest.main()
