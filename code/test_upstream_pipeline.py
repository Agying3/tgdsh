import datetime as dt
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import command_entry
from review_notify import NotificationOutbox
from telegram_store import TelegramStore
from upstream_pipeline import UpstreamPipeline, _format_card, _split_report, _validate


class UpstreamPipelineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.db_path = self.root / "messages.sqlite3"
        self.outbox_path = self.root / "outbox.sqlite3"
        store = TelegramStore(self.db_path)
        now = dt.datetime.now(dt.timezone.utc)
        store.upsert_group("g1", handle="@resgroup", group_name="资源群")
        store.insert_messages([
            {"group_peer": "g1", "group_name": "资源群", "message_id": str(mid),
             "sender_peer": "88", "sender": "@vendor", "time": (now - dt.timedelta(minutes=1)).isoformat(),
             "text": "CCmax 中转现签，不复用签名，单模型 2400 RPM", "source_file": "test"}
            for mid in range(1, 45)
        ])
        store.insert_messages([{"group_peer": "g1", "group_name": "资源群", "message_id": "45",
                                "sender_peer": "88", "sender": "@vendor",
                                "time": now.isoformat(), "text": "提供 CCmax 中转，单模型 2400 RPM",
                                "source_file": "test"}])
        store.close()

    def test_shared_messages_have_independent_durable_queue_and_group_context(self):
        pipeline = UpstreamPipeline(self.db_path, self.outbox_path)
        try:
            items = pipeline.pull_shared_messages(50)
            self.assertEqual(len(items), 45)
            result = pipeline.process_batch(items, classify=lambda _item: 0.8,
                review=lambda item: {"decision": "supplier", "relation": "direct",
                    "reason": "明确提供中转", "evidence": "2400 RPM",
                    "details": {"rpm": {"value": "2400 RPM", "evidence": "2400 RPM"},
                                "signature_reuse": {"value": "不复用签名", "evidence": "不复用签名"}}})
            self.assertEqual(result["reviewed"], 45)
            self.assertEqual(result["status"]["profiles"], 1)
            self.assertEqual(result["status"]["reviewed"], 45)
            report = pipeline.report()
            self.assertIn("无公开用户名", report)
            self.assertNotIn("ID 88", report)
            self.assertIn("资源群", report)
            self.assertIn("不复用签名", report)
            self.assertIn("群内自述", report)
        finally:
            pipeline.close()
        con = sqlite3.connect(self.db_path)
        try:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM messages WHERE processed=0").fetchone()[0], 45)
        finally:
            con.close()
        box = NotificationOutbox(self.outbox_path)
        try:
            rows = box.db.execute("SELECT destination,group_peer,message_id,payload FROM private_notification_outbox").fetchall()
            self.assertTrue(rows)
            self.assertTrue(all(row["destination"] == command_entry.DESTINATION for row in rows))
            self.assertTrue(all(row["group_peer"] == command_entry.UPSTREAM_SCOPE for row in rows))
            self.assertTrue(all("未验证" in row["payload"] for row in rows))
        finally:
            box.close()

    def test_low_score_and_invalid_evidence_never_create_profiles_or_notifications(self):
        pipeline = UpstreamPipeline(self.db_path, self.outbox_path)
        try:
            low = pipeline.process_batch(pipeline.pull_shared_messages(1), classify=lambda _item: 0.5,
                                         review=lambda _item: self.fail("threshold is strict"))
            self.assertEqual(low["reviewed"], 0)
            item = {"group_peer": "g2", "message_id": "999", "sender_peer": "99", "sender": "other",
                    "text": "another public message", "context_before": [], "context_after": []}
            bad = pipeline.process_batch([item], classify=lambda _item: 1.0,
                review=lambda _item: {"decision": "supplier", "relation": "direct",
                    "reason": "unverified", "evidence": "fabricated"})
            self.assertEqual(bad["failed"], 1)
            self.assertEqual(pipeline.status()["profiles"], 0)
        finally:
            pipeline.close()
        box = NotificationOutbox(self.outbox_path)
        try:
            self.assertEqual(box.db.execute("SELECT COUNT(*) FROM private_notification_outbox").fetchone()[0], 0)
        finally:
            box.close()

    def test_unrelated_literal_evidence_is_filtered_without_permanent_retries(self):
        pipeline = UpstreamPipeline(self.db_path, self.outbox_path)
        self.addCleanup(pipeline.close)
        item = dict(group_peer='other', message_id='10', sender_peer='42', text='提供 AWS 官 Key')
        result = pipeline.process_batch([item], classify=lambda _: .9, review=lambda m: {
            'decision':'supplier', 'relation':'direct', 'reason':'供货', 'evidence':m['text']})
        self.assertEqual(result['status']['screened'], 1)
        self.assertEqual(result['status']['pending'], 0)
        self.assertEqual(result['status']['profiles'], 0)
        self.assertEqual(result['queued'], 0)

    def test_independent_group_filter_and_unknown_sender_dedupe(self):
        pipeline = UpstreamPipeline(self.db_path, self.outbox_path, allowed_groups={"@RESGROUP"})
        try:
            self.assertEqual(len(pipeline.pull_shared_messages(50)), 45)
            base = {"group_peer": "g1", "message_id": "5", "sender": "same-name", "text": "x"}
            from upstream_pipeline import _key
            self.assertNotEqual(_key(base)[2], _key({**base, "message_id": "6"})[2])
        finally:
            pipeline.close()

    def test_uses_message_time_for_seven_day_window_and_group_handle_for_links(self):
        conn = sqlite3.connect(self.db_path)
        conn.execute("UPDATE messages SET message_time=datetime('now','-8 days') WHERE message_id='45'")
        conn.commit()
        conn.close()
        pipeline = UpstreamPipeline(self.db_path, self.outbox_path, allowed_groups={"resgroup"})
        try:
            items = pipeline.pull_shared_messages(50)
            self.assertEqual(len(items), 44)
            self.assertTrue(all(item["group_handle"] == "@resgroup" for item in items))
            card = _format_card({"sender_peer": "88", "display_name": "vendor", "decision": "supplier",
                                 "details": {}}, [{**items[0], "reason": "明确供货", "evidence": items[0]["text"]}])
            self.assertIn("https://t.me/resgroup/", card)
        finally:
            pipeline.close()

    def test_unix_seconds_use_message_age_and_prioritize_recent_posts(self):
        pipeline = UpstreamPipeline(self.db_path, self.outbox_path)
        self.addCleanup(pipeline.close)
        pipeline.db.execute("UPDATE messages SET message_time=strftime('%s','now','-8 days') WHERE message_id='45'")
        pipeline.db.execute("UPDATE messages SET message_time=strftime('%s','now') WHERE message_id='2'")
        pipeline.db.commit()
        self.assertEqual(pipeline.pull_shared_messages(1)[0]["message_id"], "2")
        self.assertEqual(len(pipeline.pull_shared_messages()), 44)

    def test_old_review_failures_leave_room_for_new_messages_and_do_not_refresh_score_time(self):
        pipeline = UpstreamPipeline(self.db_path, self.outbox_path)
        self.addCleanup(pipeline.close)
        old = pipeline.pull_shared_messages(5)
        def unavailable(_item):
            raise TimeoutError('provider unavailable')
        pipeline.process_batch(old, classify=lambda _: 0.9, review=unavailable)
        pipeline.db.execute("UPDATE upstream_review_queue SET updated_at=datetime('now','-2 minutes'), "
                            "screened_at=datetime('now','-2 days')")
        pipeline.db.commit()
        new = pipeline.pull_shared_messages(5)
        result = pipeline.process_batch(new, classify=lambda _: 0.1, review=unavailable, limit=5)
        self.assertEqual(result['failed'], 1)
        self.assertEqual(result['status']['screened'], 4)
        self.assertEqual(result['status']['screened_24h'], 4)
        self.assertEqual(result['status']['pending'], 6)

    def test_supplier_upgrade_after_negative_review_is_reported(self):
        pipeline = UpstreamPipeline(self.db_path, self.outbox_path)
        try:
            first = pipeline.pull_shared_messages(1)
            pipeline.process_batch(first, classify=lambda _item: 1.0, review=lambda item: {
                "decision": "supplier", "relation": "direct", "reason": "供货", "evidence": item["text"], "details": {}})
            negative = [{**first[0], "message_id": "negative", "text": "不是供货方"}]
            pipeline.process_batch(negative, classify=lambda _item: 1.0, review=lambda item: {
                "decision": "not_supplier", "relation": "unclear", "reason": "排除", "evidence": item["text"], "details": {}})
            candidate = [{**first[0], "message_id": "positive-again", "text": "后来确认提供 CCmax 中转"}]
            result = pipeline.process_batch(candidate, classify=lambda _item: 1.0, review=lambda item: {
                "decision": "supplier", "relation": "direct", "reason": "重新确认供货", "evidence": item["text"], "details": {}})
            self.assertGreater(result["queued"], 0)
            box = NotificationOutbox(self.outbox_path)
            try:
                self.assertTrue(box.db.execute("SELECT 1 FROM private_notification_outbox WHERE payload LIKE '%重新确认供货%'").fetchone())
            finally:
                box.close()
        finally:
            pipeline.close()

    def test_long_report_is_split_below_outbox_limit_and_enqueue_failure_retries(self):
        profile = {"sender_peer": "88", "display_name": "vendor", "decision": "supplier",
                   "details": {"price": {"value": "价格" + "x" * 300, "group_name": "群", "time": "现在"}}}
        items = [{"group_peer": "g1", "group_handle": "resgroup", "group_name": "资源群", "message_id": str(i),
                  "message_time": "now", "reason": "供货" + str(i), "evidence": "原话" + str(i)} for i in range(30)]
        parts = _split_report("\n\n".join([_format_card(profile, items)] * 10), limit=1000)
        self.assertGreater(len(parts), 1)
        self.assertTrue(all(len(part) <= 4096 for part in parts))

        pipeline = UpstreamPipeline(self.db_path, self.outbox_path)
        try:
            source = pipeline.pull_shared_messages(1)
            with patch.object(NotificationOutbox, "enqueue", side_effect=ValueError("payload too long")):
                result = pipeline.process_batch(source, classify=lambda _item: 1.0, review=lambda item: {
                    "decision": "supplier", "relation": "direct", "reason": "供货", "evidence": item["text"], "details": {}})
            self.assertEqual(result["failed"], 1)
            row = pipeline.db.execute("SELECT status,last_error FROM upstream_review_queue WHERE message_id=?", (source[0]["message_id"],)).fetchone()
            self.assertEqual(row["status"], "pending")
            self.assertIn("report enqueue", row["last_error"])
        finally:
            pipeline.close()

    def test_rpm_priority_requires_clear_scope_and_no_limit_language(self):
        from upstream_pipeline import _priority_rpm
        profile = {"details": {"rpm": {"value": "最高 3000 RPM", "evidence": "每个渠道单模型最多 3000 RPM"}}}
        self.assertFalse(_priority_rpm(profile))
        profile["details"]["rpm"] = {"value": "未知", "evidence": "每个渠道单模型 2400 RPM"}
        self.assertTrue(_priority_rpm(profile))
        profile["details"]["rpm"]["evidence"] = "每个渠道单模型不超过 2400 RPM"
        self.assertFalse(_priority_rpm(profile))
        profile["details"]["rpm"]["evidence"] = "不是每个渠道单模型 2400 RPM"
        self.assertFalse(_priority_rpm(profile))

    def test_oversized_single_line_and_html_entities_are_split_safely(self):
        from telegram_html import chunks
        parts = _split_report('<b>' + '🟢' * 5000 + '</b>')
        self.assertGreater(len(parts), 1)
        self.assertTrue(all(len(part) <= 3500 for part in parts))
        html_parts = chunks('<b>abc &amp; ' + 'x' * 100 + '</b>', 30)
        self.assertTrue(all(len(part) <= 30 for part in html_parts))
        self.assertTrue(all(part.count('<b>') == part.count('</b>') for part in html_parts))
        self.assertIn('&amp;', ''.join(html_parts))

    def test_literal_evidence_can_come_from_adjacent_context(self):
        candidate = {"text": "这里提供渠道", "context_before": ["我这边能供 CCmax 中转"],
                     "context_after": []}
        result = _validate({"decision": "pending", "relation": "unclear", "reason": "上下游关系需核实",
                            "evidence": "我这边能供 CCmax 中转"}, candidate)
        self.assertEqual(result["decision"], "pending")

    def test_operator_provided_supplier_info_updates_matching_profile_with_source(self):
        pipeline = UpstreamPipeline(self.db_path, self.outbox_path)
        try:
            initial = pipeline.pull_shared_messages(1)
            pipeline.process_batch(initial, classify=lambda _item: 1.0,
                review=lambda item: {"decision": "supplier", "relation": "direct", "reason": "供应中转",
                                     "evidence": item["text"], "details": {}})
            self.assertEqual(pipeline.queue_operator_note("operator-77", "88", "We tested zero injection",
                                                           user_verified=True)["queued"], True)
            result = pipeline.process_operator_notes(review=lambda item: {
                "decision": "supplier", "relation": "direct", "reason": "运营确认已测试",
                "evidence": "zero injection", "details": {
                    "zero_injection": {"value": "0 注入", "evidence": "zero injection"}}})
            self.assertEqual(result["completed"], 1)
            self.assertIn("含用户已验证的补充", pipeline.report())
            history = pipeline.db.execute("SELECT source_kind,group_name FROM upstream_field_history WHERE field='zero_injection'").fetchone()
            self.assertEqual(tuple(history), ("user_verified", "运营提供材料"))
            self.assertEqual(pipeline.queue_operator_note("operator-78", "missing-id", "another note")["reason"],
                             "account_not_found_or_ambiguous")
        finally:
            pipeline.close()


if __name__ == "__main__":
    unittest.main()
