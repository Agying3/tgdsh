#!/usr/bin/env python3
"""Offline tests for candidate tiers, sender aggregation, and JEV cache keys."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from observer import aggregate_by_sender, cache_key, redact_public_text, review, run_jev, validate_jev_answers
from telegram_store import TelegramStore
import jev_classify


def result(peer, relevance, role="buyer", fit="compatible", mid="1"):
    item = {"sender_peer": peer, "sender": "Buyer", "group_peer": "-1", "group_name": "Public group", "message_id": mid, "time": "2026-11-27T12:00:00+08:00", "text": "need Claude API", "context": []}
    answers = {"lead_type": {"choice": role}, "fit": {"choice": fit}, "product_need": {"choice": "claude_api"}, "relevance": {"noul": relevance}}
    return {"item": item, "answers": answers, "usage": {}, "model": "jev-test"}


class ObserverPipelineTests(unittest.TestCase):
    def test_cli_has_no_send_option(self):
        import subprocess
        import sys
        from pathlib import Path
        proc = subprocess.run([sys.executable, str(Path(__file__).with_name("observer.py")), "--help"], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0)
        self.assertNotIn("--send", proc.stdout)

    def test_failed_classification_remains_pending_for_next_run(self):
        import observer
        item = {**result("501", .8)["item"], "message_id": "10"}
        raw = {"expected_peer": "-1", "status": "ok", "data": {"peer": "-1", "head": "Public", "msgs": [{"mid": "10", "text": item["text"], "time": item["time"], "authors": [{"peer": item["sender_peer"], "text": item["sender"]}]}]}}
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            data_file = root / "capture.jsonl"
            data_file.write_text(json.dumps(raw) + "\n", encoding="utf-8")
            db_path = root / "queue.sqlite3"
            queue = TelegramStore(db_path)
            queue.insert_messages([item])
            queue.close()
            with patch.object(observer, "ROOT", root), patch.object(observer, "STATE", root / "state.json"), patch.object(observer, "JEV_RESULTS", root / "jev.jsonl"), patch.object(observer, "RECOMMENDED", root / "recommended.jsonl"), patch.object(observer, "CONTACT_LOG", root / "contacts.log"), patch.object(observer, "contacted_peers", return_value=set()):
                with patch.object(observer, "run_jev", return_value=[{"item": item, "answers": {}, "usage": {}, "model": None, "cached": False, "error": "temporary failure"}]):
                    with patch("sys.argv", ["observer.py", str(data_file), "--db", str(db_path)]):
                        observer.main()
                store = TelegramStore(db_path)
                retry_row = store.conn.execute("SELECT retry_count,next_attempt_at FROM messages WHERE group_peer='-1' AND message_id='10'").fetchone()
                self.assertEqual(retry_row[0], 1)
                self.assertNotEqual(retry_row[1], "1970-01-01 00:00:00")
                store.conn.execute("UPDATE messages SET next_attempt_at='2099-01-01 00:00:00'")
                store.conn.commit()
                self.assertEqual(store.pending_messages("-1", 10), [])
                store.conn.execute("UPDATE messages SET next_attempt_at='1970-01-01 00:00:00'")
                store.conn.commit()
                self.assertEqual(len(store.pending_messages("-1", 10)), 1)
                store.close()
                successful = {"item": item, "answers": {"lead_type": {"choice": "buyer"}, "fit": {"choice": "compatible"}, "product_need": {"choice": "claude_api"}, "relevance": {"noul": .8}}, "usage": {}, "model": "jev-test", "cached": False, "error": None}
                with patch.object(observer, "run_jev", return_value=[successful]):
                    with patch("sys.argv", ["observer.py", str(data_file), "--db", str(db_path)]):
                        observer.main()
                store = TelegramStore(db_path)
                self.assertEqual(store.pending_messages("-1", 10), [])
                attempts = store.conn.execute("SELECT retry_count,last_error FROM messages WHERE group_peer='-1' AND message_id='10'").fetchone()
                self.assertEqual(attempts[0], 0)
                self.assertEqual(attempts[1], "")
                store.close()

    def test_missing_relevance_is_verification_not_priority(self):
        answers = {"lead_type": {"choice": "buyer"}, "fit": {"choice": "compatible"}, "product_need": {"choice": "claude_api"}}
        row = review([{"item": result("1", .9)["item"], "answers": answers}], set())[0]
        self.assertEqual(row["review"]["tier"], "verification")
        self.assertIsNone(row["context_review"]["relevance"])
        validate_jev_answers(answers)
        with self.assertRaises(ValueError):
            validate_jev_answers({"lead_type": {"choice": "buyer"}})

    def test_type_safe_exceptions_do_not_expose_response_credentials(self):
        import observer
        item = result("98", .8)["item"]
        with patch.object(jev_classify, "classify_public", side_effect=RuntimeError("HTTP response token=SECRET123456789")):
            row = run_jev([item])[0]
        self.assertNotIn("SECRET123456789", row["error"])

    def test_prefilter_retains_ambiguous_relevant_messages(self):
        import observer
        rows = observer.local_candidates([{"text": "Claude API 对接"}, {"text": "Claude API 有人用吗"}, {"text": "闲聊天气"}])
        self.assertEqual([row["text"] for row in rows], ["Claude API 对接", "Claude API 有人用吗"])

    def test_public_text_redacts_direct_identifiers_and_credentials(self):
        import observer
        text = redact_public_text("联系 me@example.com 或 +86 13812345678 @private_user tg://user?id=123456 https://t.me/private_user")
        self.assertNotIn("me@example.com", text)
        self.assertNotIn("13812345678", text)
        self.assertNotIn("@private_user", text)
        self.assertNotIn("123456", text)
        self.assertNotIn("t.me/private_user", text)
        for secret in ("sk-ant-api03-SECRET123456", "Bearer abcdefghijklmnop", "https://user:secret@example.org/x", "https://api.example/x?token=SECRET123456"):
            self.assertTrue(observer.contains_credential(secret))
            self.assertNotIn(secret.split("=")[-1], redact_public_text(secret))

    def test_credentials_are_quarantined_before_type_safe_call(self):
        item = {**result("90", .8)["item"], "text": "Claude API key=secretvalue12345"}
        store = TelegramStore(":memory:")
        try:
            with patch.object(jev_classify, "classify_public", side_effect=AssertionError("must not send")) as mocked:
                rows = run_jev([item], store=store)
            mocked.assert_not_called()
            self.assertIn("quarantined", rows[0]["error"])
            self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM jev_cache").fetchone()[0], 0)
        finally:
            store.close()

    def test_two_tiers_and_threshold_boundaries(self):
        rows = review([result("1", .70, mid="a"), result("2", .35, mid="b"), result("3", .34, mid="c")], set())
        self.assertEqual([x["review"]["tier"] for x in rows], ["priority", "priority", "excluded"])

    def test_contacted_and_nonbuyer_are_excluded(self):
        rows = review([result("1", .95, mid="a"), result("2", .95, role="seller", mid="b")], {"1"})
        self.assertTrue(all(x["review"]["tier"] == "excluded" for x in rows))

    def test_sender_aggregation_keeps_post_locations(self):
        rows = review([result("77", .72, mid="a"), result("77", .61, mid="b")], set())
        aggregate = aggregate_by_sender(rows)
        self.assertEqual(len(aggregate), 1)
        self.assertEqual(aggregate[0]["priority_posts"], 2)
        self.assertEqual(aggregate[0]["verification_posts"], 0)
        self.assertEqual({x["message_id"] for x in aggregate[0]["posts"]}, {"a", "b"})

    def test_run_jev_deduplicates_and_reuses_sqlite_cache(self):
        item = result("88", .8)["item"]
        store = TelegramStore(":memory:")
        raw = {"model": "jev-test", "answers": result("88", .8)["answers"], "usage": {"input_tokens": 10, "output_tokens": 4}}
        try:
            with patch.object(jev_classify, "classify_public", return_value=raw) as mocked:
                rows = run_jev([item, dict(item)], store=store)
                self.assertEqual(mocked.call_count, 1)
                self.assertEqual([row["cached"] for row in rows], [False, False])
                self.assertEqual([row["usage_owner"] for row in rows], [True, False])
                for row in rows:
                    store.record_jev_classification(cache_key=cache_key(row["item"], "jev-test"), usage_owner=row["usage_owner"], group_peer="-1", message_id=row["item"]["message_id"], sender_peer=row["item"]["sender_peer"], model="jev-test", answers=row["answers"], input_tokens=10, output_tokens=4, estimated_usd=.001)
                self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM jev_usage_requests").fetchone()[0], 1)
            with patch.object(jev_classify, "classify_public", side_effect=AssertionError("cache miss")) as mocked:
                rows = run_jev([item], store=store)
                self.assertEqual(mocked.call_count, 0)
                self.assertTrue(rows[0]["cached"])
                self.assertEqual(rows[0]["usage"], {"input_tokens": 10, "output_tokens": 4})
        finally:
            store.close()

    def test_cache_key_includes_identity_to_prevent_redaction_collisions(self):
        a = {**result("1", .8)["item"], "text": "Need Claude API @alice"}
        b = {**a, "message_id": "2", "text": "Need Claude API @bobby"}
        self.assertNotEqual(cache_key(a, "jev-latest"), cache_key(b, "jev-latest"))

    def test_cache_key_changes_with_context_and_model(self):
        item = result("1", .8)["item"]
        base = cache_key(item, "jev-latest")
        self.assertEqual(base, cache_key(dict(item), "jev-latest"))
        self.assertNotEqual(base, cache_key({**item, "context": ["another public post"]}, "jev-latest"))
        self.assertNotEqual(base, cache_key(item, "jev-next"))

    def test_cache_key_changes_with_target_profile(self):
        item = result("1", .8)["item"]
        buyer_key = cache_key({**item, "target_profile": "buyers"}, "jev-latest")
        seller_key = cache_key({**item, "target_profile": "sellers"}, "jev-latest")
        self.assertNotEqual(buyer_key, seller_key)


if __name__ == "__main__":
    unittest.main()
