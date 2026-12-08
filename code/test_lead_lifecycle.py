from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from lead_lifecycle import LeadLifecycle


class LeadLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "observation.sqlite3"
        conn = sqlite3.connect(self.db)
        try:
            conn.executescript("""
            CREATE TABLE groups(group_peer TEXT PRIMARY KEY,group_name TEXT,last_message_id TEXT);
            CREATE TABLE messages(group_peer TEXT,message_id TEXT,sender_peer TEXT,sender TEXT,
                message_time TEXT,text TEXT,mentions_json TEXT,context_json TEXT,source_file TEXT,
                processed INTEGER DEFAULT 1,retry_count INTEGER DEFAULT 0,next_attempt_at TEXT DEFAULT CURRENT_TIMESTAMP,
                last_error TEXT DEFAULT '',dead_letter INTEGER DEFAULT 0,collected_at TEXT DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY(group_peer,message_id,sender_peer));
            CREATE TABLE jev_results(group_peer TEXT,message_id TEXT,sender_peer TEXT,answers_json TEXT);
            CREATE TABLE review_queue(group_peer TEXT,message_id TEXT,sender_peer TEXT,purchase_intent_score REAL,
                payload_json TEXT,status TEXT,attempts INTEGER DEFAULT 1,last_error TEXT DEFAULT '',
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY(group_peer,message_id,sender_peer));
            CREATE TABLE llm_reviews(group_peer TEXT,message_id TEXT,sender_peer TEXT,purchase_intent_score REAL,
                decision TEXT,ccmax_fit TEXT,reason TEXT,evidence TEXT,reviewer TEXT,reviewed_at TEXT);
            CREATE TABLE sender_posts(group_peer TEXT,message_id TEXT,sender_peer TEXT,text TEXT,message_time TEXT,
                PRIMARY KEY(group_peer,message_id,sender_peer));
            CREATE TABLE observer_outbox(group_peer TEXT,message_id TEXT,sender_peer TEXT,result_json TEXT,recommended INTEGER,
                PRIMARY KEY(group_peer,message_id,sender_peer));
            INSERT INTO groups VALUES('g1','群一','999');
            """)
        finally:
            conn.close()
        self.lifecycle = LeadLifecycle(self.db)

    def tearDown(self):
        self.lifecycle.close()
        self.tmp.cleanup()

    @staticmethod
    def answers(*, kind="buyer", signal="explicit", fit="compatible", score=0.8, product="ccmax"):
        return json.dumps({"lead_type":{"choice":kind},"buyer_signal":{"choice":signal},
                           "fit":{"choice":fit},"purchase_intent_score":{"noul":score},
                           "product_need":{"choice":product}})

    def add_review(self, *, group="g1", mid="1", peer="42", when="2026-12-01T00:00:00+00:00",
                   text="明确求购 CCmax 中转，有供应商吗", decision="lead", ccmax_fit="yes",
                   evidence="求购 CCmax 中转", answers=None, collected="2026-12-01 00:01:00"):
        payload = {"group_peer":group,"message_id":mid,"sender_peer":peer,"text":text,
                   "context_before":["旧上下文"],"context_after":["新上下文"]}
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("INSERT OR IGNORE INTO groups(group_peer,group_name,last_message_id) VALUES(?,?,?)", (group,"群标题",mid))
            conn.execute("INSERT INTO messages(group_peer,message_id,sender_peer,sender,message_time,text,mentions_json,context_json,processed,collected_at) VALUES(?,?,?,?,? ,?,'[]','[]',1,?)",
                         (group,mid,peer,"求购者",when,text,collected))
            conn.execute("INSERT INTO jev_results VALUES(?,?,?,?)",(group,mid,peer,answers or self.answers()))
            conn.execute("INSERT INTO review_queue(group_peer,message_id,sender_peer,purchase_intent_score,payload_json,status) VALUES(?,?,?,?,?,'completed')",
                         (group,mid,peer,0.8,json.dumps(payload,ensure_ascii=False)))
            conn.execute("INSERT INTO llm_reviews VALUES(?,?,?,?,?,?,?,?,?,?)",
                         (group,mid,peer,0.8,decision,ccmax_fit,"有明确采购证据",evidence,"fake","2026-12-01T00:02:00+00:00"))
            conn.execute("INSERT INTO sender_posts VALUES(?,?,?,?,?)",(group,mid,peer,text,when))
            conn.execute("INSERT INTO observer_outbox VALUES(?,?,?,?,?)",(group,mid,peer,json.dumps({"text":text}),1))

    def test_strict_confirmation_is_source_backed_reportable_and_acknowledged_once(self):
        self.add_review()
        self.assertEqual(self.lifecycle.sync_completed(now="2026-12-01T01:00:00Z"),
                         {"confirmed":1,"uncertain":0,"ignored":0})
        self.assertEqual(self.lifecycle.sync_completed(now="2026-12-01T01:01:00Z"),
                         {"confirmed":0,"uncertain":0,"ignored":0})
        first = self.lifecycle.reportable()
        self.assertEqual(len(first),1)
        self.assertEqual(first[0]["sender_peer"],"42")
        self.assertEqual(first[0]["text"],"明确求购 CCmax 中转，有供应商吗")
        self.assertEqual(self.lifecycle.mark_reported(["42"],now="2026-12-01T02:00:00Z"),1)
        self.assertEqual(self.lifecycle.mark_reported(["42"],now="2026-12-01T03:00:00Z"),0)
        self.assertEqual(self.lifecycle.reportable(),[])
        self.assertEqual(len(self.lifecycle.reportable(only_new=False)),1)

    def test_expired_unknown_sender_profile_drops_excerpt(self):
        self.add_review(peer="", decision="uncertain")
        self.lifecycle.sync_completed(now="2026-12-02T00:00:00Z")
        self.lifecycle.purge_expired(now="2026-12-09T00:00:00Z")
        rows = self.lifecycle.pending_confirmations(now="2026-12-09T00:00:00Z")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["text"], "")
        self.assertTrue(rows[0]["source_expired"])

    def test_same_sender_across_groups_refreshes_one_identity_and_uncertainty_never_downgrades(self):
        self.add_review()
        self.lifecycle.sync_completed(now="2026-12-01T01:00:00Z")
        self.add_review(group="g2",mid="2",when="2026-12-02T00:00:00Z",decision="uncertain",
                        ccmax_fit="unclear",evidence="求购 CCmax 中转",text="也许想试用 CCmax")
        result=self.lifecycle.sync_completed(now="2026-12-02T01:00:00Z")
        self.assertEqual(result["uncertain"],0)
        rows=self.lifecycle.confirmed()
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]["group_peer"],"g1")
        self.assertEqual(rows[0]["sender_peer"],"42")

    def test_older_confirmation_promotes_newer_uncertain_snapshot(self):
        self.add_review(mid="20",when="2026-12-03T00:00:00Z",decision="uncertain",
                        ccmax_fit="unclear",evidence="可能会用 CCmax",text="近期可能会用 CCmax")
        self.lifecycle.sync_completed(now="2026-12-03T01:00:00Z")
        self.add_review(mid="10",when="2026-12-01T00:00:00Z",decision="lead",
                        ccmax_fit="yes",evidence="求购 CCmax 中转",text="明确求购 CCmax 中转")
        self.lifecycle.sync_completed(now="2026-12-03T02:00:00Z")
        profile=self.lifecycle.confirmed()[0]
        self.assertEqual(profile["message_id"],"10")
        self.assertEqual(profile["decision"],"lead")
        self.assertEqual(profile["evidence"],"求购 CCmax 中转")
        self.assertIsNone(self.lifecycle.db.execute("SELECT observation_expires_at FROM lead_profiles WHERE profile_key='sender:42:r0'").fetchone()[0])

    def test_older_uncertain_review_does_not_change_observation_deadline(self):
        self.add_review(mid="30",when="2026-12-03T00:00:00Z",decision="uncertain",
                        ccmax_fit="unclear",evidence="可能会用",text="近期可能会用")
        self.lifecycle.sync_completed(now="2026-12-03T01:00:00Z")
        original=self.lifecycle.pending_confirmations()[0]["observation_expires_at"]
        self.add_review(mid="29",when="2026-12-01T00:00:00Z",decision="uncertain",
                        ccmax_fit="unclear",evidence="可能会用",text="之前可能会用")
        self.lifecycle.sync_completed(now="2026-12-03T02:00:00Z")
        self.assertEqual(self.lifecycle.pending_confirmations()[0]["observation_expires_at"],original)

    def test_uncertain_observation_expires_but_is_retained_for_manual_lookup(self):
        self.add_review(decision="uncertain",ccmax_fit="unclear",evidence="可能会用",text="可能会用")
        self.lifecycle.sync_completed(now="2026-12-01T01:00:00Z")
        active=self.lifecycle.pending_confirmations(now="2026-12-07T00:00:00Z")
        expired=self.lifecycle.pending_confirmations(now="2026-12-08T00:00:00Z")
        self.assertFalse(active[0]["observation_expired"])
        self.assertTrue(expired[0]["observation_expired"])
        self.assertEqual(self.lifecycle.pending_confirmations(now="2026-12-08T00:00:00Z",include_expired=False),[])
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("UPDATE llm_reviews SET reviewed_at='2026-12-08T01:00:00Z' WHERE message_id='1'")
        self.lifecycle.sync_completed(now="2026-12-08T01:01:00Z")
        still_expired=self.lifecycle.pending_confirmations(now="2026-12-08T01:01:00Z")
        self.assertEqual(still_expired[0]["observation_expires_at"],"2026-12-08T00:00:00+00:00")

    def test_unknown_sender_is_message_scoped_pending_only(self):
        self.add_review(peer="",decision="uncertain",ccmax_fit="unclear",evidence="可能会用",text="可能会用")
        self.lifecycle.sync_completed(now="2026-12-01T01:00:00Z")
        self.assertEqual(self.lifecycle.confirmed(),[])
        pending=self.lifecycle.pending_confirmations(now="2026-12-01T02:00:00Z")
        self.assertTrue(pending[0]["profile_key"].startswith("message:g1:1:"))

    def test_identity_requires_all_explicit_jev_gates_and_literal_evidence(self):
        self.add_review(mid="seller",peer="51",answers=self.answers(kind="seller"))
        self.add_review(mid="implicit",peer="52",answers=self.answers(signal="implicit"))
        self.add_review(mid="partial",peer="53",answers=self.answers(fit="partial"))
        self.add_review(mid="invented",peer="54",evidence="不存在的原文")
        result=self.lifecycle.sync_completed(now="2026-12-01T01:00:00Z")
        self.assertEqual(result["confirmed"],0)
        self.assertEqual(result["uncertain"],3)
        self.assertEqual(result["ignored"],1)
        self.assertEqual(self.lifecycle.reportable(),[])

    def test_custom_rule_revision_keeps_history_but_is_separate_from_default_report(self):
        answers=json.loads(self.answers(kind="seller",signal="none",fit="unknown"))
        answers["_operator_rule_revision"]=1
        self.add_review(mid="custom",peer="70",answers=json.dumps(answers))
        self.lifecycle.sync_completed(now="2026-12-01T01:00:00Z")
        self.assertEqual(self.lifecycle.reportable(),[])
        custom=self.lifecycle.reportable(rule_revision=1)
        self.assertEqual([row["sender_peer"] for row in custom],["70"])
        self.assertEqual(self.lifecycle.confirmed(rule_revision=None)[0]["rule_revision"],1)

    def test_rule_revisions_have_independent_profiles_and_report_receipt_is_sender_wide(self):
        self.add_review(peer="72")
        self.lifecycle.sync_completed(now="2026-12-01T01:00:00Z")
        answers=json.loads(self.answers(kind="seller",signal="none",fit="unknown"))
        answers["_operator_rule_revision"]=1
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("UPDATE jev_results SET answers_json=? WHERE message_id='1'",(json.dumps(answers),))
            conn.execute("UPDATE llm_reviews SET decision='uncertain',ccmax_fit='unclear' WHERE message_id='1'")
        self.lifecycle.sync_completed(now="2026-12-01T02:00:00Z")
        self.assertEqual(len(self.lifecycle.confirmed()),1)
        self.assertEqual(len(self.lifecycle.pending_confirmations(rule_revision=1)),1)
        self.assertEqual(self.lifecycle.mark_reported(["72"],now="2026-12-01T03:00:00Z"),1)
        self.assertEqual(self.lifecycle.reportable(rule_revision=1),[])

    def test_replay_after_evidence_pruning_does_not_inflate_count(self):
        for index in range(1, 52):
            self.add_review(mid=str(index), peer="88")
        self.lifecycle.sync_completed(now="2026-12-02T00:00:00Z")
        self.assertEqual(self.lifecycle.confirmed()[0]["evidence_count"],51)
        self.assertEqual(self.lifecycle.db.execute("SELECT COUNT(*) FROM lead_evidence WHERE profile_key='sender:88:r0'").fetchone()[0],50)
        self.lifecycle.sync_completed(now="2026-12-03T00:00:00Z")
        self.assertEqual(self.lifecycle.confirmed()[0]["evidence_count"],51)

    def test_context_is_sender_and_group_scoped(self):
        self.add_review(mid="10",when="2026-12-01T00:10:00Z")
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.executemany("INSERT INTO messages(group_peer,message_id,sender_peer,sender,message_time,text,mentions_json,context_json,processed) VALUES(?,?,?,?,?,?,'[]','[]',1)",[
                ("g1","11","42","同一人","2026-12-01T00:11:00Z","同群后续"),
                ("g2","12","42","同一人","2026-12-01T00:12:00Z","其他群"),
                ("g1","13","99","其他人","2026-12-01T00:13:00Z","群里其他人"),
            ])
        context=self.lifecycle.observed_sender_context("42","g1","10")
        self.assertEqual([item["text"] for item in context],["同群后续"])
        self.assertEqual(self.lifecycle.observed_sender_context("unknown","g1","10"),[])

    def test_purge_scrubs_raw_copies_preserves_pending_work_and_group_cursor(self):
        self.add_review(mid="old",collected="2026-11-01 00:00:00")
        self.lifecycle.sync_completed(now="2026-11-01T00:03:00Z")
        self.add_review(mid="newer",peer="43",when="2026-11-02T00:00:00Z",collected="2026-11-09 00:00:00")
        with closing(sqlite3.connect(self.db)) as conn, conn:
            payload=json.loads(conn.execute("SELECT payload_json FROM review_queue WHERE message_id='newer'").fetchone()[0])
            payload["context_before"]=["明确求购 CCmax 中转，有供应商吗","保留的新上下文"]
            conn.execute("UPDATE review_queue SET payload_json=? WHERE message_id='newer'",(json.dumps(payload,ensure_ascii=False),))
        self.add_review(mid="pending",peer="55",collected="2026-11-01 00:00:00")
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("UPDATE review_queue SET status='pending' WHERE message_id='pending'")
            conn.execute("UPDATE messages SET processed=0 WHERE message_id='pending'")
        result=self.lifecycle.purge_expired(now="2026-11-10T00:00:00Z")
        self.assertEqual(result["messages"],1)
        with closing(sqlite3.connect(self.db)) as conn:
            rows=conn.execute("SELECT message_id FROM messages ORDER BY message_id").fetchall()
            self.assertEqual(rows,[("newer",),("pending",)])
            self.assertEqual(conn.execute("SELECT last_message_id FROM groups WHERE group_peer='g1'").fetchone()[0],"999")
            payload=json.loads(conn.execute("SELECT payload_json FROM review_queue WHERE message_id='old'").fetchone()[0])
            self.assertTrue(payload["source_expired"])
            self.assertEqual(payload["text"],"")
            newer=json.loads(conn.execute("SELECT payload_json FROM review_queue WHERE message_id='newer'").fetchone()[0])
            self.assertEqual(newer["context_before"],["保留的新上下文"])
            self.assertEqual(conn.execute("SELECT result_json,recommended FROM observer_outbox WHERE message_id='old'").fetchone(),("{}",0))
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM sender_posts WHERE message_id='old'").fetchone()[0],0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM lead_profiles WHERE profile_key='sender:42:r0'").fetchone()[0],1)
            self.assertEqual(conn.execute("SELECT excerpt FROM lead_profiles WHERE profile_key='sender:42:r0'").fetchone()[0],"")
            self.assertEqual(conn.execute("SELECT excerpt FROM lead_evidence WHERE group_peer='g1' AND message_id='old' AND sender_peer='42'").fetchone()[0],"")
        self.assertTrue(self.lifecycle.confirmed()[0]["source_expired"])


if __name__ == "__main__":
    unittest.main()
