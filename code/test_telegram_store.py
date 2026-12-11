#!/usr/bin/env python3
"""Offline tests for SQLite dedupe and group health tracking."""
import json
import os
import tempfile
import unittest
from pathlib import Path

from telegram_store import TelegramStore


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "test.sqlite3"
        self.store = TelegramStore(self.db)

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def message(self, group="-1", mid="22", sender="33", text="need Claude API"):
        return {"group_peer": group, "message_id": mid, "sender_peer": sender, "sender": "Buyer", "time": "2026-11-27T10:00:00+08:00", "text": text}

    def test_deduplication_uses_group_message_sender(self):
        a = self.message()
        b = self.message(group="-2")
        self.assertEqual(self.store.insert_messages([a, a, b]), 2)
        self.assertEqual(len(self.store.unseen([a, b])), 0)
        self.assertEqual(len(self.store.unseen([self.message(sender="44")])), 1)

    def test_pending_batch_can_be_limited_by_case_insensitive_peer_alias(self):
        self.store.insert_messages([self.message(group="GroupA", mid="31"),
                                    self.message(group="groupb", mid="32")])
        rows = self.store.pending_batch(50, {"@groupa"})
        self.assertEqual([row["group_peer"] for row in rows], ["GroupA"])
        self.assertEqual(self.store.pending_batch(50, set()), [])

    def test_health_counts_consecutive_failures_and_recovers(self):
        self.store.upsert_group("-1", handle="@public", status="timeout", success=False)
        self.store.upsert_group("-1", handle="@public", status="peer_mismatch", success=False)
        self.assertEqual(self.store.health()[0]["consecutive_failures"], 2)
        self.store.upsert_group("-1", handle="@public", status="ok", message_count=4, last_message_id="22", success=True)
        row = self.store.health()[0]
        self.assertEqual(row["consecutive_failures"], 0)
        self.assertEqual(row["last_message_count"], 4)
        self.assertEqual(row["last_message_id"], "22")

    def test_legacy_contacts_schema_gets_identity_key_and_preserves_rows(self):
        legacy = Path(self.tmp.name) / "legacy-contacts.sqlite3"
        import sqlite3
        self.store.close()
        conn = sqlite3.connect(legacy)
        conn.execute("CREATE TABLE contacts(sender_peer TEXT, display_name TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'contacted', last_contacted_at TEXT, notes TEXT NOT NULL DEFAULT '')")
        conn.execute("INSERT INTO contacts(sender_peer,display_name) VALUES('12345','Buyer')")
        conn.commit()
        conn.close()
        migrated = TelegramStore(legacy)
        try:
            row = migrated.conn.execute("SELECT identity_key,sender_peer,display_name FROM contacts").fetchone()
            self.assertEqual(tuple(row), ("12345", "12345", "Buyer"))
            self.assertEqual(migrated.seed_contacts(["12345"]), 0)
            self.assertTrue(migrated.is_contacted("12345", "Buyer"))
        finally:
            migrated.close()

    def test_contact_import_and_lookup(self):
        self.assertEqual(self.store.seed_contacts(["12345", "Buyer", "Buyer"]), 2)
        self.assertTrue(self.store.is_contacted("12345", "New Name"))
        self.assertTrue(self.store.is_contacted("999", "Buyer"))
        self.assertFalse(self.store.is_contacted("999", "Other"))

    def test_existing_database_scrubs_legacy_credential_fields(self):
        legacy = Path(self.tmp.name) / "legacy-secrets.sqlite3"
        import sqlite3
        conn = sqlite3.connect(legacy)
        conn.execute("CREATE TABLE messages(group_peer TEXT NOT NULL, message_id TEXT NOT NULL, sender_peer TEXT, sender TEXT, message_time TEXT, text TEXT NOT NULL, mentions_json TEXT NOT NULL DEFAULT '[]', context_json TEXT NOT NULL DEFAULT '[]', source_file TEXT, collected_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(group_peer,message_id,sender_peer))")
        conn.execute("INSERT INTO messages(group_peer,message_id,sender_peer,sender,text,mentions_json,context_json) VALUES('-1','10','3','token=SECRETNAME123456','Claude API key=SECRETKEY123456','[\"token=SECRETMENTION123456\"]','[\"Bearer SECRETCONTEXT123456\"]')")
        conn.commit()
        conn.close()
        migrated = TelegramStore(legacy)
        try:
            row = migrated.conn.execute("SELECT sender,text,mentions_json,context_json FROM messages").fetchone()
            for value in row:
                self.assertNotRegex(value, r"SECRET(?:NAME|KEY|MENTION|CONTEXT)123456")
        finally:
            migrated.close()

    def test_existing_database_scrubs_scan_run_details(self):
        legacy = Path(self.tmp.name) / "legacy-runs.sqlite3"
        import sqlite3
        conn = sqlite3.connect(legacy)
        conn.execute("CREATE TABLE scan_runs(run_id INTEGER PRIMARY KEY, started_at TEXT NOT NULL, finished_at TEXT, collector TEXT NOT NULL, status TEXT NOT NULL, groups_seen INTEGER NOT NULL DEFAULT 0, messages_seen INTEGER NOT NULL DEFAULT 0, fresh_messages INTEGER NOT NULL DEFAULT 0, details_json TEXT NOT NULL DEFAULT '{}')")
        conn.execute("INSERT INTO scan_runs(run_id,started_at,collector,status,details_json) VALUES(1,'now','test','failed',?)", (json.dumps({"fatal": "Bearer LEGACYRUNSECRET123456789"}),))
        conn.commit()
        conn.close()
        migrated = TelegramStore(legacy)
        try:
            details = migrated.conn.execute("SELECT details_json FROM scan_runs WHERE run_id=1").fetchone()[0]
            self.assertNotIn("LEGACYRUNSECRET123456789", details)
            self.assertIn("[credential]", details)
        finally:
            migrated.close()

    def test_existing_database_normalizes_null_sender_keys(self):
        legacy = Path(self.tmp.name) / "legacy-null.sqlite3"
        import sqlite3
        conn = sqlite3.connect(legacy)
        conn.execute("CREATE TABLE messages(group_peer TEXT NOT NULL, message_id TEXT NOT NULL, sender_peer TEXT, sender TEXT, message_time TEXT, text TEXT NOT NULL, mentions_json TEXT NOT NULL DEFAULT '[]', context_json TEXT NOT NULL DEFAULT '[]', source_file TEXT, collected_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(group_peer,message_id,sender_peer))")
        conn.execute("INSERT INTO messages(group_peer,message_id,sender_peer,text) VALUES('-1','10',NULL,'need Claude API')")
        conn.execute("INSERT INTO messages(group_peer,message_id,sender_peer,text) VALUES('-1','10',NULL,'duplicate legacy row')")
        conn.commit()
        conn.close()
        migrated = TelegramStore(legacy)
        try:
            row = migrated.conn.execute("SELECT sender_peer FROM messages WHERE group_peer='-1' AND message_id='10'").fetchone()
            self.assertEqual(row["sender_peer"], "unknown:legacy:1")
            self.assertEqual(migrated.conn.execute("SELECT COUNT(*) FROM messages WHERE group_peer='-1' AND message_id='10'").fetchone()[0], 2)
            self.assertEqual(migrated.mark_processed([("-1", "10", "unknown:legacy:1")]), 1)
            pending = migrated.pending_messages("-1", 10)
            self.assertEqual(len(pending), 1)
            self.assertEqual(pending[0]["sender_peer"], "unknown:legacy:2")
            self.assertEqual(pending[0]["text"], "duplicate legacy row")
        finally:
            migrated.close()

    def test_existing_database_migrates_processed_column(self):
        legacy = Path(self.tmp.name) / "legacy.sqlite3"
        import sqlite3
        conn = sqlite3.connect(legacy)
        conn.execute("CREATE TABLE messages(group_peer TEXT NOT NULL, message_id TEXT NOT NULL, sender_peer TEXT, sender TEXT, message_time TEXT, text TEXT NOT NULL, mentions_json TEXT NOT NULL DEFAULT '[]', context_json TEXT NOT NULL DEFAULT '[]', source_file TEXT, collected_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(group_peer,message_id,sender_peer))")
        conn.execute("INSERT INTO messages(group_peer,message_id,sender_peer,text) VALUES('-1','9','3','need Claude API')")
        conn.commit()
        conn.close()
        migrated = TelegramStore(legacy)
        try:
            self.assertEqual(migrated.pending_messages("-1", 10)[0]["message_id"], "9")
            self.assertIn("processed", {row["name"] for row in migrated.conn.execute("PRAGMA table_info(messages)")})
        finally:
            migrated.close()

    def test_pending_message_retries_until_marked_processed(self):
        item = self.message()
        self.store.insert_messages([item])
        key = (item["group_peer"], item["message_id"], item["sender_peer"])
        self.assertEqual(len(self.store.pending_messages("-1", 10)), 1)
        # A classifier error makes no state transition; the next run sees it again.
        self.assertEqual(len(self.store.pending_messages("-1", 10)), 1)
        self.assertEqual(self.store.mark_processed([key]), 1)
        self.assertEqual(self.store.pending_messages("-1", 10), [])

    def test_insert_scrubs_credentials_and_identifiers(self):
        item = self.message(mid="50", text="Claude key=secretvalue12345 email me@example.com @short")
        item["mentions"] = ["token=SUP3RSECRET987654"]
        self.store.insert_messages([item])
        pending = self.store.pending_messages("-1", 10)[0]
        self.assertNotIn("secretvalue12345", pending["text"])
        self.assertNotIn("me@example.com", pending["text"])
        self.assertNotIn("@short", pending["text"])
        mentions = self.store.conn.execute("SELECT mentions_json FROM messages WHERE message_id='50'").fetchone()[0]
        self.assertNotIn("SUP3RSECRET987654", mentions)
        self.assertIn("[credential]", mentions)

    def test_nontext_message_is_not_left_pending(self):
        self.store.insert_messages([self.message(mid="23", text="")])
        self.assertEqual(self.store.pending_messages("-1", 10), [])

    def test_observer_outbox_export_is_idempotent(self):
        import json
        result = {"item": self.message(), "answers": {"role": "buyer"}, "review": {"recommended": True}}
        self.store.enqueue_observer_results([result])
        with tempfile.TemporaryDirectory() as td:
            results = Path(td) / "results.jsonl"
            recommended = Path(td) / "recommended.jsonl"
            self.store.export_observer_jsonl(results, recommended)
            self.store.export_observer_jsonl(results, recommended)
            self.assertEqual(len(results.read_text(encoding="utf-8").splitlines()), 1)
            if os.name != "nt":
                self.assertEqual(results.stat().st_mode & 0o777, 0o600)
            self.assertEqual(len(recommended.read_text(encoding="utf-8").splitlines()), 1)
            self.assertTrue(json.loads(recommended.read_text(encoding="utf-8"))["review"]["recommended"])
            results.write_text('{"item":{"group_peer":"-1","message_id":"24","sender_peer":"33"},"review":{"recommended":true}}\n', encoding="utf-8")
            recommended.write_text('{"item":{"group_peer":"-1","message_id":"24","sender_peer":"33"},"review":{"recommended":true}}\n', encoding="utf-8")
            self.store.export_observer_jsonl(results, recommended)
            self.assertEqual(len(results.read_text(encoding="utf-8").splitlines()), 2)
            self.assertEqual(len(recommended.read_text(encoding="utf-8").splitlines()), 2)
            key = ("-1", "24", "33")
            self.store.conn.execute("UPDATE observer_outbox SET result_json=?,recommended=0 WHERE group_peer=? AND message_id=? AND sender_peer=?", (json.dumps({"item": {"group_peer": "-1", "message_id": "24", "sender_peer": "33"}, "review": {"recommended": False}}), *key))
            self.store.conn.commit()
            recommended.write_text('{"item":{"group_peer":"-1","message_id":"24","sender_peer":"33"},"review":{"recommended":true}}\n', encoding="utf-8")
            self.store.export_observer_jsonl(results, recommended)
            exported_recommendations = [json.loads(line) for line in recommended.read_text(encoding="utf-8").splitlines()]
            self.assertEqual({row["item"]["message_id"] for row in exported_recommendations}, {"22", "24"})

    def test_legacy_recommended_only_records_are_imported(self):
        with tempfile.TemporaryDirectory() as td:
            results = Path(td) / "results.jsonl"
            recommended = Path(td) / "recommended.jsonl"
            row = {"item": {"group_peer": "-1", "message_id": "70", "sender_peer": "33", "text": "key=SECRETKEY123456"}, "review": {"recommended": True}}
            recommended.write_text(json.dumps(row) + "\n", encoding="utf-8")
            self.assertEqual(self.store.import_legacy_observer_jsonl(results, recommended), 1)
            stored = self.store.conn.execute("SELECT result_json,recommended FROM observer_outbox").fetchone()
            self.assertEqual(stored["recommended"], 1)
            self.assertNotIn("SECRETKEY123456", stored["result_json"])

    def test_legacy_recommended_row_supersedes_results_row(self):
        with tempfile.TemporaryDirectory() as td:
            results = Path(td) / "results.jsonl"
            recommended = Path(td) / "recommended.jsonl"
            old = {"item": {"group_peer": "-1", "message_id": "71", "sender_peer": "33", "text": "older"}, "review": {"recommended": False}}
            new = {"item": {"group_peer": "-1", "message_id": "71", "sender_peer": "33", "text": "current"}, "review": {"recommended": True}}
            results.write_text(json.dumps(old) + "\n", encoding="utf-8")
            recommended.write_text(json.dumps(new) + "\n", encoding="utf-8")
            self.assertEqual(self.store.import_legacy_observer_jsonl(results, recommended), 1)
            stored = self.store.conn.execute("SELECT result_json,recommended FROM observer_outbox").fetchone()
            self.assertEqual(stored["recommended"], 1)
            self.assertIn("current", stored["result_json"])

    def test_sender_post_history_aggregates_across_calls(self):
        first = {"item": self.message(mid="22"), "context_review": {"product_need": "claude_api", "relevance": .8}, "review": {"tier": "priority"}}
        second = {"item": self.message(mid="23", text="need more Claude API"), "context_review": {"product_need": "claude_api", "relevance": .6}, "review": {"tier": "verification"}}
        self.store.record_sender_posts([first])
        self.store.record_sender_posts([second])
        aggregate = self.store.sender_aggregates()[0]
        self.assertEqual(aggregate["sender_peer"], "33")
        self.assertEqual(aggregate["sender"], "Buyer")
        self.assertEqual(len(aggregate["posts"]), 2)
        self.assertEqual((aggregate["priority_posts"], aggregate["verification_posts"]), (1, 1))
        self.store.record_sender_aggregates([aggregate])
        self.store.record_sender_aggregates([aggregate])
        row = self.store.conn.execute("SELECT procurement_posts,priority_posts,verification_posts FROM sender_profiles WHERE sender_peer='33'").fetchone()
        excluded = {"item": self.message(mid="24"), "context_review": {"product_need": "claude_api", "relevance": .2}, "review": {"tier": "excluded"}}
        self.store.record_sender_posts([excluded])
        self.store.record_sender_aggregates([aggregate])
        row = self.store.conn.execute("SELECT procurement_posts,priority_posts,verification_posts FROM sender_profiles WHERE sender_peer='33'").fetchone()
        self.assertEqual(tuple(row), (2, 1, 1))

    def test_jev_cache_round_trip(self):
        self.store.put_jev_cache("abc", model="jev-1", answers={"role": "buyer"}, usage={"input_tokens": 10})
        self.assertEqual(self.store.get_jev_cache("abc"), {"model": "jev-1", "answers": {"role": "buyer"}, "usage": {"input_tokens": 10}})
        self.assertIsNone(self.store.get_jev_cache("missing"))

    def test_sender_aggregate_profile(self):
        aggregate = {"sender_peer": "77", "sender": "Buyer", "groups": ["-1"], "products": ["claude_api"], "posts": [{"time": "2026-11-27T11:00:00+08:00", "tier": "priority"}], "priority_posts": 1, "verification_posts": 0}
        self.store.record_sender_posts([{"item": {"sender_peer": "77", "group_peer": "-1", "message_id": "22", "sender": "Buyer", "time": "2026-11-27T11:00:00+08:00", "text": "need Claude API"}, "context_review": {"product_need": "claude_api", "relevance": .8}, "review": {"tier": "priority"}}])
        self.store.record_sender_aggregates([aggregate])
        self.store.record_sender_aggregates([aggregate])
        row = self.store.conn.execute("SELECT * FROM sender_profiles WHERE sender_peer='77'").fetchone()
        self.assertEqual(json.loads(row["groups_json"]), ["-1"])
        self.assertEqual(row["priority_posts"], 1)

    def test_jev_usage_request_is_idempotent_and_transactional(self):
        args = {"cache_key": "request-a", "usage_owner": True, "group_peer": "-1", "message_id": "44", "sender_peer": "33", "model": "jev", "answers": {"lead_type": {"choice": "buyer"}}, "input_tokens": 10, "output_tokens": 2, "estimated_usd": .001}
        self.store.record_jev_classification(**args)
        self.store.record_jev_classification(**args)
        self.assertEqual(self.store.conn.execute("SELECT COUNT(*) FROM jev_usage_requests").fetchone()[0], 1)
        self.assertEqual(self.store.conn.execute("SELECT COUNT(*) FROM jev_results WHERE message_id='44'").fetchone()[0], 1)
        with self.assertRaises(RuntimeError):
            with self.store.conn:
                self.store.record_jev_usage(cache_key="request-b", model="jev", input_tokens=1, output_tokens=1, estimated_usd=.001)
                raise RuntimeError("rollback")
        self.assertEqual(self.store.conn.execute("SELECT COUNT(*) FROM jev_usage_requests WHERE cache_key='request-b'").fetchone()[0], 0)

    def test_jev_result_upsert(self):
        kwargs = {"group_peer": "-1", "message_id": "22", "sender_peer": "33", "model": "jev-test", "answers": {"lead_type": {"choice": "buyer"}}, "input_tokens": 100, "output_tokens": 20, "estimated_usd": 0.0000042}
        self.store.record_jev(**kwargs)
        self.store.record_jev(**{**kwargs, "input_tokens": 120})
        row = self.store.conn.execute("SELECT * FROM jev_results").fetchone()
        self.assertEqual((row["model"], row["input_tokens"], row["output_tokens"]), ("jev-test", 120, 20))

    def test_failed_health_update_preserves_last_success_cursor(self):
        self.store.upsert_group("-1", status="ok", last_message_id="55", last_message_time="2026-11-27T10:00:00+08:00", success=True)
        self.store.upsert_group("-1", status="timeout", success=False)
        row = self.store.health()[0]
        self.assertEqual(row["last_message_id"], "55")
        self.assertEqual(row["consecutive_failures"], 1)

    def test_run_details_scrub_credentials_on_write(self):
        run_id = self.store.start_run("test", "2026-11-28T00:00:00+08:00")
        self.store.finish_run(run_id, status="failed", finished_at="2026-11-28T00:01:00+08:00", groups_seen=0, messages_seen=0, fresh_messages=0, details={"error": "proxy token=RUNSECRET123456"})
        details = self.store.conn.execute("SELECT details_json FROM scan_runs WHERE run_id=?", (run_id,)).fetchone()[0]
        self.assertNotIn("RUNSECRET123456", details)
        self.assertIn("[credential]", details)

    def test_run_tracking(self):
        run_id = self.store.start_run("test", "start")
        self.store.finish_run(run_id, status="ok", finished_at="end", groups_seen=2, messages_seen=8, fresh_messages=3)
        row = self.store.conn.execute("SELECT * FROM scan_runs WHERE run_id=?", (run_id,)).fetchone()
        self.assertEqual((row["status"], row["groups_seen"], row["fresh_messages"]), ("ok", 2, 3))


if __name__ == "__main__":
    unittest.main()
