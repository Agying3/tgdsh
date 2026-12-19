import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import command_entry as commands
import web_runtime as runtime_module


class TelegramFolderTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.config = runtime_module.Config(self.root, self.root / "groups.json")
        self.runtime = runtime_module.WebRuntime(
            self.config, collector=lambda _: ([], []), jev=lambda *_a, **_k: [],
            adapter=type("Adapter", (), {"available": True, "review": lambda *_: None})())
        self.store = commands.CommandStore(str(self.config.audit))

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def test_list_folders_formats_numbered_choices_and_persists_snapshot(self):
        folders = [
            {"id": 3, "title": "gr oups", "members": [{"type": "channel", "id": "1", "name": "群一"}]},
            {"id": 5, "title": "🤢", "members": [{"type": "channel", "id": "2", "name": "群二"}]},
        ]
        with patch.object(runtime_module, "read_telegram_folders", return_value=folders):
            reply = self.runtime._folder_command("#群", "10", self.store)
        self.assertIn("1. gr oups", reply)
        self.assertIn("2. 🤢", reply)
        saved = json.loads(self.store.db.execute(
            "SELECT value FROM runtime_control WHERE key='folder_choices'").fetchone()[0])
        self.assertEqual([item["title"] for item in saved], ["gr oups", "🤢"])

    def test_number_selects_folder_and_preserves_strict_without_restarting_watch(self):
        choices = [{"id": 5, "title": "🤢", "members": [
            {"id": "123", "username": "publicgroup", "name": "目标群", "type": "channel"},
            {"id": "456", "username": "", "name": "受限群", "type": "channelForbidden"},
        ]}]
        self.store.db.execute("INSERT INTO runtime_control(key,value,updated_at) VALUES('folder_choices',?,CURRENT_TIMESTAMP)",
                              (json.dumps(choices, ensure_ascii=False),))
        self.config.groups.write_text(json.dumps([dict(peer='id:123',strict_prefilter=True)]))
        chats=[{'peer':dict(id=123,type='channel',username='publicgroup')}]
        with (patch.object(self.runtime.gotd.process,'read',return_value=chats),
              patch.object(self.runtime, "stop_watch") as stop,
              patch.object(self.runtime, "scan", return_value={"stored": 7, "queue": {"pending": 2}})):
            reply = self.runtime._folder_command("1", "11", self.store)
        stop.assert_not_called()
        self.assertEqual(self.runtime._selection()[2],{'id:123'})
        self.assertEqual(self.runtime.enabled_group_peers,{'id:123'})
        self.assertIn("监听 1 个群", reply)
        self.assertIn("1 个受限/不可读取群已跳过", reply)
        self.assertIn("补读 7 条", reply)

    def test_readable_group_selection_is_written_without_touching_restricted_members(self):
        folder = {"id": 5, "title": "🤢", "members": [
            {"id": "123", "username": "publicgroup", "name": "目标群", "type": "channel"},
            {"id": "456", "username": "", "name": "受限群", "type": "channelForbidden"},
        ]}
        selected = runtime_module.select_folder_groups(self.config, folder)
        self.assertEqual(selected, [dict(peer='publicgroup',name='目标群',enabled=True,id='123',
                                         type='channel',strict_prefilter=False)])
        saved = json.loads(self.config.groups.read_text(encoding="utf-8"))
        self.assertEqual(saved["folder"], "🤢")
        self.assertEqual(len(saved["groups"]), 1)

    def test_numeric_reply_without_recent_folder_list_cannot_change_scope(self):
        self.assertIsNone(self.runtime._folder_command("2", "12", self.store))
        self.store.db.execute("INSERT INTO runtime_control(key,value,updated_at) VALUES('folder_choices','[]',datetime('now','-1 hour'))")
        self.assertIn("重新发 #群", self.runtime._folder_command("2", "13", self.store))

    def test_private_chat_fallback_repolls_within_30_seconds_even_if_watch_is_alive(self):
        self.runtime.operator_enabled = True
        self.runtime.watcher = object()
        self.runtime.next_operator_recovery = time.monotonic() + 30
        self.runtime.poll_operator = unittest.mock.Mock(return_value={"identity_ok": False})
        self.runtime.consume_instructions = unittest.mock.Mock(return_value={"paused": False})
        state = {"operator_identity_ok": False}
        self.runtime.service_operator(state)
        self.runtime.poll_operator.assert_not_called()
        self.runtime.next_operator_recovery = 0
        self.runtime.service_operator(state)
        self.runtime.poll_operator.assert_called_once()

    def test_watch_operator_event_is_processed_without_waiting_for_fallback_poll(self):
        self.runtime.operator_enabled = True
        self.runtime.operator_verified = True
        self.runtime.flush = lambda *args, **kwargs: []
        self.runtime.poll_operator = unittest.mock.Mock(side_effect=AssertionError("event path must not poll history"))
        self.runtime.consume_instructions = unittest.mock.Mock(return_value={"paused": False})
        self.runtime.persist_operator_event({"id": 22, "out": False, "text": "命令"})
        state = {"operator_identity_ok": True}
        self.runtime.service_operator(state)
        self.runtime.poll_operator.assert_not_called()
        self.assertTrue(state["operator_event_triggered"])
        box = runtime_module.NotificationOutbox(self.config.outbox)
        try:
            row = box.db.execute("SELECT status,payload FROM private_notification_outbox WHERE message_id=?",
                                 (f"cmd:{commands.ALLOWED_PEER}:22",)).fetchone()
            self.assertIsNotNone(row)
            self.assertEqual(row["status"], "pending")
            self.assertIn("可用指令", row["payload"])
        finally:
            box.close()


if __name__ == "__main__":
    unittest.main()
