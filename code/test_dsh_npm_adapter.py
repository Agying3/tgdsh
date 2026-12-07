import io
import json
import tempfile
import unittest
from pathlib import Path

from dsh_npm_adapter import (DEFAULT_REQUEST_TIMEOUT_SECONDS, DSHNpmUnavailable,
                             DshNpmAdapter, create_configured_adapter,
                             prepare_review_candidate, validate_structured_verdict)


def frame(value):
    return json.dumps(value, ensure_ascii=False) + "\n"


class FakeInput:
    def __init__(self):
        self.lines = []
        self.closed = False

    def write(self, value):
        self.lines.append(value)
        return len(value)

    def flush(self):
        pass

    def close(self):
        self.closed = True


class FakeProcess:
    def __init__(self, stdout):
        self.stdin = FakeInput()
        self.stdout = io.StringIO(stdout)
        self.stderr = io.StringIO()
        self.returncode = None
        self.terminated = False

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated = True
        self.returncode = 0

    def wait(self, timeout=None):
        self.returncode = 0
        return 0

    def kill(self):
        self.returncode = -9


class DshNpmAdapterTests(unittest.TestCase):
    def make_adapter(self, frames, *, resume=False):
        process = FakeProcess("".join(frame(item) for item in frames))
        with tempfile.TemporaryDirectory() as tmp:
            adapter = DshNpmAdapter(
                dsh_home=Path(tmp) / "home", workspace=tmp, session_id="review-stable",
                provider="test-provider", model="test-model", resume=resume,
                executable="dsh", process_factory=lambda *a, **kw: process,
                request_timeout_seconds=0.1,
            )
            self.addCleanup(adapter.close)
            return adapter, process

    def test_initialize_resume_query_wait_and_assistant_event(self):
        assistant = json.dumps({"decision": "uncertain", "ccmax_fit": "unclear",
                                "reason": "测试结果", "evidence": "采购 CCMax"}, ensure_ascii=False)
        frames = [
            {"jsonrpc": "2.0", "id": "dsh-1", "result": {"serverInfo": {"name": "deepseek-harness-sdk-runtime"}}},
            {"jsonrpc": "2.0", "id": "dsh-2", "result": {}},
            {"jsonrpc": "2.0", "id": "dsh-3", "result": {"kind": "prompt", "messageId": "msg-1"}},
            {"jsonrpc": "2.0", "method": "session.event", "params": {"sessionId": "review-stable", "event": {"type": "assistant/message", "data": {"message": {"content": [{"type": "text", "text": assistant}]}}}}},
            {"jsonrpc": "2.0", "method": "session.event", "params": {"sessionId": "review-stable", "event": {"type": "turn/end", "data": {"reason": {"kind": "stop"}}}}},
            {"jsonrpc": "2.0", "id": "dsh-4", "result": {}},
            {"jsonrpc": "2.0", "id": "dsh-5", "result": {}},
        ]
        adapter, process = self.make_adapter(frames, resume=True)
        result = adapter.review({"group_peer": "-1", "message_id": "1", "sender_peer": "2",
                                 "text": "采购 CCMax", "purchase_intent_score": 0.75,
                                 "context_before": ["前一条"], "context_after": ["后一条"]})
        self.assertEqual(result["decision"], "uncertain")
        self.assertTrue(adapter.available)
        requests = [json.loads(line) for line in process.stdin.lines]
        self.assertEqual([request["method"] for request in requests],
                         ["initialize", "session/resume", "session/query", "session/wait"])
        self.assertEqual(requests[2]["params"]["sessionId"], "review-stable")
        self.assertIn('"sender_peer": "2"', requests[2]["params"]["contentBlocks"][0]["text"])
        prompt = requests[2]["params"]["contentBlocks"][0]["text"]
        self.assertIn('"context_before": ["前一条"]', prompt)
        self.assertIn('"context_after": ["后一条"]', prompt)
        self.assertIn("两侧独立计数", prompt)

    def test_initialize_identity_mismatch_is_unavailable(self):
        adapter, _ = self.make_adapter([
            {"jsonrpc": "2.0", "id": "dsh-1", "result": {"serverInfo": {"name": "other"}}},
        ])
        with self.assertRaises(DSHNpmUnavailable):
            adapter.start()
        self.assertFalse(adapter.available)

    def test_prompt_defines_ccmax_buyer_scope_and_avoids_invented_details(self):
        assistant = json.dumps({"decision": "uncertain", "ccmax_fit": "unclear",
                                "reason": "未确认实际采购意向", "evidence": "提到 CCmax"}, ensure_ascii=False)
        frames = [
            {"jsonrpc": "2.0", "id": "dsh-1", "result": {"serverInfo": {"name": "deepseek-harness-sdk-runtime"}}},
            {"jsonrpc": "2.0", "id": "dsh-2", "result": {"kind": "prompt", "messageId": "msg-1"}},
            {"jsonrpc": "2.0", "method": "session.event", "params": {"sessionId": "review-stable", "event": {"type": "assistant/message", "data": {"message": {"content": [{"type": "text", "text": assistant}]}}}}},
            {"jsonrpc": "2.0", "method": "session.event", "params": {"sessionId": "review-stable", "event": {"type": "turn/end", "data": {"reason": {"kind": "stop"}}}}},
            {"jsonrpc": "2.0", "id": "dsh-3", "result": {}},
        ]
        adapter, process = self.make_adapter(frames)
        adapter.review({"text": "有人提到 CCmax", "context_before": ["代理招商"],
                        "context_after": ["寻找 API Key 接入"], "group_peer": "-1",
                        "message_id": "1", "sender_peer": "2"})
        prompt = json.loads(process.stdin.lines[1])["params"]["contentBlocks"][0]["text"]
        for phrase in ("CCmax 中转 API 服务", "API Key 或代理接口", "同类中转服务卖家",
                       "仅提到 CCmax 不等于购买意向", "实际采购或使用意向", "不得假设价格"):
            self.assertIn(phrase, prompt)

    def test_json_rpc_error_is_unavailable(self):
        adapter, _ = self.make_adapter([
            {"jsonrpc": "2.0", "id": "dsh-1", "error": {"code": -32603, "message": "provider unavailable"}},
        ])
        with self.assertRaises(DSHNpmUnavailable):
            adapter.start()

    def test_stdio_eof_is_unavailable_and_process_is_terminated(self):
        adapter, process = self.make_adapter([])
        with self.assertRaises(DSHNpmUnavailable):
            adapter.start()
        self.assertTrue(process.terminated)
        self.assertFalse(adapter.available)
        self.assertTrue(process.stdin.closed)
        self.assertTrue(process.stdout.closed)
        self.assertTrue(process.stderr.closed)

    def test_missing_provider_model_gates_before_process_start(self):
        called = []
        with tempfile.TemporaryDirectory() as tmp:
            adapter = DshNpmAdapter(dsh_home=Path(tmp) / "home", workspace=tmp,
                                     process_factory=lambda *a, **kw: called.append(True))
            with self.assertRaisesRegex(DSHNpmUnavailable, "provider/model"):
                adapter.start()
        self.assertEqual(called, [])

    def test_factory_returns_none_until_both_routes_are_configured(self):
        import os
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            for provider, model in (("", ""), ("configured", ""),
                                    ("", "configured"), ("  ", "configured"),
                                    ("configured", "  ")):
                with self.subTest(provider=provider, model=model):
                    with patch.dict(os.environ, {"DSH_REVIEW_PROVIDER": provider,
                                                 "DSH_REVIEW_MODEL": model}, clear=False):
                        self.assertIsNone(create_configured_adapter(resume=False, workspace=tmp))

    def test_factory_builds_shared_long_lived_adapter_without_starting_it(self):
        import os
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(os.environ, {
                "LOCALAPPDATA": tmp,
                "DSH_REVIEW_PROVIDER": "configured-provider",
                "DSH_REVIEW_MODEL": "configured-model",
            }, clear=False):
                os.environ.pop("DSH_HOME", None)
                adapter = create_configured_adapter(resume=True, workspace=tmp)
            self.assertIsInstance(adapter, DshNpmAdapter)
            self.assertEqual(adapter.session_id, "telegram-review")
            self.assertTrue(adapter.resume)
            self.assertEqual(adapter.provider, "configured-provider")
            self.assertEqual(adapter.model, "configured-model")
            self.assertEqual(adapter.dsh_home, Path(tmp) / "DSHTargetBot" / "dsh-home")
            self.assertEqual(adapter.request_timeout_seconds, DEFAULT_REQUEST_TIMEOUT_SECONDS)
            self.assertIsNone(adapter.client)
            with patch.dict(os.environ, {"DSH_REVIEW_PROVIDER": "p", "DSH_REVIEW_MODEL": "m"}, clear=False):
                explicit = create_configured_adapter(resume=False, workspace=tmp, dsh_home=Path(tmp) / "custom")
            self.assertEqual(explicit.dsh_home, Path(tmp) / "custom")
            self.assertFalse(explicit.resume)

    def test_windows_default_uses_shared_web_dsh_home(self):
        import os
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(os.environ, {"LOCALAPPDATA": tmp}, clear=False):
                adapter = DshNpmAdapter(workspace=tmp, provider="p", model="m")
            self.assertEqual(adapter.dsh_home, Path(tmp) / "DSHTargetBot" / "dsh-home")

    def test_review_context_is_bounded_to_twenty_existing_entries(self):
        source = {"text": "target", "context": [f"post-{i}" for i in range(25)],
                  "group_peer": "-1", "message_id": "2", "sender_peer": "3"}
        result = prepare_review_candidate(source)
        self.assertEqual(result["context"], source["context"][:20])
        self.assertEqual(result["group_peer"], "-1")
        self.assertEqual(len(source["context"]), 25)

    def test_before_and_after_context_are_bounded_independently(self):
        source = {
            "text": "target",
            "context_before": [f"before-{i}" for i in range(25)],
            "context_after": [f"after-{i}" for i in range(25)],
        }
        result = prepare_review_candidate(source)
        self.assertEqual(result["context_before"], source["context_before"][:20])
        self.assertEqual(result["context_after"], source["context_after"][:20])
        self.assertEqual(len(result["context_before"]) + len(result["context_after"]), 40)

    def test_legacy_context_payload_remains_compatible(self):
        result = prepare_review_candidate({"text": "target", "context": ["one", "two"]})
        self.assertEqual(result["context"], ["one", "two"])
        self.assertNotIn("context_before", result)
        self.assertNotIn("context_after", result)

    def test_verdict_requires_schema_and_literal_evidence(self):
        checked = validate_structured_verdict({"decision": "lead", "ccmax_fit": "yes",
                                                "reason": "明确", "evidence": "原文"}, "这是原文文本")
        self.assertEqual(checked["decision"], "lead")
        for value in (
            {"decision": "other", "ccmax_fit": "yes", "evidence": ""},
            {"decision": "lead", "ccmax_fit": "yes", "evidence": "模型编造"},
        ):
            with self.assertRaises(DSHNpmUnavailable):
                validate_structured_verdict(value, "这是原文文本")


if __name__ == "__main__":
    unittest.main()
