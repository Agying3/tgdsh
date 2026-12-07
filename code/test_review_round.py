import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

import review_round


def make_db(path: Path, rows):
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE messages(group_peer TEXT, message_id TEXT, sender_peer TEXT, sender TEXT,"
        " message_time TEXT, text TEXT, mentions_json TEXT, context_json TEXT, source_file TEXT,"
        " processed INTEGER, retry_count INTEGER, next_attempt_at TEXT, last_error TEXT, dead_letter INTEGER)"
    )
    conn.execute(
        "CREATE TABLE jev_results(group_peer TEXT, message_id TEXT, sender_peer TEXT, model TEXT,"
        " answers_json TEXT, input_tokens INTEGER, output_tokens INTEGER, estimated_usd REAL, classified_at TEXT)"
    )
    for mid, score, text in rows:
        conn.execute(
            "INSERT INTO messages VALUES(?,?,?,?,?,?,?,?,?,0,0,CURRENT_TIMESTAMP,'',0)",
            ("-100", mid, "555", "someone", "2026-12-04T09:00:00+00:00", text, "[]", "[]", "test"),
        )
        conn.execute(
            "INSERT INTO jev_results VALUES(?,?,?,?,?,10,5,0.0001,'2026-12-04T09:00:00+00:00')",
            ("-100", mid, "555", "jev", json.dumps({"purchase_intent_score": {"type": "noul", "noul": score}})),
        )
    conn.commit()
    conn.close()


class ReviewRoundTests(unittest.TestCase):
    def test_export_keeps_only_scores_strictly_above_half(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "t.sqlite3"
            make_db(db, [("1", 0.5, "正好半分"), ("2", 0.51, "略高"), ("3", 0.2, "低")])
            conn = review_round.connect(str(db))
            try:
                got = review_round.candidates(conn)
            finally:
                conn.close()
            self.assertEqual([c["message_id"] for c in got], ["2"])

    def test_apply_rejects_evidence_not_in_message(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "t.sqlite3"
            make_db(db, [("1", 0.9, "长期收 Claude 官key 有货来谈")])
            packet = Path(td) / "verdicts.jsonl"
            packet.write_text(
                json.dumps(
                    {
                        "group_peer": "-100",
                        "message_id": "1",
                        "sender_peer": "555",
                        "decision": "lead",
                        "reason": "clear",
                        "evidence": "这句话不在原文里",
                    },
                    ensure_ascii=False,
                )
                + "\n",
                encoding="utf-8",
            )
            import sys

            argv = sys.argv
            sys.argv = ["review_round.py", "apply", "--db", str(db), "--in", str(packet)]
            try:
                code = review_round.main()
            finally:
                sys.argv = argv
            self.assertEqual(code, 1)
            conn = sqlite3.connect(db)
            try:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM llm_reviews").fetchone()[0], 0)
            finally:
                conn.close()


if __name__ == "__main__":
    unittest.main()
