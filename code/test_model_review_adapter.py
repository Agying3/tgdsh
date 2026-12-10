import json
import urllib.error
import unittest

from dsh_review import DSHUnavailable, ReviewValidationError
from model_review_adapter import (ModelReviewAdapter, ModelReviewConfig,
                                  create_configured_adapter)


class ModelReviewAdapterTests(unittest.TestCase):
    def make(self, response, *, retries=0, sleeper=lambda _: None):
        calls = []
        def transport(url, payload, timeout):
            calls.append((url, payload, timeout))
            if isinstance(response, list):
                value = response.pop(0)
                if isinstance(value, BaseException):
                    raise value
                return value
            return response
        config = ModelReviewConfig("https://api.example/v1", "deepseekv4flash", "CCmax API buyers", retries=retries)
        return ModelReviewAdapter(config, api_key="local-test-key", transport=transport, sleeper=sleeper), calls

    @staticmethod
    def response(verdict):
        return {"choices": [{"message": {"content": json.dumps(verdict, ensure_ascii=False)}}]}

    def test_valid_verdict_and_target_profile_are_sent(self):
        adapter, calls = self.make(self.response({"decision": "lead", "target_fit": "yes",
            "reason": "明确采购", "evidence": "要买API"}))
        result = adapter.review({"text": "我想要买API", "context_before": ["请问价格"]})
        self.assertEqual(result["decision"], "lead")
        url, payload, timeout = calls[0]
        self.assertEqual(url, "https://api.example/v1/chat/completions")
        self.assertEqual(payload["model"], "deepseekv4flash")
        self.assertEqual(timeout, 60.0)
        self.assertIn("CCmax API buyers", payload["messages"][1]["content"])

    def test_evidence_must_be_literal_and_invalid_output_fails_closed(self):
        adapter, _ = self.make(self.response({"decision": "lead", "target_fit": "yes",
            "reason": "match", "evidence": "not in source"}))
        with self.assertRaises(ReviewValidationError):
            adapter.review({"text": "source"})

    def test_review_sends_only_the_configured_profile(self):
        adapter, calls = self.make(self.response({"decision": "lead", "target_fit": "yes",
            "reason": "明确采购", "evidence": "买额度"}))
        adapter.review({"text": "想买额度", "target_profile": "different first-pass profile"})
        request = json.loads(calls[0][1]["messages"][1]["content"])
        self.assertEqual(request["target_profile"], "CCmax API buyers")
        self.assertNotIn("target_profile", request["candidate"])

    def test_retry_transient_transport_then_succeed(self):
        adapter, calls = self.make([TimeoutError(), self.response({"decision": "lead", "target_fit": "yes",
            "reason": "match", "evidence": "buy it"})], retries=1)
        result = adapter.review({"text": "buy it today"})
        self.assertEqual(result["decision"], "lead")
        self.assertEqual(len(calls), 2)

    def test_nonretryable_http_error_does_not_retry(self):
        err = urllib.error.HTTPError("url", 401, "unauthorized", {}, None)
        adapter, calls = self.make([err, self.response({})], retries=2)
        with self.assertRaises(DSHUnavailable):
            adapter.review({"text": "source"})
        self.assertEqual(len(calls), 1)

    def test_missing_key_or_route_disables_adapter(self):
        self.assertIsNone(create_configured_adapter(endpoint="https://api.example/v1", model="m",
            target_profile="buyers", env={}))

    def test_conversation_uses_short_history_local_facts_and_existing_model(self):
        adapter, calls = self.make({"choices": [{"message": {"content": "我推荐小明，因为他明确询价。"}}]})
        answer = adapter.converse(
            "为什么推荐小明？",
            history=[{"role": "user", "content": "有什么目标？"},
                     {"role": "assistant", "content": "小明正在求购。"}],
            facts={"recent_confirmed_leads": [{"name": "小明"}]},
        )
        self.assertEqual(answer, "我推荐小明，因为他明确询价。")
        _, payload, timeout = calls[0]
        messages = payload["messages"]
        self.assertEqual(payload["model"], "deepseekv4flash")
        self.assertEqual(timeout, 20.0)
        self.assertEqual(timeout, 20.0)
        self.assertEqual([message["role"] for message in messages],
                         ["system", "user", "assistant", "user", "user"])
        self.assertIn("小明", messages[3]["content"])
        self.assertEqual(messages[-1]["content"], "为什么推荐小明？")
        self.assertNotIn("tools", payload)

    def test_conversation_rejects_empty_or_malformed_responses(self):
        adapter, calls = self.make({"choices": [{"message": {"content": "  "}}]}, retries=3)
        with self.assertRaises(ReviewValidationError):
            adapter.converse("你好", history=[], facts={})
        self.assertEqual(len(calls), 1)

    def test_conversation_timeout_is_single_attempt(self):
        adapter, calls = self.make([TimeoutError("offline")], retries=4)
        with self.assertRaises(DSHUnavailable):
            adapter.converse("你好", history=[], facts={})
        self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()
