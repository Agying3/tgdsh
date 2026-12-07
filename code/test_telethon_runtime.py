import asyncio
import json
import tempfile
import unittest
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


class FakeClient:
    def __init__(self, messages=None):
        self.messages = messages or []
        self.sent = []
        self.iter_calls = []
        self.entities = {ALLOWED_PEER: SimpleNamespace(id=int(ALLOWED_PEER), title="operator")}

    async def get_entity(self, value):
        return self.entities.get(str(value), SimpleNamespace(id=-1, title="group"))

    def iter_messages(self, entity, **kwargs):
        self.iter_calls.append(kwargs)
        async def rows():
            for message in self.messages:
                yield message
        return rows()

    async def send_message(self, peer, payload):
        self.sent.append((str(peer), payload))
        return SimpleNamespace(id=len(self.sent))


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
        self.assertEqual(client.sent, [(ALLOWED_PEER, "回复")])
        self.assertEqual(asyncio.run(self.runtime.deliver_pending()), 0)

    def test_scan_interval_is_seventeen_minutes(self):
        self.assertEqual(SCAN_INTERVAL_SECONDS, 1020)


if __name__ == "__main__":
    unittest.main()
