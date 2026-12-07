"""Offline tests for the time-boxed polling window (no browser, no network)."""
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import poll_loop as pl


class FakeClock:
    def __init__(self):
        self.t = 1000.0

    def now(self):
        return self.t

    def sleep(self, seconds):
        self.t += seconds


def make_outbox(path: Path, rows) -> None:
    conn = sqlite3.connect(str(path))
    conn.execute(
        "CREATE TABLE private_notification_outbox (destination TEXT, group_peer TEXT,"
        " message_id TEXT, payload TEXT, payload_hash TEXT, status TEXT, attempt INTEGER,"
        " remote_id TEXT, last_error TEXT, created_at TEXT, updated_at TEXT,"
        " PRIMARY KEY (destination, group_peer, message_id))")
    for row in rows:
        conn.execute(
            "INSERT INTO private_notification_outbox (destination, group_peer, message_id, payload,"
            " status, attempt) VALUES ('@Agying3', ?, ?, 'x', ?, 0)", row)
    conn.commit()
    conn.close()


class LockTests(unittest.TestCase):
    def test_second_instance_is_refused_with_pid(self):
        tmp = Path(tempfile.mkdtemp())
        lock, pid = tmp / "l.lock", tmp / "l.pid"
        fh, existing = pl.acquire_lock(lock, pid)
        self.assertIsNotNone(fh)
        self.assertIsNone(existing)
        self.assertEqual(int(pid.read_text().strip()), __import__("os").getpid())
        fh2, existing2 = pl.acquire_lock(lock, pid)
        self.assertIsNone(fh2)
        self.assertEqual(existing2, pid.read_text().strip())
        pl.release_lock(fh, pid)
        self.assertFalse(pid.exists())
        fh3, existing3 = pl.acquire_lock(lock, pid)
        self.assertIsNotNone(fh3, "lock must be reusable after release")
        pl.release_lock(fh3, pid)

    def test_read_pid_is_none_when_missing(self):
        self.assertIsNone(pl.read_pid(Path(tempfile.mkdtemp()) / "none.pid"))


class PendingScopeTests(unittest.TestCase):
    def test_only_sendable_pending_rows_count(self):
        tmp = Path(tempfile.mkdtemp())
        db = tmp / "o.sqlite3"
        make_outbox(db, [
            ("__ack__", "a1", "pending"),
            ("__cmd__", "c1", "pending"),
            ("__lead__", "l1", "pending"),
            ("__round__", "r1", "pending"),
            ("__probe__", "p1", "unknown"),
            ("__cmd__", "c2", "sent"),
            ("__cmd__", "c3", "unknown"),
            ("__cmd__", "c4", "failed"),
        ])
        self.assertEqual(pl.pending_count(db), 3, "round/probe/terminal rows must not be flushable")

    def test_missing_outbox_counts_zero(self):
        self.assertEqual(pl.pending_count(Path(tempfile.mkdtemp()) / "absent.sqlite3"), 0)


class WindowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.log = self.tmp / "loop.log"
        self.stop = self.tmp / "loop.stop"
        self.clock = FakeClock()
        self.events = []

    def run_window(self, pending_seq, poll_report=None, **kw):
        seq = list(pending_seq)

        def pending():
            return seq.pop(0) if seq else 0

        def poll():
            return {"code": 0, "report": poll_report or {"incoming": 1,
                                                          "results": [{"intent": "targets"}]}, "err": ""}

        def flush():
            return {"code": 0, "items": [{"scope": "__ack__", "message_id": "ack:1",
                                          "row": {"status": "sent", "remote_id": "9",
                                                  "payload": "1"}}], "err": ""}

        base = dict(max_seconds=60, clock=self.clock.now, sleep=self.clock.sleep,
                    poll=poll, flush=flush, pending=pending,
                    browser_start=lambda log_fn=None: self.events.append("start"),
                    browser_stop=lambda log_fn=None: self.events.append("stop"),
                    log_fn=lambda m: pl.log_line(m, self.log), stop_file=self.stop,
                    interval=(15, 20), jitter=lambda a, b: 15)
        base.update(kw)
        return pl.run_window(**base)

    def test_window_exits_at_deadline(self):
        start = self.clock.t
        summary = self.run_window([0] * 100)
        self.assertLessEqual(summary["ended"] - start, 61)
        self.assertGreaterEqual(summary["ended"] - start, 60)
        self.assertEqual(summary["stopped"], "window")

    def test_flush_only_when_pending(self):
        calls = []
        flushes = {"n": 0}

        def flush():
            flushes["n"] += 1
            return {"code": 0, "items": [], "err": ""}

        self.run_window([0, 0, 1, 0, 2], flush=flush, max_seconds=100)
        self.assertEqual(flushes["n"], 2, "flush must run exactly when pending > 0")

    def test_cleanup_closes_browser_and_files(self):
        fh, _ = pl.acquire_lock(self.tmp / "l.lock", self.tmp / "l.pid")
        pl.release_lock(fh, self.tmp / "l.pid")
        self.stop.write_text("stop")
        summary = self.run_window([0] * 10)
        self.assertEqual(summary["stopped"], "stop-flag")
        self.assertIn("start", self.events)
        self.assertIn("stop", self.events, "browser must be closed before exit")

    def test_log_records_counts_and_remote_ids(self):
        self.run_window([1, 0], max_seconds=40)
        text = self.log.read_text(encoding="utf-8")
        self.assertRegex(text, r"^\[\d{4}-\d\d-\d\d \d\d:\d\d:\d\d")
        self.assertIn("poll #1: incoming=1 handled=1 new=0", text)
        self.assertIn("remote_id=9", text)
        self.assertIn("window closed: stopped=window", text)

    def test_unknown_is_never_resent(self):
        def flush():
            return {"code": 0, "items": [{"scope": "__cmd__", "message_id": "c1",
                                          "row": {"status": "unknown", "remote_id": None,
                                                  "payload": "x"}}], "err": ""}

        self.run_window([1, 0], flush=flush, max_seconds=40)
        text = self.log.read_text(encoding="utf-8")
        self.assertIn("not sent", text)
        self.assertNotIn("remote_id=", text.replace("remote_id=None", ""))

    def test_no_daemon_markers_in_code(self):
        import ast
        tree = ast.parse(Path(pl.__file__).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            body = getattr(node, "body", None)
            if isinstance(body, list) and body and isinstance(body[0], ast.Expr) \
                    and isinstance(body[0].value, ast.Constant) and isinstance(body[0].value.value, str):
                body[0].value.value = ""
        code = ast.unparse(tree).lower()
        for marker in ("crontab", "systemd", "schedule.every", "keepalive", "daemon=true"):
            self.assertNotIn(marker, code, f"{marker} must not appear as code in the loop")

    def test_auto_scan_runs_immediately_and_on_interval(self):
        calls = []

        def scan():
            calls.append(1)
            return {"sent": []}

        self.run_window([0] * 100, max_seconds=120, scan=scan, scan_interval_seconds=30)
        self.assertGreaterEqual(len(calls), 4, "scan runs at start and every interval")
        self.assertLessEqual(len(calls), 6, "no catch-up storm")

    def test_scan_failure_does_not_exit_loop(self):
        def scan():
            raise RuntimeError("collect exploded")

        summary = self.run_window([0] * 100, max_seconds=60, scan=scan, scan_interval_seconds=20)
        self.assertEqual(summary["stopped"], "window")
        text = self.log.read_text(encoding="utf-8")
        self.assertIn("auto-scan error", text)

    def test_scan_disabled_when_zero(self):
        summary = self.run_window([0] * 100, scan=None, scan_interval_seconds=0, max_seconds=40)
        self.assertEqual(summary["scans"], 0)

    def test_stop_command_only_sets_flag(self):
        args = type("A", (), {"stop_file": str(self.stop), "pidfile": str(self.tmp / "n.pid")})()
        self.assertEqual(pl.cmd_stop(args), 0)
        self.assertTrue(self.stop.exists())


if __name__ == "__main__":
    unittest.main()
