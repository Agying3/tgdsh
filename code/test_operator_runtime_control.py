import unittest
from unittest.mock import patch

import operator_runtime_control as control
import test_operator_list as fixtures


class RuntimeControlTests(unittest.TestCase):
    def setUp(self):
        self.data = fixtures.OperatorListTests()
        self.addCleanup(self.data.doCleanups)
        self.data.setUp()
        self.data.config.groups.write_text('{"groups": []}', encoding="utf-8")

    def test_existing_runtime_is_not_started_again(self):
        with patch.object(control.operator_monitor, "snapshot", return_value={"running": True}):
            with patch.object(control.subprocess, "Popen") as launch:
                code, result = control.start(self.data.config, wait=lambda _: None)
        self.assertEqual(code, 200)
        self.assertFalse(result["started"])
        launch.assert_not_called()

    def test_start_uses_fixed_local_runtime_args_and_detaches(self):
        class Child:
            def poll(self):
                return None

        launched = {}
        def popen(args, **kwargs):
            launched["args"] = args
            launched["kwargs"] = kwargs
            return Child()
        with patch.object(control.operator_monitor, "snapshot", return_value={"running": False}):
            code, result = control.start(self.data.config, popen=popen, wait=lambda _: None)
        self.assertEqual(code, 202)
        self.assertTrue(result["started"])
        args = launched["args"]
        self.assertEqual(args[1], str(control._RUNTIME))
        self.assertEqual(args[2], "run")
        self.assertIn(str(self.data.config.data), args)
        self.assertIn(str(self.data.config.groups), args)
        self.assertIsNot(launched["kwargs"].get("shell"), True)
        self.assertTrue(launched["kwargs"].get("start_new_session") or launched["kwargs"].get("creationflags"))

    def test_child_that_exits_immediately_is_reported_as_failure(self):
        class Child:
            def poll(self):
                return 2
        with patch.object(control.operator_monitor, "snapshot", return_value={"running": False}):
            with self.assertRaises(RuntimeError):
                control.start(self.data.config, popen=lambda *a, **k: Child(), wait=lambda _: None)


if __name__ == "__main__":
    unittest.main()
