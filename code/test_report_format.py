import unittest

from command_entry import render_target_chunks


class ReportFormatTests(unittest.TestCase):
    def rows(self):
        return [
            {"sender_peer": "42", "sender": "小明", "username": "@xiaoming",
             "group_peer": "-1", "group_name": "群甲", "handle": "group_a", "message_id": "10",
             "message_time": "2026-12-09T01:00:00+00:00", "product": "CCMax 中转",
             "evidence": "求 CCMax 中转，按量怎么卖？", "reason": "明确询价并说明用量",
             "purchase_intent_score": 0.92},
            {"sender_peer": "42", "sender": "小明", "username": "@xiaoming",
             "group_peer": "-2", "group_name": "群乙", "handle": "", "message_id": "11",
             "message_time": "2026-12-09T02:00:00+00:00", "product": "CCMax 中转",
             "evidence": "还想了解稳定性", "reason": "继续追问服务条件",
             "purchase_intent_score": 0.7},
            {"sender_peer": "99", "sender": "小红", "username": "@xiaohong",
             "group_peer": "-3", "group_name": "群丙", "handle": "group_c", "message_id": "12",
             "message_time": "2026-12-09T03:00:00+00:00", "product": "Claude API",
             "evidence": "有没有 Claude API 中转？", "reason": "直接询问 API 中转",
             "purchase_intent_score": 0.81},
        ]

    def test_merges_target_groups_and_uses_code_style_and_links(self):
        text = render_target_chunks(self.rows(), limit=1200)[0]
        self.assertEqual(text.count("<code>小明</code>"), 1)
        self.assertIn("<code>@xiaoming</code>", text)
        self.assertIn("<code>群甲</code>、<code>群乙</code>", text)
        self.assertIn('<a href="https://t.me/group_a/10">打开原消息</a>', text)
        self.assertEqual(text.count("原话「"), 2)
        self.assertNotIn("重点摘要", text)

    def test_splits_by_target_and_marks_parts(self):
        chunks = render_target_chunks(self.rows(), limit=240)
        self.assertEqual(len(chunks), 2)
        self.assertTrue(chunks[0].startswith("第 1 部分/2"))
        self.assertTrue(chunks[1].startswith("第 2 部分/2"))
        self.assertTrue(all(chunk.count("原话「") == 1 for chunk in chunks))

    def test_single_lead_without_username_has_copyable_id_and_bounded_excerpt(self):
        row = {**self.rows()[0], "sender": "Ａ & B", "username": "无",
               "group_name": "群 <甲>", "evidence": "采购\n" + "需求" * 200, "handle": "id:123"}
        text, = render_target_chunks([row])
        fields = [line for line in text.splitlines() if line]
        self.assertEqual(len(fields), 3)
        self.assertIn("<code>Ａ &amp; B</code> · <code>42</code>", fields[0])
        self.assertEqual(fields[1], "群 <code>群 &lt;甲&gt;</code>")
        self.assertTrue(fields[2].startswith("原话「采购 需求"))
        self.assertTrue(fields[2].endswith("…」"))


if __name__ == "__main__":
    unittest.main()
