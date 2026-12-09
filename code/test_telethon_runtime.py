import asyncio
import json
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path
from types import SimpleNamespace

from review_notify import NotificationOutbox
from telethon_runtime import (
    ALLOWED_COMMANDS,
    ALLOWED_PEER,
    DESTINATION,
    SCAN_INTERVAL_SECONDS,
    AlreadyRunning,
    RuntimeConfig,
    SingleInstance,
    TelethonRuntime,
)


class FakeMessage:
    def __init__(self, mid, text, peer=ALLOWED_PEER, out=False):
        self.id, self.raw_text, self.sender_id, self.out = mid, text, peer, out
        self.message = text
        self.date = None

    async def get_sender(self):
        return SimpleNamespace(id=self.sender_id, first_name=f"sender-{self.sender_id}", last_name="", username=None)


class FakeClient:
    def __init__(self, messages=None, group_messages=None):
        self.messages = messages or []
        self.group_messages = group_messages or []
        self.sent = []
        self.iter_calls = []
        test_group = SimpleNamespace(id=100100, title="测试群")
        self.entities = {ALLOWED_PEER: SimpleNamespace(id=int(ALLOWED_PEER), title="operator"),
                         "test": test_group, "@test": test_group}

    async def get_entity(self, value):
        return self.entities.get(str(value), SimpleNamespace(id=-1, title="group"))

    def iter_messages(self, entity, **kwargs):
        self.iter_calls.append(kwargs)
        async def rows():
            source = self.group_messages if getattr(entity, "title", "") == "测试群" else self.messages
            for message in source:
                yield message
        return rows()

    async def send_message(self, peer, payload, **kwargs):
        self.sent.append((str(peer), payload, kwargs))
        return SimpleNamespace(id=len(self.sent))


class FakeDSH:
    available = True
    name = "fake-dsh"

    def review(self, candidate):
        return {"decision": "lead", "ccmax_fit": "yes", "reason": "明确采购需求",
                "evidence": "长期采购 CCMax API 额度"}


class FailingDSH(FakeDSH):
    def review(self, candidate):
        raise RuntimeError("temporary DSH failure")


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.config = RuntimeConfig(self.tmp, groups_file=self.tmp / "groups.json")
        self.config.groups_file.write_text(json.dumps({"groups": []}), encoding="utf-8")
        self.config.database.parent.mkdir(parents=True, exist_ok=True)
        schema = Path(__file__).with_name("schema.sql").read_text(encoding="utf-8")
        import sqlite3
        conn = sqlite3.connect(self.config.database)
        conn.executescript(schema)
        conn.commit()
        conn.close()

    def tearDown(self):
        if hasattr(self, "runtime"):
            self.runtime.close()

    def test_single_instance_rejects_live_owner_and_recovers_stale_owner(self):
        first = SingleInstance(self.tmp / "runtime.lock", self.tmp / "runtime.pid")
        first.acquire()
        second = SingleInstance(self.tmp / "runtime.lock", self.tmp / "runtime.pid")
        with self.assertRaises(AlreadyRunning):
            second.acquire()
        first.release()
        self.config.pid_file.write_text("99999999\n", encoding="ascii")
        stale = SingleInstance(self.tmp / "runtime.lock", self.tmp / "runtime.pid")
        stale.acquire()
        stale.release()

    def test_operator_whitelist_ack_reply_and_dedup(self):
        self.runtime = TelethonRuntime(self.config, FakeClient())
        message = FakeMessage(11, "目标")
        first = asyncio.run(self.runtime.process_operator_message(message))
        second = asyncio.run(self.runtime.process_operator_message(message))
        self.assertTrue(first["accepted"])
        self.assertFalse(second["first_time"])
        self.assertIn(first["intent"], ALLOWED_COMMANDS)
        box = NotificationOutbox(str(self.config.outbox))
        rows = box.db.execute("SELECT destination,group_peer,message_id FROM private_notification_outbox").fetchall()
        box.close()
        self.assertEqual(len(rows), 2)
        self.assertEqual({row[0] for row in rows}, {DESTINATION})
        self.assertEqual({row[1] for row in rows}, {"__ack__", "__cmd__"})

    def test_non_operator_and_unlisted_text_never_queue_reply(self):
        self.runtime = TelethonRuntime(self.config, FakeClient())
        ignored = asyncio.run(self.runtime._on_event(SimpleNamespace(message=FakeMessage(1, "目标", peer="42"), sender_id="42", is_private=True)))
        self.assertIsNone(ignored)
        result = asyncio.run(self.runtime.process_operator_message(FakeMessage(2, "你好")))
        self.assertFalse(result["accepted"])
        box = NotificationOutbox(str(self.config.outbox))
        self.assertEqual(box.db.execute("SELECT COUNT(*) FROM private_notification_outbox").fetchone()[0], 0)
        box.close()

    def test_catch_up_uses_cursor_and_skips_outgoing(self):
        client = FakeClient([FakeMessage(8, "目标"), FakeMessage(9, "状态", out=True), FakeMessage(10, "检查状态")])
        self.runtime = TelethonRuntime(self.config, client)
        self.runtime.state.set_int("operator_last_message_id", 7)
        count = asyncio.run(self.runtime.catch_up_operator())
        self.assertEqual(count, 2)
        self.assertEqual(client.iter_calls, [{"limit": 200, "min_id": 7, "reverse": True}])
        self.assertEqual(self.runtime.state.get_int("operator_last_message_id"), 10)

    def test_delivery_is_fixed_peer_and_unknown_is_not_retried(self):
        client = FakeClient()
        self.runtime = TelethonRuntime(self.config, client)
        box = NotificationOutbox(str(self.config.outbox))
        box.enqueue(DESTINATION, "__cmd__", "cmd:1", "回复")
        box.enqueue("@attacker", "__cmd__", "cmd:2", "不应发送")
        box.close()
        self.assertEqual(asyncio.run(self.runtime.deliver_pending()), 1)
        self.assertEqual(client.sent, [(ALLOWED_PEER, "回复", {"parse_mode": "html"})])
        self.assertEqual(asyncio.run(self.runtime.deliver_pending()), 0)

    def test_scan_interval_is_seventeen_minutes(self):
        self.assertEqual(SCAN_INTERVAL_SECONDS, 1020)

    def test_pipeline_runs_jev_dsh_and_queues_verified_lead_once(self):
        self.config.groups_file.write_text(json.dumps({"groups": [{"peer": "-100", "name": "测试群", "username": "test"}]}), encoding="utf-8")
        low_text = "长期采购 CCMax API 额度，先问价格"
        high_text = "长期采购 CCMax API 额度"
        client = FakeClient(group_messages=[FakeMessage(21, high_text, peer="500"),
                                            FakeMessage(20, low_text, peer="499")])
        self.runtime = TelethonRuntime(self.config, client, dsh_adapter=FakeDSH())
        item = {"group_peer": "-100", "message_id": "21", "sender_peer": "500",
                "sender": "sender-500", "time": "", "message_time": "",
                "text": high_text, "mentions": [], "context": [],
                "source_file": "test"}
        low_item = {**item, "message_id": "20", "sender_peer": "499", "sender": "sender-499", "text": low_text}
        scan = asyncio.run(self.runtime.scan_once())
        self.assertEqual((scan["groups"], scan["fresh"], scan["failed"]), (1, 2, 0))
        answers = {"lead_type": {"choice": "buyer"}, "fit": {"choice": "compatible"},
                   "product_need": {"choice": "claude_api"}, "relevance": {"noul": 0.8},
                   "purchase_intent_score": {"noul": 0.8}}
        fake_result = {"item": item, "answers": answers, "usage": {}, "model": "jev-test",
                       "cached": False, "error": None, "cache_key": "test-cache", "usage_owner": True}
        low_answers = {**answers, "purchase_intent_score": {"noul": 0.5}}
        low_result = {"item": low_item, "answers": low_answers, "usage": {}, "model": "jev-test",
                      "cached": False, "error": None, "cache_key": "low-cache", "usage_owner": True}
        with patch("observer.run_jev", return_value=[fake_result, low_result]):
            first = self.runtime.process_pending_pipeline()
            second = self.runtime.process_pending_pipeline()
        self.assertEqual(first["status"], "idle")
        self.assertEqual(first["dsh_enqueued"], 1)
        self.assertEqual(first["dsh_queue"]["completed"], 1)
        self.assertEqual(first["leads_queued"], 1)
        self.assertEqual(second["leads_queued"], 0)
        box = NotificationOutbox(str(self.config.outbox))
        rows = box.db.execute("SELECT destination,group_peer,message_id,status FROM private_notification_outbox").fetchall()
        box.close()
        self.assertEqual([tuple(row) for row in rows], [(DESTINATION, "__lead__", "lead:-100:21", "pending")])

    def test_pipeline_keeps_dsh_unavailable_and_jev_failure_pending(self):
        self.config.groups_file.write_text(json.dumps({"groups": [{"peer": "-100", "name": "测试群", "username": "test"}]}), encoding="utf-8")
        self.runtime = TelethonRuntime(self.config, FakeClient())
        item = {"group_peer": "-100", "message_id": "22", "sender_peer": "501", "sender": "buyer",
                "message_time": "", "text": "长期采购 CCMax API 额度", "mentions": [], "context": [], "source_file": "test"}
        item2 = {**item, "message_id": "23", "sender_peer": "502"}
        self.runtime.store.insert_messages([item, item2])
        failed = {"item": item, "answers": {}, "usage": {}, "model": None, "cached": False,
                  "error": "temporary", "cache_key": "failed", "usage_owner": True}
        answers = {"lead_type": {"choice": "buyer"}, "fit": {"choice": "compatible"},
                   "product_need": {"choice": "claude_api"}, "relevance": {"noul": 0.8},
                   "purchase_intent_score": {"noul": 0.8}}
        good = {"item": item2, "answers": answers, "usage": {}, "model": "jev-test",
                "cached": False, "error": None, "cache_key": "good", "usage_owner": True}
        with patch("observer.run_jev", return_value=[failed, good]):
            result = self.runtime.process_pending_pipeline()
        self.assertEqual(result["jev_failed"], 1)
        self.assertEqual(result["dsh_status"], "unavailable")
        retry_row = self.runtime.store.conn.execute(
            "SELECT processed,retry_count,dead_letter FROM messages WHERE group_peer='-100' AND message_id='22'"
        ).fetchone()
        self.assertEqual(tuple(retry_row), (0, 1, 0))
        self.assertEqual(result["dsh_queue"]["pending"], 1)
        dsh_error = self.runtime.store.conn.execute(
            "SELECT last_error FROM review_queue WHERE message_id='23'"
        ).fetchone()[0]
        self.assertIn("dsh_unverified", dsh_error)

    def test_dsh_failure_stays_pending_without_lead_outbox(self):
        self.config.groups_file.write_text(json.dumps({"groups": [{"peer": "-100", "name": "测试群", "username": "test"}]}), encoding="utf-8")
        self.runtime = TelethonRuntime(self.config, FakeClient(), dsh_adapter=FailingDSH())
        item = {"group_peer": "-100", "message_id": "24", "sender_peer": "504", "sender": "buyer",
                "message_time": "", "text": "长期采购 CCMax API 额度", "mentions": [], "context": [], "source_file": "test"}
        self.runtime.store.insert_messages([item])
        answers = {"lead_type": {"choice": "buyer"}, "fit": {"choice": "compatible"},
                   "product_need": {"choice": "claude_api"}, "relevance": {"noul": 0.8},
                   "purchase_intent_score": {"noul": 0.8}}
        fake_result = {"item": item, "answers": answers, "usage": {}, "model": "jev-test",
                       "cached": False, "error": None, "cache_key": "failed-dsh", "usage_owner": True}
        with patch("observer.run_jev", return_value=[fake_result]):
            result = self.runtime.process_pending_pipeline()
        self.assertEqual(result["dsh_status"], "deferred")
        self.assertEqual(result["dsh_queue"]["pending"], 1)
        box = NotificationOutbox(str(self.config.outbox))
        self.assertEqual(box.db.execute("SELECT COUNT(*) FROM private_notification_outbox").fetchone()[0], 0)
        box.close()

    def test_runtime_recovers_interrupted_review_rows(self):
        self.runtime = TelethonRuntime(self.config, FakeClient())
        from dsh_review import ReviewQueue
        queue = ReviewQueue(str(self.config.database))
        queue.enqueue({"group_peer": "-100", "message_id": "25", "sender_peer": "505",
                       "sender": "buyer", "text": "采购 CCMax", "context": [],
                       "purchase_intent_score": 0.75})
        queue.db.execute("UPDATE review_queue SET status='running'")
        queue.close()
        self.assertEqual(self.runtime.recover_review_queue(), 1)
        queue = ReviewQueue(str(self.config.database))
        self.assertEqual(queue.status()["pending"], 1)
        self.assertEqual(queue.status()["running"], 0)
        queue.close()


if __name__ == "__main__":
    unittest.main()
