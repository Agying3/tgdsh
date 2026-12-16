import json
import urllib.error
import unittest
from unittest.mock import patch, MagicMock

from dsh_review import DSHUnavailable, ReviewValidationError
from model_review_adapter import (ModelReviewAdapter, ModelReviewConfig,
                                  create_configured_adapter)


class ModelReviewAdapterTests(unittest.TestCase):
    def make(self, response, *, retries=0, sleeper=lambda _: None, fallback=""):
        calls = []
        def transport(url, payload, timeout):
            calls.append((url, payload, timeout))
            if isinstance(response, list):
                value = response.pop(0)
                if isinstance(value, BaseException):
                    raise value
                return value
            return response
        config = ModelReviewConfig("https://api.example/v1", "deepseekv4flash", "CCmax API buyers", retries=retries, fallback_model=fallback, fallback_endpoint="https://backup.example/v1" if fallback else "")
        return ModelReviewAdapter(config, api_key="primary-test-key", fallback_api_key="backup-test-key" if fallback else "", transport=transport, sleeper=sleeper), calls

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

    def test_upstream_review_uses_same_model_with_separate_supplier_instructions(self):
        verdict = {"decision": "supplier", "relation": "direct", "reason": "提供中转",
                   "evidence": "provide relay", "details": {"rpm": {"value": "2400", "evidence": "2400 RPM"}}}
        adapter, calls = self.make(self.response(verdict))
        result = adapter.review_upstream({"text": "provide relay, 2400 RPM", "context_before": ["context"]})
        self.assertEqual(result["decision"], "supplier")
        url, payload, _ = calls[0]
        self.assertEqual(url, "https://api.example/v1/chat/completions")
        self.assertEqual(payload["model"], "deepseekv4flash")
        self.assertIn("供货方", payload["messages"][0]["content"])
        self.assertNotIn("buyer", payload["messages"][0]["content"])

    def test_evidence_must_be_literal_and_invalid_output_fails_closed(self):
        adapter, _ = self.make(self.response({"decision": "lead", "target_fit": "yes",
            "reason": "match", "evidence": "not in source"}))
        with self.assertRaises(ReviewValidationError):
            adapter.review({"text": "source"})

    def test_explicit_not_lead_may_have_empty_evidence(self):
        adapter, _ = self.make(self.response({"decision": "not_lead", "target_fit": "no",
            "reason": "原文明确表示只接受官方直连", "evidence": ""}))
        result = adapter.review({"text": "Only official direct key, no relay."})
        self.assertEqual(result["decision"], "not_lead")
        self.assertEqual(result["evidence"], "")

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

    def test_fallback_shared_between_review_and_chat_and_recovery(self):
        ok = self.response({"decision":"lead", "target_fit":"yes", "reason":"purchase", "evidence":"buy"})
        reply = {"choices":[{"message":{"content":"hello"}}]}
        adapter, calls = self.make([TimeoutError(), TimeoutError(), ok, reply, TimeoutError(), reply, reply],
                                   retries=1, fallback="spare")
        now = 1
        adapter.transport.clock = lambda: now
        self.assertEqual(adapter.review({"text":"buy"})["decision"], "lead")
        for now in (600, 601, 1201):
            self.assertEqual(adapter.converse("hi", history=[], facts={}), "hello")
        main = adapter.config.model
        self.assertEqual([p['model'] for _,p,_ in calls], [main,main,'spare','spare',main,'spare',main])
        self.assertEqual(calls[1][1]['messages'], calls[2][1]['messages'])

    def test_fallback_does_not_loop_or_bypass_evidence(self):
        bad = self.response({"decision":"lead", "target_fit":"yes", "reason":"purchase", "evidence":"fabricated"})
        adapter, calls = self.make([{}, {}, OSError(), bad], fallback="spare")
        for error in (ReviewValidationError, DSHUnavailable, ReviewValidationError):
            with self.assertRaises(error):
                adapter.review({"text":"buy"})
        self.assertEqual([p['model'] for _,p,_ in calls][-2:], ['spare','spare'])

    def test_auth_error_can_fail_over_to_different_provider(self):
        errors = [urllib.error.HTTPError('url', 401, 'unauthorized', {}, None) for _ in range(4)]
        adapter, calls = self.make(errors.copy(), fallback="spare")
        for _ in range(3):
            with self.assertRaises(DSHUnavailable):
                adapter.review({"text": "buy"})
        self.assertEqual([p['model'] for _, p, _ in calls], [adapter.config.model] * 2 + ['spare'] * 2)
        for error in errors:
            error.close()

    def test_same_model_name_routes_credentials_and_probes_primary(self):
        args = dict(endpoint='https://api.example/v1', model='same', target_profile='buyers',
                    fallback_model='same', fallback_endpoint='https://backup.example/v2/chat/completions')
        env = {'MODEL_REVIEW_API_KEY': 'main-test', 'MODEL_REVIEW_FALLBACK_API_KEY': 'backup-test'}
        adapter = create_configured_adapter(**args, env=env)
        now = 1
        adapter.transport.clock = lambda: now
        success = MagicMock()
        success.__enter__.return_value.read.return_value = b'{"choices":[{"message":{"content":"ok"}}]}'
        with patch('model_review_adapter.urllib.request.build_opener') as opener:
            send = opener.return_value.open
            send.side_effect = [TimeoutError(), TimeoutError(), success, success, success]
            with self.assertRaises(DSHUnavailable):
                adapter.converse('hi', history=[], facts={})
            for now in (2, 601, 602):
                self.assertEqual(adapter.converse('hi', history=[], facts={}), 'ok')
            requests = [call.args[0] for call in send.call_args_list]
            main = ('https://api.example/v1/chat/completions', 'Bearer main-test')
            other = ('https://backup.example/v2/chat/completions', 'Bearer backup-test')
            self.assertEqual([(req.full_url, req.get_header('Authorization')) for req in requests],
                             [main, main, other, other, main])
            self.assertEqual(requests[1].data, requests[2].data)

    def test_same_url_and_model_switch_keys_after_auth_failures(self):
        endpoint = 'https://api.example/v1'
        adapter = create_configured_adapter(
            endpoint=endpoint, model='same', target_profile='buyers', fallback_model='same',
            fallback_endpoint=endpoint, env={'MODEL_REVIEW_API_KEY': 'main-test',
                                              'MODEL_REVIEW_FALLBACK_API_KEY': 'backup-test'})
        success = MagicMock()
        success.__enter__.return_value.read.return_value = b'{"choices":[{"message":{"content":"ok"}}]}'
        errors = [urllib.error.HTTPError(endpoint, 401, 'unauthorized', {}, None) for _ in range(2)]
        for error in errors:
            self.addCleanup(error.close)
        with patch('model_review_adapter.urllib.request.build_opener') as opener:
            send = opener.return_value.open
            send.side_effect = [*errors, success]
            with self.assertRaises(DSHUnavailable):
                adapter.converse('hi', history=[], facts={})
            self.assertEqual(adapter.converse('hi', history=[], facts={}), 'ok')
            requests = [call.args[0] for call in send.call_args_list]
            self.assertEqual({r.full_url for r in requests}, {endpoint + '/chat/completions'})
            self.assertEqual([r.get_header('Authorization') for r in requests],
                             ['Bearer main-test', 'Bearer main-test', 'Bearer backup-test'])

    def test_optional_fallback_requires_distinct_key_and_valid_endpoint(self):
        args = dict(endpoint='https://api.example/v1', model='m', target_profile='buyers')
        env = {'MODEL_REVIEW_API_KEY': 'main-test'}
        self.assertIsNotNone(create_configured_adapter(**args, env=env))
        args.update(fallback_model='x', fallback_endpoint='https://backup.example/v1')
        self.assertIsNone(create_configured_adapter(**args, env=env))
        with self.assertRaises(ValueError):
            create_configured_adapter(**args, env=env | {'MODEL_REVIEW_FALLBACK_API_KEY':'main-test'})
        args['fallback_endpoint'] = args['endpoint']
        with self.assertRaisesRegex(ValueError, 'independent API key'):
            create_configured_adapter(**args, env=env | {'MODEL_REVIEW_FALLBACK_API_KEY':' main-test '})
        args['fallback_endpoint'] = 'http://api.example/v1'
        with self.assertRaises(ValueError):
            create_configured_adapter(**args, env=env | {'MODEL_REVIEW_FALLBACK_API_KEY':'backup-test'})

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
        self.assertEqual(timeout, 60.0)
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

    def test_conversation_keeps_full_prior_history_in_order(self):
        adapter, calls = self.make({"choices": [{"message": {"content": "明白。"}}]})
        history = [{"role": "user", "content": f"早期内容 {i}"} for i in range(20)]
        adapter.converse("继续", history=history, facts={})
        messages = calls[0][1]["messages"]
        sent_history = [item["content"] for item in messages if item["role"] == "user"]
        self.assertEqual(sent_history[0], "早期内容 0")
        self.assertEqual(sent_history[19], "早期内容 19")
        self.assertEqual(sent_history[-1], "继续")

    def test_conversation_accepts_large_operator_message(self):
        adapter, calls = self.make({"choices": [{"message": {"content": "我看完了。"}}]})
        question = "请分析这个日志：\n" + ("error line\n" * 300)
        answer = adapter.converse(question, history=[], facts={})
        self.assertEqual(answer, "我看完了。")
        self.assertEqual(calls[0][1]["messages"][-1]["content"], question)

    def test_multimodal_chat_sends_supported_image_in_current_turn(self):
        import base64
        adapter, calls = self.make({"choices": [{"message": {"content": "截图里是一个Python报错。"}}]})
        adapter.converse_with_attachments(
            "帮我看一下", history=[], facts={"status": "active"},
            attachments=[{"kind": "image", "mime_type": "image/png",
                          "data": base64.b64encode(b"fake image bytes").decode()}])
        content = calls[0][1]["messages"][-1]["content"]
        self.assertEqual(content[0]["type"], "text")
        self.assertEqual(content[1]["type"], "image_url")
        self.assertTrue(content[1]["image_url"]["url"].startswith("data:image/png;base64,"))

    def test_memory_proposal_output_is_structured_and_bounded(self):
        adapter, calls = self.make({"choices": [{"message": {"content":
            '{"items":[{"category":"preference","content":"中文回答，先给结论"}]}'}}]})
        result = adapter.extract_memory_proposals(
            history=[{"role": "user", "content": "以后请先告诉我结论"}], existing=[])
        self.assertEqual(result, [{"category": "preference", "content": "中文回答，先给结论"}])
        self.assertEqual(calls[0][1]["response_format"], {"type": "json_object"})

    def test_proactive_chat_requires_a_relevant_message_or_returns_empty(self):
        adapter, _ = self.make({"choices": [{"message": {"content": '{"message":""}'}}]})
        self.assertEqual(adapter.propose_proactive_chat(history=[], facts={}), "")
        adapter, _ = self.make({"choices": [{"message": {"content": '{"message":"想继续聊下你提到的筛选准确率。"}'}}]})
        self.assertIn("筛选准确率", adapter.propose_proactive_chat(history=[], facts={}))


if __name__ == "__main__":
    unittest.main()
