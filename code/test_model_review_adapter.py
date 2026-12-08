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
        self.assertIn("CCmax API buyers", payload["messages"][1]["content"])

    def test_evidence_must_be_literal_and_invalid_output_fails_closed(self):
        adapter, _ = self.make(self.response({"decision": "lead", "target_fit": "yes",
            "reason": "match", "evidence": "not in source"}))
        with self.assertRaises(ReviewValidationError):
            adapter.review({"text": "source"})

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


if __name__ == "__main__":
    unittest.main()
