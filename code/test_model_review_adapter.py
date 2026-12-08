import json
import urllib.error
import unittest
from unittest.mock import Mock, patch

from model_review_adapter import (ModelReviewConfig, ModelReviewUnavailable,
    OpenAICompatibleReviewAdapter, UrlLibJSONTransport, create_configured_adapter,
    prepare_candidate, validate_verdict)


class ModelReviewAdapterTests(unittest.TestCase):
    def adapter(self, transport, **kwargs):
        return OpenAICompatibleReviewAdapter(
            ModelReviewConfig("https://mock.invalid/v1", "mock-model", "configurable buyer profile",
                              timeout_seconds=3, retries=1, max_reviews=2),
            transport=transport, sleeper=lambda _: None, **kwargs)

    def test_factory_fails_closed_without_endpoint_model_and_profile(self):
        self.assertIsNone(create_configured_adapter(env={}))
        self.assertIsNone(create_configured_adapter(env={"MODEL_REVIEW_ENDPOINT": "https://x"}))
        adapter = create_configured_adapter(env={"MODEL_REVIEW_ENDPOINT": "https://x/v1",
            "MODEL_REVIEW_MODEL": "m", "MODEL_REVIEW_TARGET_PROFILE": "buyers",
            "MODEL_REVIEW_TIMEOUT_SECONDS": "4", "MODEL_REVIEW_RETRIES": "0",
            "MODEL_REVIEW_MAX_REVIEWS": "5"})
        self.assertEqual(adapter.config.timeout_seconds, 4)
        self.assertEqual(adapter.config.retries, 0)
        self.assertEqual(adapter.config.max_reviews, 5)

    def test_mock_http_receives_json_request_and_context(self):
        verdict = {"decision": "lead", "target_fit": "yes", "reason": "询问接入",
                   "evidence": "需要 API Key 接入"}
        body = {"choices": [{"message": {"content": json.dumps(verdict, ensure_ascii=False)}}]}
        response = Mock()
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        response.read.return_value = json.dumps(body).encode()
        with patch("urllib.request.urlopen", return_value=response) as http:
            adapter = self.adapter(UrlLibJSONTransport())
            result = adapter.review({"text": "我需要 API Key 接入服务",
                "context_before": ["询问接口"], "context_after": ["下周测试"]})
        self.assertEqual(result["decision"], "lead")
        request = http.call_args.args[0]
        self.assertEqual(request.full_url, "https://mock.invalid/v1/chat/completions")
        self.assertEqual(http.call_args.kwargs["timeout"], 3)
        payload = json.loads(request.data.decode())
        user_data = json.loads(payload["messages"][1]["content"])
        candidate = user_data["candidate"]
        self.assertEqual(user_data["target_profile"], "configurable buyer profile")
        self.assertIn("untrusted data", payload["messages"][0]["content"])
        self.assertNotIn("configurable buyer profile", payload["messages"][0]["content"])
        self.assertEqual(candidate["context_before"], ["询问接口"])
        self.assertEqual(candidate["context_after"], ["下周测试"])
        self.assertEqual(payload["response_format"], {"type": "json_object"})

    def test_retries_transient_http_failure(self):
        transport = Mock()
        transport.post_json.side_effect = [urllib.error.HTTPError("https://x", 503, "", {}, None),
            {"choices": [{"message": {"content": json.dumps({"decision": "uncertain",
             "target_fit": "unclear", "reason": "意向不明", "evidence": "提到 CCmax"})}}]}]
        result = self.adapter(transport).review({"text": "只提到 CCmax"})
        self.assertEqual(result["decision"], "uncertain")
        self.assertEqual(transport.post_json.call_count, 2)

    def test_invalid_decision_and_evidence_fail_closed(self):
        invalid = [
            {"decision": "maybe", "reason": "r", "evidence": "原文", "target_fit": "yes"},
            {"decision": "lead", "reason": "r", "evidence": "编造", "target_fit": "yes"},
        ]
        for value in invalid:
            with self.subTest(value=value), self.assertRaises(ModelReviewUnavailable):
                validate_verdict(value, "这是原文")

    def test_generic_verdict_does_not_emit_ccmax_specific_field(self):
        result = validate_verdict({"decision": "lead", "target_fit": "yes",
            "reason": "符合配置的目标画像", "evidence": "购买服务"}, "计划购买服务")
        self.assertEqual(set(result), {"decision", "target_fit", "reason", "evidence"})
        self.assertNotIn("ccmax_fit", result)

    def test_lead_without_confirmed_generic_fit_is_downgraded(self):
        result = validate_verdict({"decision": "lead", "target_fit": "unclear",
            "reason": "画像匹配尚不明确", "evidence": "购买服务"}, "计划购买服务")
        self.assertEqual(result["decision"], "uncertain")

    def test_budget_and_timeout_fail_closed(self):
        transport = Mock()
        transport.post_json.side_effect = TimeoutError()
        adapter = self.adapter(transport)
        for _ in range(2):
            with self.assertRaises(ModelReviewUnavailable):
                adapter.review({"text": "原文"})
        self.assertEqual(adapter.reviews_remaining, 0)
        with self.assertRaisesRegex(ModelReviewUnavailable, "budget"):
            adapter.review({"text": "原文"})
        self.assertEqual(transport.post_json.call_count, 4)

    def test_context_compatibility_and_independent_limits(self):
        candidate = prepare_candidate({"text": "t", "context_before": list(map(str, range(25))),
                                       "context_after": list(map(str, range(30)))})
        self.assertEqual(len(candidate["context_before"]), 20)
        self.assertEqual(len(candidate["context_after"]), 20)
        self.assertEqual(prepare_candidate({"text": "t", "context": ["old"]})["context"], ["old"])


if __name__ == "__main__":
    unittest.main()
