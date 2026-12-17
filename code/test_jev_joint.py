import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import jev_classify
import jev_joint
import observer
import web_runtime as wr
from telegram_store import TelegramStore
from upstream_pipeline import UpstreamPipeline


def source(mid=1, **changes):
    return dict({'group_peer':'g', 'sender_peer':'88', 'message_id':str(mid), 'sender':'s',
                 'time':str(int(time.time())), 'text':'稳定供应 CCmax 中转，现签'}, **changes)


def response():
    return {'answers': {'lead_type':{'choice':'mixed'}, 'product_need':{'choice':'ccmax'},
            'fit':{'choice':'compatible'}, 'purchase_intent_score':{'noul':.5},
            'upstream_intent_score':{'noul':.91}, 'relevance':{'noul':.98}},
            'usage':{'input_tokens':12,'output_tokens':5}}


class JointTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cfg = wr.Config(Path(tmp.name), Path(tmp.name)/'groups.json')
        self.store = TelegramStore(self.cfg.database)
        self.addCleanup(self.store.close)
        self.up = UpstreamPipeline(self.cfg.database, self.cfg.outbox)
        self.addCleanup(self.up.close)
        self.db = self.store.conn
        self.joint = jev_joint.JointScreen(self.cfg.database, 'default')
        self.runtime = wr.WebRuntime(self.cfg, collector=lambda _: ([], []))
        self.runtime._upstream_thread = object()

    def test_real_request_schema_and_both_scores(self):
        with patch.object(jev_classify, '_send', return_value=response()) as send:
            jev_classify.classify_both('test', 'custom')
        body = send.call_args.args[0]
        self.assertEqual(body['state']['target_profile'], 'custom')
        self.assertEqual(body['questions'], {**jev_classify._buyer_body('x','y')['questions'],
                                            **jev_classify._supplier_body('x','y')['questions']})

    def test_concurrent_lanes_restart_and_short_ad_changes(self):
        rows = [source(), source(2,group_peer='b'), source(3,text=source()['text']+' 0.65'),
                source(4,sender_peer='91'),source(5,context=['求购？'])]
        self.store.insert_messages(rows)
        def ask(lane):
            return self.joint.classify(rows[0], lane, None)
        with patch.object(jev_classify,'classify_both',return_value=response()) as send:
            with ThreadPoolExecutor(max_workers=2) as pool:
                a,b = pool.map(ask,['downstream','upstream'])
            self.assertEqual(a['answers']['purchase_intent_score']['noul'],.5)
            self.assertNotIn('upstream_intent_score',a['answers'])
            self.assertEqual(b['answers']['upstream_intent_score'],.91)
            self.assertNotEqual(a['joint_cached'], b['joint_cached'])
            restarted = jev_joint.JointScreen(self.cfg.database,'default')
            self.assertTrue(restarted.classify(rows[1],'upstream',None)['joint_cached'])
            for row in rows[2:4]:
                self.assertFalse(restarted.classify(row,'upstream',None)['joint_cached'])
            self.assertIsNone(restarted.classify(rows[4],'upstream',None))
            self.assertIsNone(restarted.classify(rows[0],'downstream',{'elsewhere'}))
            self.assertEqual(send.call_count,3)
        self.assertEqual(self.db.execute('SELECT sum(input_tokens) FROM jev_usage_requests').fetchone()[0],36)
        self.assertEqual([tuple(r) for r in self.db.execute(
            'SELECT group_peer,lane,count(*) FROM jev_usage_sources GROUP BY group_peer,lane')], [('g','both',3)])

    def test_runtime_buyer_first_keeps_each_review_and_source(self):
        self.store.insert_messages([source(), source(2,group_peer='b')])
        with patch.object(jev_classify,'classify_both',return_value=response()) as send, \
             patch.object(jev_classify,'classify_upstream',side_effect=AssertionError), \
             patch.object(self.runtime,'review_pending',return_value={}), \
             patch.object(self.runtime.adapter, 'review_upstream', create=True,return_value={
                 'decision':'supplier','relation':'direct','reason':'供货','evidence':'稳定供应 CCmax 中转'}) as review:
            self.assertEqual(self.runtime.scan()['jev_errors'],0)
            result = self.runtime.process_upstream_batch()
            self.assertEqual((result['reviewed'],result['jev_reused'],review.call_count),(2,2,2))
            self.assertEqual(send.call_count,1)
            self.assertEqual(self.db.execute('SELECT count(*) FROM jev_usage_requests').fetchone()[0],1)
            self.assertEqual(self.db.execute('SELECT count(*) FROM jev_results').fetchone()[0],2)

    def test_supplier_first_missing_buyer_score_only_retries_buyer(self):
        self.store.insert_messages([source()])
        partial=response()
        del partial['answers']['purchase_intent_score']
        with patch.object(jev_classify,'classify_both',return_value=partial) as joint, \
             patch.object(jev_classify,'classify_public',return_value=response()) as buyer, \
             patch.object(self.runtime,'review_pending',return_value={}):
            self.runtime.process_upstream_batch()
            self.assertEqual(self.runtime.scan()['jev_errors'],0)
            self.assertEqual((joint.call_count,buyer.call_count),(1,1))
            self.assertEqual(self.db.execute('SELECT score FROM upstream_review_queue').fetchone()[0],.91)

    def test_no_supply_score_never_reuses_relevance(self):
        self.store.insert_messages([source()])
        partial=response()
        del partial['answers']['upstream_intent_score']
        with patch.object(jev_classify,'classify_both',return_value=partial) as joint, \
             patch.object(jev_classify,'classify_upstream',return_value=.1) as supplier, \
             patch.object(jev_classify,'classify_public',side_effect=AssertionError), \
             patch.object(self.runtime,'review_pending',return_value={}):
            self.runtime.process_upstream_batch()
            out=self.runtime.scan()
            self.assertEqual((joint.call_count,supplier.call_count,out['jev_reused'],out['jev_errors']),(1,1,1,0))
            self.assertEqual(self.db.execute('SELECT score FROM upstream_review_queue').fetchone()[0],.1)

    def test_mixed_batch_accounts_for_each_request_independently(self):
        rows = [source(i, text=f'第{i}条') for i in range(3)]
        def joint(item):
            number = item['message_id']
            if number != '1':
                return dict(response(), joint_cached=number == '2', joint_key='dual-' + number)
        with patch.object(jev_classify, 'classify_public', return_value=response()):
            out = observer.run_jev(rows, joint=joint)
        self.assertEqual([r['usage_owner'] for r in out], [True, True, False])
        self.assertEqual([r['cache_key'] for r in out], ['dual-0', observer.cache_key(rows[1],
                         jev_classify.os.getenv('TYPESAFE_MODEL', 'jev-latest')), 'dual-2'])

    def test_imported_days_and_context_are_separate_in_both_queues(self):
        rows = [source(), source(2, time=str(int(time.time()) - 86400)),
                source(3, context=['询价']), source(4, mentions=['someone'])]
        self.store.insert_messages(rows)
        batch = self.store.pending_batch(10)
        self.assertEqual(len({observer.cache_key(row,'m') for row in batch}), 4)
        with patch.object(jev_classify, 'classify_both', return_value=response()) as send:
            for row in rows[:2]:
                self.assertFalse(self.joint.classify(row,'upstream',None)['joint_cached'])
            self.assertEqual(send.call_count, 2)
        with patch.object(jev_classify, 'classify_upstream', return_value=.1) as ask:
            self.up.process_batch(self.up.pull_shared_messages(),classify=ask,review=self.fail)
            self.assertEqual(ask.call_count, 4)

    def test_short_technical_comment_does_not_count_as_trade_offer(self):
        item = source(text='普通中转现签会影响速度吗', screen_day='2026-12-16')
        self.assertNotEqual(observer.cache_key(item, 'm'), observer.cache_key(dict(item, message_id='2'), 'm'))

    def test_single_lane_and_error_recovery(self):
        self.store.insert_messages([source()])
        self.runtime._set_pipeline_enabled('upstream_enabled', False)
        with patch.object(jev_classify,'classify_both',side_effect=RuntimeError) as joint, \
             patch.object(jev_classify,'classify_public',return_value=response()), \
             patch.object(self.runtime,'review_pending',return_value={}):
            self.runtime.scan()
            joint.assert_not_called()
            self.runtime._set_pipeline_enabled('upstream_enabled', True)
            self.store.insert_messages([source(2,text='求购 CCmax')])
            self.assertEqual(self.runtime.scan()['jev_errors'],1)
            self.assertEqual(self.db.execute("SELECT count(*) FROM jev_cache WHERE cache_key LIKE 'dual-%'").fetchone()[0],0)
            self.assertEqual(self.db.execute('SELECT count(*) FROM messages WHERE processed=0').fetchone()[0],1)
