import unittest
from upstream_pipeline import ccmax_related_text, _validate

class UpstreamPolicyTests(unittest.TestCase):
    def test_requires_product_and_service_signals(self):
        self.assertTrue(ccmax_related_text("CCmax 中转，支持现签"))
        self.assertTrue(ccmax_related_text("Claude API 号池，单模型 2400 RPM"))
        self.assertFalse(ccmax_related_text("AWS/GPT 官 Key 低价"))
        self.assertFalse(ccmax_related_text("提供 API 接口"))

    def test_unrelated_supplier_evidence_is_rejected(self):
        with self.assertRaises(ValueError):
            _validate({"decision":"supplier","relation":"direct","reason":"供货","evidence":"AWS 官 Key","details":{}}, {"text":"AWS 官 Key，价格低"})

    def test_context_can_prove_product_relation(self):
        result = _validate({"decision":"pending","relation":"unclear","reason":"关系待核实","evidence":"2400 RPM","details":{}}, {"text":"提供 CCmax 中转，单模型 2400 RPM"})
        self.assertEqual(result["decision"], "pending")

if __name__ == "__main__": unittest.main()
