"""Read-only seam tests for review, notification and sender-key joins."""
from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

import auto_notify
import command_entry
import notify_round
import review_round


SCHEMA = """
CREATE TABLE messages (
    group_peer TEXT, message_id TEXT, sender_peer TEXT, sender TEXT,
    message_time TEXT, text TEXT, mentions_json TEXT, context_json TEXT, source_file TEXT);
CREATE TABLE groups (group_peer TEXT PRIMARY KEY, group_name TEXT, handle TEXT);
CREATE TABLE jev_results (
    group_peer TEXT, message_id TEXT, sender_peer TEXT, model TEXT, answers_json TEXT,
    input_tokens INTEGER, output_tokens INTEGER, estimated_usd REAL, classified_at TEXT);
CREATE TABLE llm_reviews (
    group_peer TEXT, message_id TEXT, sender_peer TEXT, purchase_intent_score REAL,
    decision TEXT, reason TEXT, evidence TEXT, reviewer TEXT, reviewed_at TEXT, ccmax_fit TEXT);
CREATE TABLE review_queue (
    group_peer TEXT, message_id TEXT, sender_peer TEXT, purchase_intent_score REAL,
    payload_json TEXT, status TEXT, attempts INTEGER, last_error TEXT,
    created_at TEXT, updated_at TEXT,
    PRIMARY KEY(group_peer, message_id, sender_peer));
"""


class ReviewIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name) / "observation.sqlite3")
        conn = sqlite3.connect(self.db)
        conn.executescript(SCHEMA)
        conn.execute("INSERT INTO groups VALUES('-100','群A','group-a')")
        # Same group/message id with two sender rows exposes incomplete joins.
        conn.executemany("INSERT INTO messages VALUES(?,?,?,?,?,?,?, ?,?)", [
            ("-100", "7", "buyer", "Buyer", "2026-12-07T10:00:00+00:00", "买方原文", "[]", "[]", "test"),
            ("-100", "7", "seller", "Seller", "2026-12-07T10:01:00+00:00", "卖方原文", "[]", "[]", "test"),
        ])
        answers = json.dumps({"purchase_intent_score": {"noul": 0.75}, "product_need": {"choice": "claude_api"}})
        conn.execute("INSERT INTO jev_results VALUES('-100','7','buyer','jev',?,1,1,0,'now')", (answers,))
        conn.execute("INSERT INTO messages VALUES('-100','9','buyer','Buyer','now','候选买方原文','[]','[]','test')")
        conn.execute("INSERT INTO messages VALUES('-100','9','seller','Seller','now','候选卖方原文','[]','[]','test')")
        conn.execute("INSERT INTO jev_results VALUES('-100','9','buyer','jev',?,1,1,0,'now')", (answers,))
        conn.execute("INSERT INTO llm_reviews VALUES('-100','7','buyer',0.75,'lead','买方','买方原文','dsh','now','yes')")
        conn.execute("INSERT INTO llm_reviews VALUES('-100','8','buyer',0.80,'lead','缺适配','另一条','dsh','now',NULL)")
        conn.executemany("INSERT INTO review_queue VALUES(?,?,?,0.75,'{}','completed',0,'','','')", [
            ("-100", "7", "buyer"), ("-100", "8", "buyer"),
        ])
        conn.execute("INSERT INTO messages VALUES('-100','8','buyer','Buyer','now','另一条','[]','[]','test')")
        conn.commit(); conn.close()

    def tearDown(self):
        self.tmp.cleanup()

    def test_review_candidates_use_sender_composite_key(self):
        conn = review_round.connect(self.db)
        try:
            rows = review_round.candidates(conn)
        finally:
            conn.close()
        self.assertEqual([(row["message_id"], row["text"]) for row in rows], [("9", "候选买方原文")])

    def test_notification_payload_requires_fit_and_uses_sender_join(self):
        payload = notify_round.build_payload(self.db, "r1", decisions=("lead",))
        self.assertIn("买方原文", payload)
        self.assertNotIn("卖方原文", payload)
        self.assertNotIn("另一条", payload)

    def test_command_rows_downgrade_missing_fit_to_uncertain(self):
        rows = command_entry.candidate_rows(self.db)
        statuses = {row["message_id"]: row["decision"] for row in rows}
        self.assertEqual(statuses["7"], "lead")
        self.assertEqual(statuses["8"], "uncertain")

    def test_auto_notify_only_queues_verified_fit(self):
        outbox = str(Path(self.tmp.name) / "outbox.sqlite3")
        conn = sqlite3.connect(self.db)
        for mid, fit in (("10", "unclear"), ("11", "no")):
            conn.execute("INSERT INTO messages VALUES('-100',?,'buyer','Buyer','now','不可确认','[]','[]','test')", (mid,))
            conn.execute("INSERT INTO llm_reviews VALUES('-100',?,'buyer',0.7,'lead','fit 无效','不可确认','dsh','now',?)", (mid, fit))
        conn.commit(); conn.close()
        result = auto_notify.enqueue(self.db, outbox)
        self.assertEqual([row["key"] for row in result["queued"]], ["lead:-100:7"])

    def test_legacy_schema_without_fit_column_is_not_notified(self):
        legacy_db = str(Path(self.tmp.name) / "legacy.sqlite3")
        conn = sqlite3.connect(legacy_db)
        conn.executescript("""
            CREATE TABLE messages(group_peer TEXT,message_id TEXT,sender_peer TEXT,sender TEXT,
                message_time TEXT,text TEXT,mentions_json TEXT,context_json TEXT);
            CREATE TABLE groups(group_peer TEXT,group_name TEXT,handle TEXT);
            CREATE TABLE jev_results(group_peer TEXT,message_id TEXT,sender_peer TEXT,answers_json TEXT);
            CREATE TABLE llm_reviews(group_peer TEXT,message_id TEXT,sender_peer TEXT,purchase_intent_score REAL,
                decision TEXT,reason TEXT,evidence TEXT,reviewer TEXT,reviewed_at TEXT);
            INSERT INTO messages VALUES('-100','legacy','buyer','Buyer','now','legacy text','[]','[]');
            INSERT INTO llm_reviews VALUES('-100','legacy','buyer',0.8,'lead','legacy','legacy text','old','now');
        """)
        conn.commit(); conn.close()
        self.assertEqual(auto_notify.enqueue(legacy_db, str(Path(self.tmp.name) / "legacy-out.sqlite3"))["queued"], [])


if __name__ == "__main__":
    unittest.main()
