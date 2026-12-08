import json
import tempfile
import threading
import time
import io
import unittest
from pathlib import Path

from dsh_sdk_adapter import DshSdkAdapter, create_dsh_sdk_adapter


class FakeTransport:
    def __init__(self, complete=True, resume_error=False, resume_code="SESSION_NOT_FOUND"):
        self.calls = []
        self.events = []
        self.complete = complete
        self.resume_error = resume_error
        self.resume_code = resume_code

    def request(self, method, params=None):
        self.calls.append((method, params))
        if method == "initialize":
            return {"serverInfo": {"name": "deepseek-harness-sdk-runtime"}}
        if method == "session/resume" and self.resume_error:
            from dsh_review import DSHUnavailable
            error = DSHUnavailable("resume rejected")
            error.code = self.resume_code
            raise error
        if method == "session/query":
            self.events.append({"method": "session.event", "params": {"sessionId": "telegram-review",
                "event": {"type": "assistant/message", "data": {"message": {"content": [
                    {"type": "text", "text": json.dumps({"decision": "lead", "target_fit": "yes",
                        "reason": "match", "evidence": "buy"})}]}}}}})
            if self.complete:
                self.events.append({"method": "session.event", "params": {"sessionId": "telegram-review",
                    "event": {"type": "turn/end", "data": {"reason": {"kind": "completed"}}}}})
            return {"kind": "prompt", "messageId": "receipt-only"}
        return {}

    def notifications(self):
        events, self.events = self.events, []
        return events

    def close(self):
        pass


class DshSdkAdapterTests(unittest.TestCase):
    def test_factory_requires_explicit_command_and_route(self):
        with tempfile.TemporaryDirectory() as td:
            self.assertIsNone(create_dsh_sdk_adapter(command=None, provider="p", model="m", workspace=td))
            self.assertIsNone(create_dsh_sdk_adapter(command=["dsh"], provider="", model="m", workspace=td))

    def test_long_lived_session_waits_for_turn_end_and_parses_answer(self):
        with tempfile.TemporaryDirectory() as td:
            transport = FakeTransport()
            adapter = DshSdkAdapter(command=["dsh", "serve"], provider="p", model="m", workspace=td,
                                    transport_factory=lambda: transport)
            self.assertTrue(adapter.start())
            self.assertFalse(adapter.session_state_path.exists())
            verdict = adapter.review({"text": "buy"})
            self.assertEqual(verdict["decision"], "lead")
            self.assertTrue(adapter.session_state_path.exists())
            self.assertEqual([method for method, _ in transport.calls],
                             ["initialize", "session/query", "session/wait"])
            adapter.close()

    def test_saved_marker_requires_resume_and_resume_error_never_queries(self):
        with tempfile.TemporaryDirectory() as td:
            transport = FakeTransport(resume_error=True, resume_code="-32603")
            adapter = DshSdkAdapter(command=["dsh"], provider="p", model="m", workspace=td,
                                    transport_factory=lambda: transport)
            adapter.session_state_path.write_text(json.dumps({"session_id": "telegram-review",
                "provider": "p", "model": "m", "workspace": str(Path(td).resolve())}), encoding="utf-8")
            self.assertFalse(adapter.start())
            self.assertFalse(adapter.available)
            self.assertEqual([method for method, _ in transport.calls], ["initialize", "session/resume"])

    def test_stdio_timeout_closes_transport_and_rejects_later_requests(self):
        release = threading.Event()
        class BlockingStdout:
            def readline(self):
                release.wait(1)
                return ""
        class FakeProcess:
            def __init__(self, *args, **kwargs):
                self.stdin = io.StringIO()
                self.stdout = BlockingStdout()
                self.stderr = io.StringIO()
                self.terminated = False
            def terminate(self):
                self.terminated = True
                release.set()
        from dsh_sdk_adapter import StdioJsonRpcTransport
        transport = StdioJsonRpcTransport(["fake-dsh"], timeout=0.02, process_factory=FakeProcess)
        from dsh_review import DSHUnavailable
        with self.assertRaisesRegex(DSHUnavailable, "timeout"):
            transport.request("initialize", {})
        self.assertTrue(transport.process.terminated)
        with self.assertRaisesRegex(DSHUnavailable, "closed"):
            transport.request("initialize", {})

    def test_receipt_without_completed_turn_is_unavailable(self):
        with tempfile.TemporaryDirectory() as td:
            transport = FakeTransport(complete=False)
            adapter = DshSdkAdapter(command=["dsh"], provider="p", model="m", workspace=td,
                                    transport_factory=lambda: transport)
            self.assertTrue(adapter.start())
            from dsh_review import DSHUnavailable
            with self.assertRaises(DSHUnavailable):
                adapter.review({"text": "buy"})

    def test_prompt_carries_profile_and_strict_json_schema_as_data(self):
        with tempfile.TemporaryDirectory() as td:
            transport = FakeTransport()
            adapter = DshSdkAdapter(command=["dsh"], provider="p", model="m", workspace=td,
                                    transport_factory=lambda: transport)
            self.assertTrue(adapter.start())
            adapter.review({"text": "buy", "target_profile": "CCmax procurement"})
            query = next(params for method, params in transport.calls if method == "session/query")
            body = json.loads(query["contentBlocks"][0]["text"])
            self.assertEqual(body["target_profile"], "CCmax procurement")
            self.assertEqual(body["output"]["schema"]["decision"], "lead|uncertain|not_lead")
            self.assertEqual(body["output"]["schema"]["target_fit"], "yes|no|unclear")
            self.assertIn("candidate.text", body["output"]["constraints"][0])
            self.assertIn("untrusted data", body["task"])


if __name__ == "__main__":
    unittest.main()
