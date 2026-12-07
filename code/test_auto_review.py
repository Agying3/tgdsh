"""Offline tests for the DSV4.1F reviewer: never a lead without a literal quote."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import auto_review as ar

TEXT = "收Claude awsb gemeni azuregpt or as vt grok 各种官key，有以上资源都可以来"


def fake(content):
    return lambda payload, key: {"choices": [{"message": {"content": content}}]}


class ReviewTests(unittest.TestCase):
    def test_lead_with_literal_evidence(self):
        res = ar.review(TEXT, key="k", transport=fake(
            '{"decision":"lead","ccmax_fit":"yes","reason":"要额度可测","evidence":"收Claude awsb gemeni azuregpt"}'))
        self.assertEqual(res["decision"], "lead")
        self.assertIn(res["evidence"], TEXT)

    def test_evidence_not_literal_downgrades_to_uncertain(self):
        res = ar.review(TEXT, key="k", transport=fake(
            '{"decision":"lead","reason":"看起来要买","evidence":"这条我改写过的证据"}'))
        self.assertEqual(res["decision"], "uncertain")
        self.assertEqual(res["error"], "evidence_not_literal")

    def test_unparsable_is_uncertain(self):
        res = ar.review(TEXT, key="k", transport=fake("我觉得是线索"))
        self.assertEqual(res["decision"], "uncertain")
        self.assertEqual(res["error"], "unparsable")

    def test_bad_decision_word_is_uncertain(self):
        res = ar.review(TEXT, key="k", transport=fake('{"decision":"yes","reason":"x","evidence":"收Claude"}'))
        self.assertEqual(res["decision"], "uncertain")

    def test_http_failure_is_uncertain(self):
        def boom(payload, key):
            raise TimeoutError("slow")
        res = ar.review(TEXT, key="k", transport=boom)
        self.assertEqual(res["decision"], "uncertain")
        self.assertEqual(res["error"], "http")

    def test_missing_key_is_uncertain(self):
        res = ar.review(TEXT, key="")
        self.assertEqual(res["decision"], "uncertain")
        self.assertEqual(res["error"], "no_key")

    def test_packet_writes_verdicts(self):
        tmp = Path(tempfile.mkdtemp())
        packet = tmp / "p.jsonl"
        packet.write_text(json.dumps({"group_peer": "-1", "message_id": "10", "sender_peer": "5",
                                      "text": TEXT}, ensure_ascii=False) + "\n", encoding="utf-8")
        out = tmp / "v.jsonl"
        summary = ar.review_packet(packet, out, log=lambda m: None, key="k",
                                   transport=fake('{"decision":"no","reason":"卖货","evidence":"收Claude"}'))
        self.assertEqual(summary["reviewed"], 1)
        row = json.loads(out.read_text(encoding="utf-8").strip())
        self.assertEqual(row["decision"], "no")
        self.assertEqual(row["reviewer"], ar.MODEL)


if __name__ == "__main__":
    unittest.main()
