#!/usr/bin/env python3
"""Offline tests for automatic lead notification (no Telegram, no network)."""
from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

import auto_notify
import command_entry as ce


SCHEMA = """
CREATE TABLE messages (group_peer TEXT, message_id TEXT, sender_peer TEXT, sender TEXT,
    message_time TEXT, text TEXT, mentions_json TEXT, context_json TEXT, source_file TEXT,
    collected_at TEXT, processed INTEGER, retry_count INTEGER, next_attempt_at TEXT,
    last_error TEXT, dead_letter INTEGER);
CREATE TABLE groups (group_peer TEXT PRIMARY KEY, handle TEXT, group_name TEXT, enabled INTEGER,
    last_success_at TEXT, last_message_id TEXT, last_message_time TEXT, last_message_count INTEGER,
    consecutive_failures INTEGER, last_status TEXT, updated_at TEXT);
CREATE TABLE jev_results (group_peer TEXT, message_id TEXT, sender_peer TEXT, model TEXT,
    answers_json TEXT, input_tokens INTEGER, output_tokens INTEGER, estimated_usd REAL, classified_at TEXT);
CREATE TABLE llm_reviews (group_peer TEXT, message_id TEXT, sender_peer TEXT, purchase_intent_score REAL,
    decision TEXT, reason TEXT, evidence TEXT, reviewer TEXT, reviewed_at TEXT, ccmax_fit TEXT);
CREATE TABLE review_queue (group_peer TEXT,message_id TEXT,sender_peer TEXT,purchase_intent_score REAL,
    payload_json TEXT,status TEXT,attempts INTEGER DEFAULT 0,last_error TEXT DEFAULT '',
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY(group_peer,message_id,sender_peer));
"""


def make_db(leads: int = 2, uncertain: int = 1) -> str:
    path = Path(tempfile.mkdtemp()) / "obs.sqlite3"
    db = sqlite3.connect(path)
    db.executescript(SCHEMA)
    db.execute("INSERT INTO groups VALUES ('-3888422704','claudecode_cn','Claude Code中文社区',1,NULL,NULL,NULL,0,0,'ok',NULL)")
    for i in range(leads):
        mid = f"42950000{i:02d}"
        db.execute("""INSERT INTO messages VALUES ('-3888422704',?,'6813157586','阳光 季珩',
            '2026-12-04T08:57:04+00:00','采购 Claude 官Key 第'||?||'条','[]','[]','r.json',
            '2026-12-04T09:00:00+00:00',1,0,NULL,NULL,0)""", (mid, str(i)))
        db.execute("INSERT INTO jev_results VALUES ('-3888422704',?,'6813157586','jev-1.14.0',"
                   "'{\"product_need\":{\"choice\":\"official_key\"}}',100,20,0.0001,'2026-12-04T09:01:00+00:00')", (mid,))
        db.execute("INSERT INTO llm_reviews VALUES ('-3888422704',?,'6813157586',0.7,'lead','采购意图明确','采购 Claude 官Key','deepseek-v4.1-flash','2026-12-04T09:30:00+00:00','yes')", (mid,))
        db.execute("INSERT INTO review_queue VALUES ('-3888422704',?,'6813157586',0.7,'{}','completed',0,'','','')", (mid,))
    for i in range(uncertain):
        mid = f"42950009{i:02d}"
        db.execute("""INSERT INTO messages VALUES ('-3888422704',?,'9285623003','Dorothy Robinson',
            '2026-12-04T09:04:35+00:00','寻一手上游，拒二道贩子','[]','[]','r.json',
            '2026-12-04T09:05:00+00:00',1,0,NULL,NULL,0)""", (mid,))
        db.execute("INSERT INTO llm_reviews VALUES ('-3888422704',?,'9285623003',0.66,'uncertain','需人工判断','拒二道贩子','deepseek-v4.1-flash','2026-12-04T09:30:00+00:00','no')", (mid,))
        db.execute("INSERT INTO review_queue VALUES ('-3888422704',?,'9285623003',0.66,'{}','completed',0,'','','')", (mid,))
    db.commit()
    db.close()
    return str(path)


class PlanTests(unittest.TestCase):
    def test_plan_lists_leads_and_writes_nothing(self):
        db, outbox = make_db(), str(Path(tempfile.mkdtemp()) / "outbox.sqlite3")
        result = auto_notify.plan(db, outbox)
        self.assertTrue(result["dry_run"])
        self.assertEqual(result["leads_total"], 2)
        self.assertEqual(result["would_queue"], 2)
        self.assertEqual(result["skipped"], 0)
        self.assertEqual(auto_notify.queue_state(outbox)["count"], 0)

    def test_uncertain_is_not_queued(self):
        db, outbox = make_db(leads=0, uncertain=3), str(Path(tempfile.mkdtemp()) / "o.sqlite3")
        self.assertEqual(auto_notify.enqueue(db, outbox)["queued"], [])
        self.assertEqual(auto_notify.queue_state(outbox)["count"], 0)

    def test_missing_fit_is_not_queued(self):
        db, outbox = make_db(leads=0, uncertain=0), str(Path(tempfile.mkdtemp()) / "o.sqlite3")
        conn = sqlite3.connect(db)
        conn.execute("INSERT INTO messages VALUES ('-3888422704','missing-fit','6813157586','buyer',"
                     "'2026-12-04T09:00:00+00:00','想买 Claude API','[]','[]','r.json',"
                     "'2026-12-04T09:00:00+00:00',1,0,NULL,NULL,0)")
        conn.execute("INSERT INTO llm_reviews VALUES ('-3888422704','missing-fit','6813157586',0.7,"
                     "'lead','缺少适配度','想买 Claude API','test','2026-12-04T09:00:00+00:00',NULL)")
        conn.execute("INSERT INTO review_queue VALUES ('-3888422704','missing-fit','6813157586',0.7,'{}','completed',0,'','','')")
        conn.commit(); conn.close()
        self.assertEqual(auto_notify.enqueue(db, outbox)["queued"], [])

    def test_dry_run_flag_does_not_write(self):
        db, outbox = make_db(), str(Path(tempfile.mkdtemp()) / "o.sqlite3")
        auto_notify.plan(db, outbox)
        self.assertEqual(auto_notify.queue_state(outbox)["count"], 0)


class EnqueueTests(unittest.TestCase):
    def test_one_record_per_lead(self):
        db, outbox = make_db(), str(Path(tempfile.mkdtemp()) / "o.sqlite3")
        first = auto_notify.enqueue(db, outbox)
        self.assertEqual(len(first["queued"]), 2)
        self.assertEqual(first["sent"], 0)
        rows = auto_notify.queue_state(outbox)["rows"]
        self.assertEqual([r["status"] for r in rows], ["pending", "pending"])
        self.assertEqual({r["group_peer"] for r in rows}, {"__lead__"})
        self.assertTrue(all(r["message_id"].startswith("lead:-3888422704:") for r in rows))
        self.assertTrue(all(r["attempt"] == 0 and r["remote_id"] is None for r in rows))

    def test_repeat_scan_is_idempotent(self):
        db, outbox = make_db(), str(Path(tempfile.mkdtemp()) / "o.sqlite3")
        auto_notify.enqueue(db, outbox)
        second = auto_notify.enqueue(db, outbox)
        third = auto_notify.enqueue(db, outbox)
        self.assertEqual(second["queued"], [])
        self.assertEqual(third["queued"], [])
        self.assertEqual(len(second["skipped"]), 2)
        self.assertEqual(auto_notify.queue_state(outbox)["count"], 2)

    def test_new_lead_after_rescan_is_added_once(self):
        db, outbox = make_db(leads=1), str(Path(tempfile.mkdtemp()) / "o.sqlite3")
        auto_notify.enqueue(db, outbox)
        conn = sqlite3.connect(db)
        conn.execute("""INSERT INTO messages VALUES ('-3888422704','4295999999','7000001','新人',
            '2026-12-04T10:00:00+00:00','想买 Claude API','[]','[]','r2.json',
            '2026-12-04T10:00:00+00:00',1,0,NULL,NULL,0)""")
        conn.execute("INSERT INTO llm_reviews VALUES ('-3888422704','4295999999','7000001',0.75,'lead','明确采购','想买 Claude API','deepseek-v4.1-flash','2026-12-04T10:05:00+00:00','yes')")
        conn.execute("INSERT INTO review_queue VALUES ('-3888422704','4295999999','7000001',0.75,'{}','completed',0,'','','')")
        conn.commit()
        conn.close()
        added = auto_notify.enqueue(db, outbox)
        self.assertEqual(len(added["queued"]), 1)
        self.assertEqual(added["queued"][0]["key"], "lead:-3888422704:4295999999")
        self.assertEqual(auto_notify.enqueue(db, outbox)["queued"], [])
        self.assertEqual(auto_notify.queue_state(outbox)["count"], 2)

    def test_message_already_queued_in_another_scope_is_skipped(self):
        db, outbox = make_db(leads=1), str(Path(tempfile.mkdtemp()) / "o.sqlite3")
        box = ce.NotificationOutbox(outbox)
        box.enqueue("@Agying3", "__lead__", "lead:-3888422704:4295000000", "旧记录")
        box.close()
        result = auto_notify.enqueue(db, outbox)
        self.assertEqual(result["queued"], [])
        self.assertEqual(len(result["skipped"]), 1)

    def test_unknown_is_never_resent_or_reset(self):
        db, outbox = make_db(leads=1), str(Path(tempfile.mkdtemp()) / "o.sqlite3")
        auto_notify.enqueue(db, outbox)
        box = ce.NotificationOutbox(outbox)
        box.db.execute("UPDATE private_notification_outbox SET status='unknown', attempt=1, last_error='no bubble'")
        box.db.commit()
        box.close()
        again = auto_notify.enqueue(db, outbox)
        self.assertEqual(again["queued"], [])
        self.assertEqual(auto_notify.queue_state(outbox)["rows"][0]["status"], "unknown")

    def test_never_sends(self):
        db, outbox = make_db(), str(Path(tempfile.mkdtemp()) / "o.sqlite3")
        auto_notify.enqueue(db, outbox)
        self.assertFalse(hasattr(auto_notify, "send"))
        self.assertFalse(hasattr(auto_notify, "flush"))
        self.assertEqual({r["status"] for r in auto_notify.queue_state(outbox)["rows"]}, {"pending"})

    def test_no_group_scope_written(self):
        db, outbox = make_db(), str(Path(tempfile.mkdtemp()) / "o.sqlite3")
        auto_notify.enqueue(db, outbox)
        scopes = {r["group_peer"] for r in auto_notify.queue_state(outbox)["rows"]}
        self.assertEqual(scopes, {"__lead__"})
        with self.assertRaises(PermissionError):
            ce.send_group_message("-3888422704", "x")


class FlushScopeTests(unittest.TestCase):
    def test_old_round_pending_is_never_flushed(self):
        outbox = str(Path(tempfile.mkdtemp()) / "o.sqlite3")
        box = ce.NotificationOutbox(outbox)
        box.enqueue("@Agying3", "__round__", "r-old", "旧线索摘要")
        box.enqueue("@Agying3", "__lead__", "lead:-1:1", "新 lead")
        box.close()
        out = ce.flush_replies("http://127.0.0.1:1", outbox, send=False, dry_run=True)
        ids = [i["message_id"] for i in out]
        self.assertIn("lead:-1:1", ids)
        self.assertNotIn("r-old", ids)
        box = ce.NotificationOutbox(outbox)
        try:
            self.assertEqual(box.get("@Agying3", "__round__", "r-old")["status"], "pending")
        finally:
            box.close()

    def test_sendable_scopes_constant(self):
        self.assertEqual(ce.SENDABLE_SCOPES, ("__ack__", "__cmd__", "__lead__"))
        self.assertNotIn("__round__", ce.SENDABLE_SCOPES)
        self.assertNotIn("__probe__", ce.SENDABLE_SCOPES)


if __name__ == "__main__":
    unittest.main()
