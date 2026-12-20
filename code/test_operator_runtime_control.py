import unittest
from unittest.mock import patch

import operator_runtime_control as control
import test_operator_list as fixtures


class RuntimeControlTests(unittest.TestCase):
    def setUp(self):
        self.data = fixtures.OperatorListTests()
        self.addCleanup(self.data.doCleanups)
        self.data.setUp()
        product_root = self.data.config.data.parent
        gotd = product_root / "gotd-cli"
        gotd.mkdir(parents=True, exist_ok=True)
        self.data.config.groups = gotd / "groups.json"
        self.data.config.groups.write_text('{"groups": []}', encoding="utf-8")
        (gotd / "gotd.cli.yaml").write_text("config: test\n", encoding="utf-8")
        (gotd / "tg.exe").write_bytes(b"fake executable")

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
        delays = []
        with patch.object(control.operator_monitor, "snapshot", return_value={"running": False}):
            code, result = control.start(self.data.config, popen=popen, wait=delays.append)
        self.assertEqual(code, 202)
        self.assertTrue(result["started"])
        args = launched["args"]
        self.assertEqual(args[1], str(control._RUNTIME))
        self.assertEqual(args[2], "run")
        self.assertIn(str(self.data.config.data), args)
        self.assertIn(str(self.data.config.groups), args)
        self.assertIsNot(launched["kwargs"].get("shell"), True)
        self.assertTrue(launched["kwargs"].get("start_new_session") or launched["kwargs"].get("creationflags"))
        self.assertEqual(delays, [0.15])

    def test_child_that_exits_immediately_reports_diagnostic_without_secrets(self):
        class Child:
            def poll(self):
                return 2

        def popen(_args, **kwargs):
            kwargs["stdout"].write("runtime error: missing local configuration: MODEL_REVIEW_API_KEY\n")
            kwargs["stdout"].write("Authorization: Bearer sk-supersecret123\n")
            return Child()

        with patch.object(control.operator_monitor, "snapshot", return_value={"running": False}):
            with self.assertRaises(RuntimeError) as caught:
                control.start(self.data.config, popen=popen, wait=lambda _: None)
        self.assertIn("MODEL_REVIEW_API_KEY", str(caught.exception))
        self.assertNotIn("sk-supersecret123", str(caught.exception))
        self.assertTrue((self.data.config.data / "web-runtime-startup.log").is_file())

    @staticmethod
    def fake_registry(values):
        from unittest.mock import MagicMock
        registry = MagicMock()
        def lookup(_key, name):
            if name not in values:
                raise FileNotFoundError(name)
            return values[name], registry.REG_SZ
        registry.QueryValueEx.side_effect = lookup
        return registry

    @unittest.skipUnless(control.os.name == 'nt', 'Windows user environment')
    def test_start_reads_rotated_key_even_when_panel_inherited_old_value(self):
        registry = self.fake_registry({'TYPESAFE_API_KEY': 'new-test-value'})
        with patch.dict('sys.modules', {'winreg': registry}), \
             patch.dict(control.os.environ, {'TYPESAFE_API_KEY': 'old-test-value'}), \
             patch.object(control.web_runtime, 'load_runtime_secrets', return_value={}):
            child = control._runtime_environment({}, self.data.config.data.parent)
            self.assertEqual(child['TYPESAFE_API_KEY'], 'new-test-value')
            self.assertEqual(control.os.environ['TYPESAFE_API_KEY'], 'old-test-value')

    def test_child_inherits_current_user_environment(self):
        class Child:
            def poll(self):
                return None

        launched = {}
        with patch.dict(control.os.environ, {"MODEL_REVIEW_API_KEY": "test-secret"}, clear=False), \
             patch.dict('sys.modules', {'winreg': self.fake_registry({'MODEL_REVIEW_API_KEY': 'test-secret'})}), \
             patch.object(control.web_runtime, 'load_runtime_secrets', return_value={}):
            def popen(_args, **kwargs):
                launched.update(kwargs)
                return Child()
            with patch.object(control.operator_monitor, "snapshot", return_value={"running": False}):
                control.start(self.data.config, popen=popen, wait=lambda _: None)
        self.assertEqual(launched["env"]["MODEL_REVIEW_API_KEY"], "test-secret")
        self.assertEqual(launched["env"]["DSHTARGETBOT_HOME"], str(self.data.config.data.parent.resolve()))


    def test_mode_switch_persists_independent_lanes(self):
        self.assertEqual(control.set_mode(self.data.config, "upstream"),
                         {"upstream_enabled": True, "downstream_enabled": False})
        self.assertEqual(control.set_mode(self.data.config, "downstream"),
                         {"upstream_enabled": False, "downstream_enabled": True})
        self.assertEqual(control.set_mode(self.data.config, "both"),
                         {"upstream_enabled": True, "downstream_enabled": True})
        with self.assertRaises(ValueError):
            control.set_mode(self.data.config, "neither")

    def test_stop_only_requests_shutdown_when_runtime_is_alive(self):
        with patch.object(control.operator_monitor, "snapshot", return_value={"running": False}):
            code, result = control.stop(self.data.config)
        self.assertEqual(code, 200)
        self.assertFalse(result["stopping"])
        self.assertFalse(self.data.config.stop.exists())
        with patch.object(control.operator_monitor, "snapshot", return_value={"running": True}):
            code, result = control.stop(self.data.config)
        self.assertEqual(code, 202)
        self.assertTrue(result["stopping"])
        self.assertTrue(self.data.config.stop.exists())


if __name__ == "__main__":
    unittest.main()
