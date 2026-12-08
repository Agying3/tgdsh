"""Offline runtime tests with fake collector, JEV, DSH and operator transport."""
import json
import os
import sqlite3
import subprocess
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
    return [{"item": i, "answers": {"purchase_intent_score": {"noul": 0.5 if i["message_id"] == "1" else 0.7},
            "lead_type": {"choice": "seller" if i["message_id"] == "4" else "buyer"},
            "buyer_signal": {"choice": "explicit"}, "fit": {"choice": "compatible"}},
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

    def test_strict_threshold_and_on_demand_confirmed_buyers(self):
        runtime = self.runtime([item(1), item(2), item(3, "-456"), item(4, sender="66")])
        result = runtime.scan()
        self.assertEqual(result["enqueued"], 3)
        self.assertCountEqual([c["message_id"] for c in self.adapter.calls], ["2", "3", "4"])
        report = runtime.report()
        self.assertIn("目标 1 条", report)
        self.assertNotIn("消息号 4", report)
        db = sqlite3.connect(self.config.outbox)
        try:
            self.assertEqual(db.execute("SELECT destination,group_peer FROM private_notification_outbox").fetchall(),
                             [])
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
        self.assertEqual(runtime.scan()["reviewed"], 0)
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

    def test_confirmed_rule_rescreens_pending_but_keeps_completed_history(self):
        runtime = self.runtime([item(2), item(3, sender="66")])
        runtime.scan(review_limit=1)
        store = commands.CommandStore(str(self.config.audit))
        try:
            commands.handle("以后只看采购图像 API 的人", commands.ALLOWED_PEER, "21",
                            str(self.config.database), store=store)
            runtime.consume_instructions()
            self.assertEqual(runtime.active_rule(), (0, ""))
            commands.handle("确认规则 1", commands.ALLOWED_PEER, "22",
                            str(self.config.database), store=store)
            runtime.consume_instructions()
            self.assertEqual(runtime.active_rule(), (1, "采购图像 API 的人"))
        finally:
            store.close()
        runtime.scan(collect_history=False)
        self.assertEqual(len(self.adapter.calls), 2)
        self.assertIn("采购图像 API", self.adapter.calls[-1]["operator_target_profile"])
        db = sqlite3.connect(self.config.database)
        try:
            revisions = db.execute("""SELECT json_extract(answers_json,'$._operator_rule_revision')
                FROM jev_results ORDER BY 1""").fetchall()
            self.assertEqual(revisions, [(0,), (1,)])
        finally:
            db.close()
        self.assertIn("目标 1 条", runtime.report())

    def test_new_target_is_marked_only_after_confirmed_reply_delivery(self):
        runtime = self.runtime([item(2)])
        runtime.scan()
        senders = []
        payload = runtime.report("new_targets", sent_senders=senders)
        self.assertEqual(senders, ["55"])
        runtime.enqueue_reply("cmd:synthetic:1", payload, senders)
        self.assertIn("没有尚未汇报", runtime.report("new_targets"))
        runtime.flush = None
        runtime.operator_verified = True
        with patch.object(runtime, "_send_operator_message", return_value="101"):
            self.assertEqual(len(runtime.flush_operator()), 1)
        self.assertIn("没有尚未汇报", runtime.report("new_targets"))
        self.assertIn("目标 1 条", runtime.report())

    def test_review_failure_after_a_success_starts_incident(self):
        from dsh_review import DSHUnavailable

        class InterruptedAdapter(FakeAdapter):
            def review(self, candidate):
                if self.calls:
                    raise DSHUnavailable("synthetic timeout")
                return super().review(candidate)

        runtime = self.runtime([item(2), item(3)], adapter=InterruptedAdapter())
        first = runtime.scan()
        self.assertEqual(first["reviewed"], 1)
        self.assertIn("review", runtime.faults.active())

    def test_folder_refresh_replaces_scope_and_failure_does_not_fall_back(self):
        from gotd_collector import GroupSpec, TgCliProtocolError
        self.config.groups.write_text(json.dumps([{"peer": "@legacy"}]), encoding="utf-8")
        self.config.folder_id = 8
        runtime = self.runtime()
        with patch("tg_folder_sync.read_shared_groups", side_effect=[
            {("channel", "1"): GroupSpec("@first")}, {("channel", "2"): GroupSpec("@second")}, {},
            TgCliProtocolError("unavailable")
        ]) as reader:
            for expected in (["@first"], ["@second"], []):
                runtime.refresh_folder()
                self.assertEqual([g.peer for g in runtime.monitor_groups()], expected)
            self.assertEqual([g.peer for g in reader.call_args_list[1].args[2]], ["@first"])
            with self.assertRaises(TgCliProtocolError):
                runtime.refresh_folder()
            self.assertEqual(runtime.monitor_groups(), [])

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
        self.config.target_profile = "CCmax API 下游采购者"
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
        self.assertEqual(payload["target_profile"], self.config.target_profile)
        second = self.runtime()
        second.scan()
        self.assertEqual(self.adapter.calls[0]["context_before"], payload["context_before"])
        self.assertEqual(self.adapter.calls[0]["context_after"], payload["context_after"])
        self.assertEqual(self.adapter.calls[0]["target_profile"], self.config.target_profile)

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

    def test_gotd_operator_commands_are_identity_gated_deduplicated_and_replied(self):
        class FakeProcess:
            def __init__(self):
                self.history = []
                self.calls = []
            def read(self, operation, **kwargs):
                self.calls.append((operation, kwargs))
                if operation == "chats":
                    return [{"peer": {"type": "user", "id": int(commands.ALLOWED_PEER), "username": commands.ALLOWED_USERNAME}}]
                return list(self.history)
            def runner(self, argv, **kwargs):
                self.calls.append(("send", argv))
                return type("Result", (), {"stdout": '{"id":99}\n'})()
        fake = FakeProcess()
        runtime = self.runtime(poll=None)
        runtime.gotd.process = fake
        runtime.flush = None
        runtime.config.tg_executable = Path("tg.exe")
        runtime.operator_enabled = True
        first = runtime.poll_operator()
        self.assertTrue(first["identity_ok"])
        self.assertEqual(first["results"], [])
        box = NotificationOutbox(self.config.outbox)
        try:
            box.enqueue(commands.DESTINATION, commands.LEAD_SCOPE, "old-lead", "旧线索")
            box.enqueue(commands.DESTINATION, commands.ACK_SCOPE, "old-ack", "1")
        finally:
            box.close()
        fake.history.extend([
            {"id": 10, "out": False, "from": {"id": "111"}, "text": "有什么目标"},
            {"id": 11, "out": False, "text": "有什么目标"},
            {"id": 12, "out": True, "text": "有什么目标"},
        ])
        second = runtime.poll_operator()
        third = runtime.poll_operator()
        self.assertEqual(len(second["results"]), 1)
        self.assertEqual(third["results"], [])
        flushed = runtime.flush_operator()
        self.assertEqual(len(flushed), 1)
        send_calls = [argv for operation, argv in fake.calls if operation == "send"]
        self.assertEqual(len(send_calls), 1)
        self.assertTrue(all(argv[argv.index("--peer") + 1] == f"id:{commands.ALLOWED_PEER}" for argv in send_calls))

        fake.history.append({"id": 13, "out": False, "text": "你要筛选复查呀…"})
        self.assertEqual(runtime.poll_operator()["results"][0]["intent"], "filter_review")
        self.assertEqual(runtime.flush_operator(), [])
        self.assertTrue(runtime.consume_instructions()["scanned"])
        self.assertEqual(len(runtime.flush_operator()), 1)
        sends = [argv for operation, argv in fake.calls if operation == "send"]
        self.assertIn("本轮初筛", sends[-1][-1])
        self.assertEqual(len(sends), 2)

    def test_gotd_operator_requires_matching_cached_identity(self):
        class FakeProcess:
            def read(self, operation, **kwargs):
                if operation == "chats":
                    return [{"peer": {"type": "user", "id": int(commands.ALLOWED_PEER), "username": "someone-else"}}]
                raise AssertionError("history read must be blocked")
        runtime = self.runtime(poll=None)
        runtime.gotd.process = FakeProcess()
        runtime.operator_enabled = True
        result = runtime.poll_operator()
        self.assertFalse(result["identity_ok"])
        self.assertFalse(runtime.operator_verified)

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

    def test_product_data_home_override_supports_packaged_localappdata(self):
        with patch.dict(os.environ, {"DSHTARGETBOT_HOME": str(self.root)}, clear=False):
            self.assertEqual(wr.product_data_dir(), self.root.resolve())
            self.assertEqual(wr.default_groups_file(), (self.root / "gotd-cli" / "groups.json").resolve())
            self.assertEqual(wr.default_tg_executable(), (self.root / "gotd-cli" / "tg.exe").resolve())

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
        self.assertIn("DSHTARGETBOT_HOME", wrapper)
        self.assertIn("GetEnvironmentVariable($name, 'User')", wrapper)

    def test_poll_does_not_run_jev_or_review(self):
        runtime = self.runtime(poll=lambda *args: {"identity_ok": False}, flush=lambda *args, **kwargs: None)
        runtime.poll_operator()
        runtime.poll_operator()
        self.assertEqual(self.adapter.calls, [])
        self.assertEqual(wr.SCAN_SECONDS, 1020)
        self.assertGreaterEqual(wr.POLL_SECONDS, 15)
        self.assertLessEqual(wr.POLL_SECONDS, 20)

    def test_loop_triggers_batches_by_event_timer_and_polls_operator_separately(self):
        current = [0.0]
        scans, polls = [], []
        config = self.config
        due_at = [120.0]
        class Activity:
            def clear(self): pass
            def wait(self, seconds):
                current[0] += seconds
                if current[0] >= 123:
                    config.stop.touch()
        class FakeRuntime:
            def __init__(self, cfg, adapter=None, session=None):
                self.activity = Activity()
                self.watch_status = {}
                self.operator_enabled = False
                self.stopped = False
            def prepare(self): return 0
            def start_watch(self): pass
            def stop_watch(self): self.stopped = True
            def batch_delay(self):
                return max(0.0, due_at[0] - current[0]) if due_at else None
            def scan(self, **kwargs):
                scans.append(current[0])
                due_at.clear()
                return {"review_adapter": "fake"}
            def poll_operator(self):
                polls.append(current[0])
                return {"identity_ok": True}
            def consume_instructions(self): return {"scanned": False, "paused": False}
            def flush(self, *args, **kwargs): pass
        with patch.object(wr, "WebRuntime", FakeRuntime), \
             patch.object(wr.time, "monotonic", side_effect=lambda: current[0]):
            wr.run(config)
        self.assertEqual(scans, [120.0])
        self.assertGreater(len(polls), 5)
        self.assertTrue(all(b - a >= 17 for a, b in zip(polls, polls[1:])))

    def test_loop_drains_review_queue_without_new_group_messages(self):
        current = [0.0]
        attempts = []
        config = self.config

        class Runtime:
            def __init__(self, cfg, adapter=None):
                self.activity = self
                self.watch_status = {}
                self.operator_enabled = False
            def prepare(self): return 0
            def stop_watch(self): pass
            def batch_delay(self): return None
            def poll_operator(self): return {"identity_ok": False}
            def clear(self): pass
            def wait(self, seconds):
                current[0] += seconds
                if current[0] >= wr.REVIEW_RETRY_SECONDS + 2:
                    config.stop.touch()
            def review_pending(self, *, enqueue_candidates, limit):
                attempts.append((current[0], enqueue_candidates))
                return {"review_adapter": "fake"}

        with patch.object(wr, "WebRuntime", Runtime), \
             patch.object(wr.time, "monotonic", side_effect=lambda: current[0]):
            wr.run(config)
        self.assertEqual(attempts, [(0.0, True), (float(wr.REVIEW_RETRY_SECONDS), True)])

    def test_watch_start_retries_without_waiting_for_next_history_recovery(self):
        current = [0.0]
        starts, recoveries = [], []
        config = self.config

        class Runtime:
            def __init__(self, cfg, adapter=None):
                self.activity = self
                self.watch_status = {}
                self.watcher = None
                self.operator_enabled = False
            def prepare(self): return 0
            def stop_watch(self): pass
            def batch_delay(self): return None
            def poll_operator(self): return {"identity_ok": False}
            def telegram_access(self): raise AssertionError("test performs no Telegram calls")
            def scan(self, *, process):
                recoveries.append(current[0])
                return {}
            def start_watch(self):
                starts.append(current[0])
                if len(starts) == 1:
                    raise subprocess.TimeoutExpired("tg", 30)
                self.watcher = object()
            def clear(self): pass
            def wait(self, seconds):
                current[0] += seconds
                if current[0] >= wr.WATCH_RETRY_SECONDS + 2:
                    config.stop.touch()

        with patch.object(wr, "WebRuntime", Runtime), \
             patch.object(wr.time, "monotonic", side_effect=lambda: current[0]):
            wr.run(config)
        self.assertEqual(recoveries, [0.0])
        self.assertEqual(starts, [0.0, float(wr.WATCH_RETRY_SECONDS)])

    def test_event_batch_waits_for_quiet_or_max_age_and_never_exceeds_50(self):
        runtime = self.runtime([item(i) for i in range(60)])
        result = runtime.scan(process=False)
        self.assertEqual(result["stored"], 60)
        self.assertGreater(runtime.batch_delay(), 100)
        db = sqlite3.connect(self.config.database)
        db.execute("UPDATE messages SET collected_at=datetime('now','-3 minutes')")
        db.commit()
        db.close()
        self.assertLessEqual(runtime.batch_delay(), 0)
        processed = runtime.scan(collect_history=False)
        self.assertEqual(processed["batch_size"], 50)
        db = sqlite3.connect(self.config.database)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM messages WHERE processed=1").fetchone()[0], 50)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM messages WHERE processed=0").fetchone()[0], 10)
        db.close()
        self.assertLessEqual(runtime.batch_delay(), 0)

    def test_runtime_settings_load_gotd_paths_and_proxy(self):
        settings_dir = self.root / "gotd-cli"
        settings_dir.mkdir()
        runtime_file = settings_dir / "runtime.json"
        runtime_file.write_text(json.dumps({
            "tg_config": "C:/private/gotd.yaml",
            "tg_proxy": "socks5://127.0.0.1:10808",
            "tg_executable": "C:/private/tg.exe",
        }), encoding="utf-8")
        settings = wr.load_runtime_settings(self.root, self.root / "groups.json")
        self.assertEqual(settings["tg_proxy"], "socks5://127.0.0.1:10808")
        self.assertEqual(settings["tg_config"], "C:/private/gotd.yaml")

    def test_whitelisted_instruction_queue_consumed_once(self):
        runtime = self.runtime()
        scans, reviews = [], []
        def scan():
            scans.append(1)
            return {"stored": 0, "queue": {"pending": 0}, "collector_error": None}
        def review():
            reviews.append(1)
            return {"reviewed": 0, "queue": {"pending": 0}, "review_adapter": "unavailable_unverified"}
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
            self.assertTrue(any("没有确认符合条件" in row[1] for row in rows))
        finally: box.close()

if __name__ == "__main__": unittest.main()
