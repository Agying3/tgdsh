"""Offline checks for the durable DSH review queue; no network or Telegram."""
from __future__ import annotations

import json
import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path

import dsh_review as dr
import review_round


def candidate(mid: str, score: float = 0.75) -> dict:
    return {
        "group_peer": "-100", "message_id": mid, "sender_peer": "500",
        "sender": "buyer", "time": "2026-12-07T10:00:00+08:00",
        "text": "长期采购 CCMax API 额度，想先测试稳定性",
        "context": ["公开讨论 API 用量"], "purchase_intent_score": score,
        "jev": {"product_need": "claude_api"},
    }


class FakeAdapter:
    available = True
    name = "verified-test-dsh"

    def __init__(self, delay: float = 0):
        self.delay = delay
        self.active = 0
        self.max_active = 0
        self.calls = 0
        self.lock = threading.Lock()

    def review(self, item):
        with self.lock:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            self.calls += 1
        time.sleep(self.delay)
        with self.lock:
            self.active -= 1
        return {"decision": "lead", "ccmax_fit": "yes", "reason": "明确需要 API 额度",
                "evidence": "长期采购 CCMax API 额度"}


class DSHReviewQueueTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name) / "review.sqlite3")
        self.queue = dr.ReviewQueue(self.db)

    def tearDown(self):
        self.queue.close()
        self.tmp.cleanup()

    def test_strict_threshold_and_idempotent_enqueue(self):
        with self.assertRaises(ValueError):
            self.queue.enqueue(candidate("equal", 0.5))
        self.assertTrue(self.queue.enqueue(candidate("above", 0.50001)))
        self.assertFalse(self.queue.enqueue(candidate("above", 0.8)))
        self.assertEqual(self.queue.status()["pending"], 1)

    def test_unverified_dsh_keeps_item_pending_and_says_unavailable(self):
        self.queue.enqueue(candidate("1"))
        result = self.queue.run_once(dr.default_adapter())
        self.assertEqual(result["status"], "unavailable")
        self.assertTrue(result["pending"])
        self.assertEqual(self.queue.status()["pending"], 1)
        self.assertEqual(self.queue.db.execute("SELECT last_error FROM review_queue").fetchone()[0],
                         "dsh_unverified: DSH 接口未验证")
        self.assertEqual(self.queue.db.execute("SELECT COUNT(*) FROM llm_reviews").fetchone()[0], 0)

    def test_restart_recovers_running_row_to_pending(self):
        self.queue.enqueue(candidate("1"))
        self.queue.db.execute("UPDATE review_queue SET status='running'")
        self.queue.close()
        self.queue = dr.ReviewQueue(self.db)
        self.assertEqual(self.queue.status()["running"], 1)
        self.assertEqual(self.queue.recover_running(), 1)
        self.assertEqual(self.queue.status()["pending"], 1)
        self.assertEqual(self.queue.pending()[0]["last_error"], "recovered_after_restart")

    def test_target_report_separates_lead_and_uncertain(self):
        self.queue.enqueue(candidate("yes"))
        self.queue.enqueue(candidate("unclear"))
        good = FakeAdapter()
        self.queue.run_once(good)
        self.queue.db.execute("""INSERT INTO llm_reviews
            (group_peer,message_id,sender_peer,purchase_intent_score,decision,reason,evidence,reviewer,ccmax_fit)
            VALUES('-100','unclear','500',0.7,'lead','适配未确认','需求片段','fake','unclear')""")
        self.queue.db.execute("UPDATE review_queue SET status='completed' WHERE group_peer='-100' AND message_id='unclear' AND sender_peer='500'")
        self.queue.db.execute("CREATE TABLE messages(group_peer TEXT,message_id TEXT,sender_peer TEXT,sender TEXT,text TEXT)")
        self.queue.db.executemany("INSERT INTO messages VALUES(?,?,?,?,?)", [
            ("-100", "yes", "500", "buyer", candidate("yes")["text"]),
            ("-100", "unclear", "500", "buyer", candidate("unclear")["text"]),
        ])
        report = self.queue.target_report()
        self.assertEqual(len(report["lead"]), 1)
        self.assertEqual(len(report["uncertain"]), 1)
        self.assertEqual(report["uncertain"][0]["report_rule"], "仅列待核实，不进入 lead 推送")

    def test_verified_adapter_completes_and_persists_target(self):
        self.queue.enqueue(candidate("1"))
        result = self.queue.run_once(FakeAdapter())
        self.assertEqual(result["status"], "completed")
        row = self.queue.db.execute("SELECT decision,ccmax_fit,evidence,reviewer FROM llm_reviews").fetchone()
        self.assertEqual(tuple(row), ("lead", "yes", "长期采购 CCMax API 额度", "verified-test-dsh"))
        self.assertEqual(self.queue.status()["completed"], 1)

    def test_invalid_verdict_cools_down_without_blocking_other_candidates(self):
        self.queue.enqueue(candidate("invalid", 0.9))
        self.queue.enqueue(candidate("valid", 0.8))
        good = FakeAdapter()

        class InvalidFirst:
            available = True

            def review(self, item):
                if item["message_id"] == "invalid":
                    raise dr.ReviewValidationError("evidence omitted")
                return good.review(item)

        results = self.queue.run(InvalidFirst())
        self.assertEqual([result["status"] for result in results], ["invalid_verdict", "completed"])
        self.assertEqual(self.queue.run(good), [])
        self.queue.db.execute("UPDATE review_queue SET updated_at=datetime('now','-2 minutes') WHERE status='pending'")
        self.assertEqual(self.queue.run(good)[0]["status"], "completed")

    def test_missing_fit_cannot_become_lead(self):
        verdict = dr.validate_verdict(
            {"decision": "lead", "reason": "需求明确", "evidence": "长期采购 CCMax API 额度"},
            candidate("1")["text"], 0.75,
        )
        self.assertEqual((verdict["decision"], verdict["ccmax_fit"]), ("uncertain", "unclear"))

    def test_nonliteral_evidence_downgrades_to_uncertain(self):
        verdict = dr.validate_verdict(
            {"decision": "lead", "ccmax_fit": "yes", "reason": "采购明确", "evidence": "模型编造"},
            candidate("1")["text"], 0.75,
        )
        self.assertEqual(verdict["decision"], "uncertain")
        self.assertEqual(verdict["evidence"], "")

    def test_adapter_is_serial_across_queue_runs(self):
        self.queue.enqueue(candidate("1"))
        self.queue.enqueue(candidate("2"))
        adapter = FakeAdapter(delay=0.02)
        threads = [threading.Thread(target=self.queue.run, args=(adapter, 1)) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(adapter.max_active, 1)
        self.assertEqual(self.queue.status()["completed"], 2)

    def test_review_round_queue_command_uses_durable_strict_candidates(self):
        conn = sqlite3.connect(self.db)
        conn.executescript("""
            CREATE TABLE messages(group_peer TEXT,message_id TEXT,sender_peer TEXT,sender TEXT,text TEXT,
                message_time TEXT,context_json TEXT);
            CREATE TABLE jev_results(group_peer TEXT,message_id TEXT,sender_peer TEXT,answers_json TEXT);
            CREATE TABLE IF NOT EXISTS llm_reviews(group_peer TEXT,message_id TEXT,sender_peer TEXT,purchase_intent_score REAL,
                decision TEXT,reason TEXT,evidence TEXT,reviewer TEXT,reviewed_at TEXT);
        """)
        for mid, score in (("half", 0.5), ("above", 0.51)):
            conn.execute("INSERT INTO messages VALUES('-100',?,'500','buyer','原文证据','now','[]')", (mid,))
            conn.execute("INSERT INTO jev_results VALUES('-100',?,'500',?)",
                         (mid, json.dumps({"purchase_intent_score": {"noul": score}})))
        conn.commit()
        queued = review_round.queue_candidates(conn, self.queue)
        conn.close()
        self.assertEqual(queued, 1)
        self.assertEqual([json.loads(row["payload_json"])["message_id"] for row in self.queue.pending()], ["above"])


if __name__ == "__main__":
    unittest.main()
