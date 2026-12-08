"""Offline runtime tests with fake collector, JEV, DSH and operator transport."""
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import command_entry as commands
import web_runtime as wr
from gotd_collector import GotdCollector, TgCliProcess
from dsh_review import DSHSessionAdapter, ReviewQueue
from review_notify import NotificationOutbox


def item(mid, score_group="-123", sender="55"):
    return {"group_peer": score_group, "message_id": str(mid), "sender_peer": sender,
            "sender": "buyer", "time": "2026-12-07T10:00:00+08:00",
            "text": f"采购 CCMax {mid}", "context": [], "mentions": [], "source_file": "fake"}


class FakeAdapter(DSHSessionAdapter):
    name = "fake"
    interface_verified = True
    def __init__(self): self.calls = []
    def review(self, candidate):
        self.calls.append(candidate)
        return {"decision": "lead", "target_fit": "yes", "reason": "明确求购", "evidence": candidate["text"]}


def fake_jev(items, workers, store):
    return [{"item": i, "answers": {"purchase_intent_score": {"noul": 0.5 if i["message_id"] == "1" else 0.7}},
             "model": "fake", "cache_key": "k" + i["group_peer"] + i["message_id"], "usage": {}, "error": None}
            for i in items]


class WebRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.config = wr.Config(self.root, self.root / "groups.json")
        self.adapter = FakeAdapter()
        self.saved = commands.LEAD_STATES, commands.GROUP_NAMES

    def tearDown(self):
        commands.LEAD_STATES, commands.GROUP_NAMES = self.saved
        self.tmp.cleanup()

    def runtime(self, items=(), adapter=None, poll=None, flush=None, collector=None):
        runtime = wr.WebRuntime(self.config, collector=collector or (lambda cfg: (list(items), [])),
                                jev=fake_jev, adapter=adapter or self.adapter, poll=poll, flush=flush or (lambda *a, **k: []))
        runtime.prepare()
        return runtime

    def test_strict_threshold_and_single_sender_notification(self):
        runtime = self.runtime([item(1), item(2), item(3, "-456")])
        result = runtime.scan()
        self.assertEqual(result["enqueued"], 2)
        self.assertEqual([c["message_id"] for c in self.adapter.calls], ["2", "3"])
        self.assertEqual(result["lead_notifications"], 1)
        db = sqlite3.connect(self.config.outbox)
        try:
            self.assertEqual(db.execute("SELECT destination,group_peer FROM private_notification_outbox").fetchall(),
                             [(commands.DESTINATION, commands.LEAD_SCOPE)])
        finally:
            db.close()

    def test_fake_gotd_jev_model_persistence_and_dedupe_end_to_end(self):
        class Process:
            def __init__(self): self.calls = []
            def __call__(self, argv, **kwargs):
                self.calls.append(argv)
                operation = next(x for x in argv if x in {"folders", "chats", "history"})
                rows = {"folders": '{"name":"groups"}\n', "chats": '{"peer":"-123"}\n',
                        "history": '{"id":2,"sender_id":55,"text":"采购 CCMax 2","date":"t"}\n'}
                return type("Result", (), {"stdout": rows[operation]})()
        process = Process()
        def collect(config):
            result = GotdCollector(process=TgCliProcess(runner=process)).collect_batch(
                [__import__("gotd_collector").GroupSpec("-123", "g")], config.database)
            return result.items, result.report
        model = FakeAdapter()
        runtime = self.runtime(adapter=model, collector=collect)
        result = runtime.scan()
        self.assertEqual(result["queue"]["completed"], 1)
        self.assertEqual(len(model.calls), 1)
        self.assertEqual(runtime.scan()["lead_notifications"], 0)
        self.assertEqual(len(model.calls), 1)
        db = sqlite3.connect(self.config.database)
        self.assertEqual(db.execute("SELECT decision,ccmax_fit FROM llm_reviews").fetchone(), ("lead", "yes"))
        self.assertEqual(db.execute("SELECT COUNT(*) FROM review_queue").fetchone()[0], 1)
        db.close()
        self.assertTrue(all("--output" in argv for argv in process.calls))

    def test_no_candidates_no_dsh_call(self):
        result = self.runtime([item(1)]).scan()
        self.assertEqual(result["enqueued"], 0)
        self.assertEqual(self.adapter.calls, [])

    def test_unverified_adapter_leaves_pending(self):
        adapter = FakeAdapter()
        adapter.interface_verified = False
        result = self.runtime([item(2)], adapter=adapter).scan()
        self.assertEqual(result["review_adapter"], "unavailable_unconfigured_or_unverified")
        self.assertEqual(result["queue"]["pending"], 1)
        self.assertEqual(adapter.calls, [])

    def test_missing_direct_review_adapter_keeps_candidate_pending(self):
        runtime = wr.WebRuntime(self.config, collector=lambda cfg: ([item(2)], []), jev=fake_jev)
        runtime.prepare()
        result = runtime.scan()
        self.assertEqual(result["queue"]["pending"], 1)
        self.assertEqual(result["review_adapter"], "unavailable_unconfigured_or_unverified")

    def test_adjacent_context_is_persisted_and_delivered_after_restart(self):
        adapter = FakeAdapter()
        adapter.interface_verified = False
        runtime = self.runtime([item(50)], adapter=adapter)
        from telegram_store import TelegramStore
        store = TelegramStore(self.config.database)
        neighbours = [item(i, sender=str(1000 + i)) for i in range(1, 100) if i != 50]
        neighbours.append(item(49, score_group="-999", sender="888"))
        store.insert_messages(neighbours)
        store.conn.execute("UPDATE messages SET processed=1")
        store.conn.commit()
        store.close()
        runtime.scan()
        queue = ReviewQueue(self.config.database)
        payload = json.loads(queue.pending()[0]["payload_json"])
        queue.close()
        self.assertEqual(payload["context_before"], [f"采购 CCMax {i}" for i in range(30, 50)])
        self.assertEqual(payload["context_after"], [f"采购 CCMax {i}" for i in range(51, 71)])
        second = self.runtime()
        second.scan()
        self.assertEqual(self.adapter.calls[0]["context_before"], payload["context_before"])
        self.assertEqual(self.adapter.calls[0]["context_after"], payload["context_after"])

    def test_restart_recovers_local_work_even_when_cdp_fails(self):
        first = self.runtime([item(2)])
        from telegram_store import TelegramStore
        store = TelegramStore(self.config.database)
        store.insert_messages([item(2)])
        store.close()
        def broken(_): raise OSError("CDP down")
        second = self.runtime(collector=broken)
        result = second.scan()
        self.assertEqual(result["collector_error"], "OSError")
        self.assertEqual(result["queue"]["completed"], 1)
        self.assertEqual(len(self.adapter.calls), 1)
        queue = ReviewQueue(self.config.database)
        queue.db.execute("UPDATE review_queue SET status='running'")
        queue.close()
        self.assertEqual(first.prepare(), 1)
        queue = ReviewQueue(self.config.database)
        self.assertEqual(queue.status()["pending"], 1)
        queue.close()

    def test_operator_outputs_use_fixed_peer_only(self):
        calls = []
        def poll(cdp, store, db, dry_run):
            return {"identity_ok": True, "results": [{"message_id": "9", "allowed": True,
                     "first_time": True, "intent": "help", "reply": "回复"}]}
        def flush(cdp, outbox, **kwargs):
            box = NotificationOutbox(outbox)
            try:
                calls.extend([tuple(r) for r in box.db.execute("SELECT destination,group_peer FROM private_notification_outbox")])
            finally: box.close()
        runtime = self.runtime(poll=poll, flush=flush)
        runtime.poll_operator()
        runtime.flush(self.config.cdp, str(self.config.outbox), send=True, dry_run=False)
        self.assertEqual({row[0] for row in calls}, {commands.DESTINATION})
        self.assertEqual({row[1] for row in calls}, {commands.ACK_SCOPE, commands.REPLY_SCOPE})

    def test_single_instance_and_stop_status(self):
        first = wr.InstanceLock(self.config.lock)
        second = wr.InstanceLock(self.config.lock)
        self.assertTrue(first.acquire())
        try:
            self.assertFalse(second.acquire())
            self.assertTrue(wr.status(self.config)["running"])
        finally: first.release()
        self.assertFalse(wr.status(self.config)["running"])

    def test_paused_state_survives_prepare_restart(self):
        runtime = self.runtime()
        store = commands.CommandStore(str(self.config.audit))
        store.set_scans_paused(True)
        store.close()
        restarted = self.runtime()
        status = wr.status(self.config)
        self.assertTrue(status["scans_paused"])
        collected = []
        restarted.collector = lambda cfg: (collected.append(True) or [], [])
        result = restarted.scan()
        self.assertTrue(result["paused"])
        self.assertEqual(collected, [])

    def test_pause_resume_commands_change_persisted_scan_state(self):
        runtime = self.runtime()
        store = commands.CommandStore(str(self.config.audit))
        store.queue_instruction(commands.ALLOWED_PEER, "p1", "pause_scan")
        store.queue_instruction(commands.ALLOWED_PEER, "p2", "resume_scan")
        store.close()
        result = runtime.consume_instructions()
        self.assertFalse(result["paused"])
        store = commands.CommandStore(str(self.config.audit))
        self.assertFalse(store.scans_paused())
        self.assertEqual([r["status"] for r in store.db.execute("SELECT status FROM pending_instructions ORDER BY id")],
                         ["completed", "completed"])
        store.close()

    def test_bundled_groups_default_points_inside_package(self):
        expected = self.root / "gotd-cli" / "groups.json"
        self.assertEqual(wr.default_groups_file(self.root), expected.resolve())

    def test_offline_gate_failure_disables_operator_poll_and_flush(self):
        runtime = wr.WebRuntime(self.config, poll=lambda *a: self.fail("poll bypassed gate"),
                                flush=lambda *a, **k: self.fail("flush bypassed gate"))
        with patch.object(commands, "entry_enabled", return_value=False), \
             patch.object(commands, "enable_entry", return_value={"enabled": False}):
            runtime.prepare()
        self.assertFalse(runtime.operator_enabled)
        self.assertFalse(runtime.poll_operator()["identity_ok"])
        self.assertFalse(wr.status(self.config)["operator_enabled"])

    def test_windows_wrapper_start_checks_status_before_launch(self):
        wrapper = Path(wr.__file__).with_name("web-runtime.ps1").read_text(encoding="utf-8")
        self.assertIn("if ($current.running)", wrapper)
        self.assertIn("Start-Process", wrapper)
        self.assertIn("-WindowStyle Hidden", wrapper)

    def test_poll_does_not_run_jev_or_review(self):
        runtime = self.runtime(poll=lambda *args: {"identity_ok": False}, flush=lambda *args, **kwargs: None)
        runtime.poll_operator()
        runtime.poll_operator()
        self.assertEqual(self.adapter.calls, [])
        self.assertEqual(wr.SCAN_SECONDS, 1020)
        self.assertGreaterEqual(wr.POLL_SECONDS, 15)
        self.assertLessEqual(wr.POLL_SECONDS, 20)

    def test_loop_scans_every_17_minutes_not_every_poll(self):
        current = [0.0]
        scans, polls = [], []
        config = self.config
        class FakeRuntime:
            def __init__(self, cfg, adapter=None, session=None): pass
            def prepare(self): return 0
            def scan(self):
                scans.append(current[0])
                return {}
            def poll_operator(self):
                polls.append(current[0])
                return {"identity_ok": True}
            def consume_instructions(self): return {"scanned": False, "paused": False}
            def flush(self, *args, **kwargs): pass
        def sleep(seconds):
            current[0] += seconds
            if current[0] >= 2050:
                config.stop.touch()
        with patch.object(wr, "WebRuntime", FakeRuntime), \
             patch.object(wr.time, "monotonic", side_effect=lambda: current[0]), \
             patch.object(wr.time, "sleep", side_effect=sleep):
            wr.run(config)
        self.assertEqual(scans, [0, 1020, 2040])
        self.assertGreater(len(polls), 100)
        self.assertTrue(all(b - a >= 17 for a, b in zip(polls, polls[1:])))

    def test_whitelisted_instruction_queue_consumed_once(self):
        runtime = self.runtime()
        scans, reviews = [], []
        def scan():
            scans.append(1)
            return {"stored": 0, "queue": {"pending": 0}, "collector_error": None}
        def review():
            reviews.append(1)
            return {"reviewed": 0, "queue": {"pending": 0}, "dsh": "unavailable_unverified"}
        store = commands.CommandStore(str(self.config.audit))
        self.assertTrue(store.queue_instruction(commands.ALLOWED_PEER, "m1", "scan"))
        self.assertFalse(store.queue_instruction(commands.ALLOWED_PEER, "m1", "scan"))
        store.queue_instruction(commands.ALLOWED_PEER, "m2", "review")
        store.queue_instruction(commands.ALLOWED_PEER, "m3", "report")
        store.queue_instruction("untrusted", "m4", "scan")
        store.close()
        with patch.object(runtime, "scan", side_effect=scan), patch.object(runtime, "review_pending", side_effect=review):
            self.assertTrue(runtime.consume_instructions()["scanned"])
            self.assertFalse(runtime.consume_instructions()["scanned"])
        self.assertEqual(scans, [1])
        self.assertEqual(reviews, [1])
        db = sqlite3.connect(self.config.audit)
        self.assertEqual([r[0] for r in db.execute("SELECT status FROM pending_instructions ORDER BY id")],
                         ["completed", "completed", "completed", "failed"])
        db.close()
        box = NotificationOutbox(self.config.outbox)
        try:
            rows = list(box.db.execute("SELECT destination,payload FROM private_notification_outbox"))
            self.assertEqual(len(rows), 3)
            self.assertTrue(all(row[0] == commands.DESTINATION for row in rows))
            self.assertTrue(any("没有新目标" in row[1] for row in rows))
        finally: box.close()

if __name__ == "__main__": unittest.main()
