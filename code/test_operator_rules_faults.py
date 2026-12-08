"""Offline operator rule and sustained fault acceptance checks."""
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import command_entry as commands
import jev_classify
from fault_alerts import FAULT_SCOPE, FaultAlerts
from operator_rules import RuleBook, model_profile
from review_notify import NotificationOutbox


class OperatorRulesTests(unittest.TestCase):
    def test_confirm_only_current_numbered_draft_and_replay_idempotently(self):
        with closing(sqlite3.connect(":memory:")) as db:
            book = RuleBook(db)
            intent = commands.parse("以后只看明确求购图像 API 的客户")
            self.assertEqual(intent.kind, "rule_propose")
            preview = book.apply(intent.kind, intent.arg, "chat:1")
            self.assertIn("命中示例", preview)
            self.assertIn("排除示例", preview)
            self.assertEqual(book.active(), (0, ""))
            self.assertEqual(book.apply(intent.kind, intent.arg, "chat:1"), preview)
            book.apply("rule_propose", "明确采购视频 API", "chat:2")
            book.apply("rule_confirm", "1", "chat:3")
            self.assertEqual(book.active(), (0, ""))
            decision = commands.parse("确认规则 2")
            response = book.apply(decision.kind, decision.arg, "chat:4")
            self.assertIn("已生效", response)
            self.assertEqual(book.active(), (2, "明确采购视频 API"))
            book.apply("rule_propose", "只看测试额度", "chat:5")
            book.apply("rule_cancel", "3", "chat:6")
            self.assertEqual(book.apply(decision.kind, decision.arg, "chat:4"), response)
            self.assertEqual(book.active(), (2, "明确采购视频 API"))

    def test_confirmed_criteria_reach_jev_as_screening_profile(self):
        profile = model_profile("CCmax", 2, "采购图像 API")
        with patch.dict("os.environ", {"TYPESAFE_API_KEY": "synthetic-key"}), \
                patch.object(jev_classify, "_request", return_value={}) as request:
            jev_classify.classify_public("测试买家", "采购图像 API", target_profile=profile)
        body = request.call_args.args[0]
        self.assertEqual(json.loads(body["state"]["target_profile"])["operator_confirmed_criteria"], "采购图像 API")
        self.assertIn("operator_confirmed_criteria", body["questions"]["purchase_intent_score"]["instructions"])


class SustainedFaultTests(unittest.TestCase):
    def test_one_alert_at_one_hour_and_reset_after_observed_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "outbox.sqlite3"
            now = [100]
            alerts = FaultAlerts(path, commands.DESTINATION, clock=lambda: now[0])

            def notices():
                box = NotificationOutbox(path)
                try:
                    return box.db.execute(
                        "SELECT destination,group_peer,status FROM private_notification_outbox ORDER BY rowid"
                    ).fetchall()
                finally:
                    box.close()

            alerts.record("jev", True)
            now[0] += 3599
            alerts.record("jev", True)
            self.assertEqual(notices(), [])
            now[0] += 1
            restarted = FaultAlerts(path, commands.DESTINATION, clock=lambda: now[0])
            restarted.record("jev", True)
            restarted.record("jev", True)
            self.assertEqual(len(notices()), 1)
            restarted.record("jev", False)
            self.assertEqual(restarted.active(), {})
            restarted.record("jev", True)
            now[0] += 3600
            restarted.record("jev", True)
            self.assertEqual([tuple(row) for row in notices()], [
                (commands.DESTINATION, FAULT_SCOPE, "failed"),
                (commands.DESTINATION, FAULT_SCOPE, "pending"),
            ])
