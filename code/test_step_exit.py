"""Exit codes and per-group log lines must describe reality, not poison the batch."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import auto_scan as ascan
import observer
import web_collector as wc

GOOD = {"peer": "-1", "name": "群A", "status": "ok", "messages": 7, "duplicates": 21}
BAD = {"peer": "-2", "name": "群B", "status": "failed", "detail": "peer_mismatch header='x' peers=['-1']"}


class ExitCodeTests(unittest.TestCase):
    def test_observer_exit_zero_with_complete_result(self):
        self.assertEqual(observer.produced_exit({"jev": 3, "collector_failure_count": 2}), 0)

    def test_observer_exit_nonzero_without_result(self):
        self.assertEqual(observer.produced_exit({}), 1)

    def test_collector_partial_failure_exits_zero(self):
        self.assertEqual(wc.report_exit([GOOD, BAD]), 0)

    def test_collector_all_failed_exits_nonzero(self):
        self.assertEqual(wc.report_exit([BAD]), 1)

    def test_group_log_line_format(self):
        line = wc.group_log_line(GOOD)
        self.assertIn("group=-1", line)
        self.assertIn("status=ok", line)
        self.assertIn("new=7", line)
        self.assertIn("dup=21", line)
        bad = wc.group_log_line(BAD)
        self.assertIn("status=failed", bad)
        self.assertIn("reason=peer_mismatch", bad)


class SummaryTests(unittest.TestCase):
    def test_counts_from_outputs(self):
        tmp = Path(tempfile.mkdtemp())
        packet, verdicts = tmp / "p.jsonl", tmp / "v.jsonl"
        packet.write_text('{"a":1}\n{"b":2}\n')
        verdicts.write_text(json.dumps({"decision": "lead"}) + "\n" + json.dumps({"decision": "no"}) + "\n")
        collect_out = json.dumps({"groups": [dict(GOOD), dict(BAD)], "items": 7})
        jev_out = 'noise\n' + json.dumps({"messages": 7, "fresh": 5, "jev": 5})
        c = ascan.counts_from(collect_out, jev_out, packet, verdicts)
        self.assertEqual(c["collected"], 7)
        self.assertEqual(c["classified"], 5)
        self.assertEqual(c["candidates"], 2)
        self.assertEqual(c["leads"], 1)
        self.assertEqual(c["failed_groups"], ["-2"])

    def test_last_json_ignores_trailing_noise(self):
        self.assertEqual(ascan.last_json('x\n{"a": 1}\ndone')["a"], 1)
        self.assertEqual(ascan.last_json("no json here"), {})


if __name__ == "__main__":
    unittest.main()


class PushPolicyTests(unittest.TestCase):
    def test_heartbeat_groups_format(self):
        line = ascan.heartbeat_text("18:03", "3/9", 12, 5, 1, 0, 0, "18:20")
        self.assertIn("3 个群", line)
        self.assertIn("没有能接 CCMax 的新客户", line)

    def test_counts_ok_groups(self):
        tmp = Path(tempfile.mkdtemp()); pk, vd = tmp / "p", tmp / "v"
        pk.write_text(""); vd.write_text("")
        c = ascan.counts_from(json.dumps({"groups": [dict(GOOD), dict(BAD)]}), "{}", pk, vd)
        self.assertEqual((c["groups_ok"], c["collected"]), (1, 7))

    def test_uncertain_never_pushed(self):
        import command_entry as ce
        self.assertFalse(ce.is_pushable({"decision": "uncertain"}))
        self.assertFalse(ce.is_pushable({"decision": "no"}))
        self.assertTrue(ce.is_pushable({"decision": "lead"}))
        self.assertTrue(ce.is_pushable({}))


class FitAndGuardTests(unittest.TestCase):
    def test_lead_without_ccmax_fit_downgraded(self):
        import auto_review as ar
        fake = lambda p, k: {"choices": [{"message": {"content": '{"decision":"lead","ccmax_fit":"no","reason":"要官key","evidence":"收claude官key"}'}}]}
        res = ar.review("长期收claude官key", key="k", transport=fake)
        self.assertEqual(res["decision"], "uncertain")
        self.assertEqual(res["ccmax_fit"], "no")
        self.assertIn("CCMax 不适配", res["reason"])

    def test_fit_yes_keeps_lead(self):
        import auto_review as ar
        fake = lambda p, k: {"choices": [{"message": {"content": '{"decision":"lead","ccmax_fit":"yes","reason":"要额度可测","evidence":"Seeking stable"}'}}]}
        res = ar.review("Seeking stable, high-volume API", key="k", transport=fake)
        self.assertEqual((res["decision"], res["ccmax_fit"]), ("lead", "yes"))

    def test_code_style_message_blocked(self):
        import sqlite3, tempfile
        path = str(Path(tempfile.mkdtemp()) / "ob.sqlite3")
        con = sqlite3.connect(path)
        con.execute("CREATE TABLE private_notification_outbox (message_id TEXT, destination TEXT, scope TEXT,"
                    " payload TEXT, status TEXT, remote_id TEXT, error TEXT, created_at TEXT)")
        con.execute("INSERT INTO private_notification_outbox VALUES ('hb:1','@x','__cmd__','{\"a\":1}','pending',NULL,NULL,'')")
        con.execute("INSERT INTO private_notification_outbox VALUES ('hb:2','@x','__cmd__','刚扫完 3 个群。','pending',NULL,NULL,'')")
        con.commit(); con.close()
        self.assertEqual(ascan.guard_outbox(log=lambda m: None, outbox=path), 1)
        con = sqlite3.connect(path)
        self.assertEqual(con.execute("SELECT status FROM private_notification_outbox WHERE message_id='hb:2'").fetchone()[0], "pending")

    def test_heartbeat_text_is_plain(self):
        line = ascan.heartbeat_text("18:03", "3/9", 12, 5, 1, 0, 0, "18:20")
        self.assertFalse(ascan.looks_like_code(line))
        self.assertIn("没有能接 CCMax 的新客户", line)
