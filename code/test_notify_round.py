from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

import notify_round


class NotifyRoundTests(unittest.TestCase):
    def test_payload_uses_completed_fit_and_sender_composite_key(self):
        path = Path(tempfile.mkdtemp()) / "obs.sqlite3"
        db = sqlite3.connect(path)
        db.executescript("""
        CREATE TABLE messages(group_peer TEXT,message_id TEXT,sender_peer TEXT,sender TEXT,message_time TEXT,text TEXT);
        CREATE TABLE groups(group_peer TEXT PRIMARY KEY,group_name TEXT);
        CREATE TABLE jev_results(group_peer TEXT,message_id TEXT,sender_peer TEXT,answers_json TEXT);
        CREATE TABLE llm_reviews(group_peer TEXT,message_id TEXT,sender_peer TEXT,purchase_intent_score REAL,decision TEXT,ccmax_fit TEXT,reason TEXT);
        CREATE TABLE review_queue(group_peer TEXT,message_id TEXT,sender_peer TEXT,status TEXT);
        INSERT INTO groups VALUES('-1','测试群');
        INSERT INTO messages VALUES('-1','10','sender-a','甲','2026-12-07T01:00:00+00:00','甲的原文');
        INSERT INTO messages VALUES('-1','10','sender-b','乙','2026-12-07T01:00:00+00:00','乙的错配原文');
        INSERT INTO jev_results VALUES('-1','10','sender-a','{"product_need":{"choice":"ccmax"}}');
        INSERT INTO llm_reviews VALUES('-1','10','sender-a',0.70,'lead','yes','明确');
        INSERT INTO llm_reviews VALUES('-1','10','sender-b',0.90,'lead','yes','错配');
        INSERT INTO review_queue VALUES('-1','10','sender-a','completed');
        INSERT INTO review_queue VALUES('-1','10','sender-b','pending');
        """)
        db.commit(); db.close()
        payload = notify_round.build_payload(str(path), "r1")
        self.assertIn("甲的原文", payload)
        self.assertNotIn("乙的错配原文", payload)

    def test_lead_without_fit_is_not_reported(self):
        path = Path(tempfile.mkdtemp()) / "obs.sqlite3"
        db = sqlite3.connect(path)
        db.executescript("""
        CREATE TABLE messages(group_peer TEXT,message_id TEXT,sender_peer TEXT,sender TEXT,message_time TEXT,text TEXT);
        CREATE TABLE groups(group_peer TEXT PRIMARY KEY,group_name TEXT);
        CREATE TABLE jev_results(group_peer TEXT,message_id TEXT,sender_peer TEXT,answers_json TEXT);
        CREATE TABLE llm_reviews(group_peer TEXT,message_id TEXT,sender_peer TEXT,purchase_intent_score REAL,decision TEXT,ccmax_fit TEXT,reason TEXT);
        CREATE TABLE review_queue(group_peer TEXT,message_id TEXT,sender_peer TEXT,status TEXT);
        INSERT INTO groups VALUES('-1','测试群');
        INSERT INTO messages VALUES('-1','11','sender-a','甲','2026-12-07T01:00:00+00:00','不应汇报');
        INSERT INTO llm_reviews VALUES('-1','11','sender-a',0.70,'lead','unclear','待确认');
        INSERT INTO review_queue VALUES('-1','11','sender-a','completed');
        """)
        db.commit(); db.close()
        payload = notify_round.build_payload(str(path), "r1")
        self.assertNotIn("不应汇报", payload)


if __name__ == "__main__":
    unittest.main()
