"""Offline checks for local screening across both production lanes."""
import tempfile
from datetime import datetime, timedelta, timezone
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import jev_classify
import jev_prefilter as pf
import observer
import queue_prefilter as queue
import web_runtime as wr
from telegram_store import TelegramStore, open_store
from upstream_pipeline import UpstreamPipeline


AD = '稳定提供 CCmax 中转，现签、自营号池，支持先用后付，单模型 3000 RPM'


def msg(mid, text=AD, **fields):
    return dict({'group_peer': 'g', 'sender_peer': '88', 'message_id': str(mid),
                 'sender': 'seller', 'text': text, 'time': datetime.now(timezone.utc).isoformat()}, **fields)


class PrefilterTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cfg = wr.Config(self.root, self.root / 'groups.json')
        self.store = TelegramStore(self.cfg.database)
        self.addCleanup(self.store.close)
        self.up = UpstreamPipeline(self.cfg.database, self.cfg.outbox)
        self.addCleanup(self.up.close)

    def test_pressure_rule_keeps_short_and_contextual_buyer_or_supplier_signals(self):
        def pressure_skip(*args):
            return pf.skip_reason(*args, pressure=True)
        long_generic = '今天晚些时候大家有空可以一起去看一下那个视频，之后再群里聊聊。' * 3
        self.assertGreater(len(long_generic), 50)
        self.assertTrue(pressure_skip(long_generic))
        self.assertFalse(pressure_skip('多少钱？'))
        self.assertFalse(pressure_skip('想采购 CCmax 中转，麻烦发价格和并发信息。' * 2))
        self.assertFalse(pressure_skip(long_generic, ['上面有人问 CCmax 中转的价格']))
        self.assertFalse(pressure_skip(long_generic, [{'text': '提供 CCmax 中转，现签'}]))
        token_interest = 'Looking to buy AI tokens or credits for usage. ' + 'Need stable access for regular work. ' * 3
        self.assertGreater(len(token_interest), 50)
        self.assertFalse(pressure_skip(token_interest))
        obfuscated_offer = '源头 Ai 现\u200b货批\u200b发，提供 Deep\u200bSeek / Kimi 模型资源。' + long_generic
        self.assertFalse(pressure_skip(obfuscated_offer))
        model_offer = 'DeepSeek V4 and Kimi access are available for testing. ' + long_generic
        self.assertFalse(pressure_skip(model_offer))

    def test_game_counts_do_not_turn_into_quotes(self):
        for text in ('[玩家] 登船（2/4）。', '记下了（1/3 人已出招）。',
                     '[玩家] 的储物袋\n法宝/丹药/杂物：- 合气丹 x 1',
                     '🧧 恭喜 玩家 抢到 1.2 LDC！\n✅ 已自动分发到论坛账户'):
            self.assertEqual(pf.skip_reason(text), 'game')
            self.assertIsNone(pf.skip_reason(text, ['求 CCmax 中转'], pressure=True))
        for text in ('0.65/刀', '记下了（1/3 人已出招）。另提供 Claude 中转', '登船（2/4）。怎么卖？'):
            self.assertIsNone(pf.skip_reason(text, pressure=True))

    def test_garbage_and_short_trades(self):
        for text in ('.每日任务', '【鱼篓】 鱼竿：青竹钓竿', '你已闭关修炼', '抱拳表态【守信平分】',
                     '已处理第2次广告消息，已删除并永久禁言', '全.新.未.拆.封手.机.现.货.供.应'):
            self.assertIn(pf.skip_reason(text), ('game', 'bot_or_spam'), text)
        for text in ('收', '出', '？', '0.65', '有吗', '可以接吗', 'dm', '+1', 'Need stable credits',
                     '水果机现货，还供C C m a x', '修炼完了，有 Claude 现签吗', '我要买中转', '报价多少'):
            self.assertIsNone(pf.skip_reason(text, pressure=True), text)
        self.assertIsNone(pf.skip_reason('今晚谁打球'))
        self.assertEqual(pf.skip_reason('今晚谁打球', pressure=True), 'no_signal')
        self.assertIsNone(pf.skip_reason('昨天那个', [{'text':'有现签吗'}], pressure=True))

    def test_manual_strict_is_per_group_on_both_lanes_without_pressure(self):
        rows = [msg(1, '今晚谁打球', group_peer='@LOW'), msg(2,'今晚谁打球'),
                msg(3, '有人长期供应 CCmax 吗？', group_peer='@LOW'),
                msg(4, '昨天那个', group_peer='@LOW', context=['有现签吗'])]
        self.store.insert_messages(rows)
        queue.sweep(self.store.conn, strict_peers={'low'})
        self.up.process_batch(rows, classify=self.fail, review=self.fail, limit=0, strict_peers={'low'})
        for table in ('messages', 'upstream_review_queue'):
            results = self.store.conn.execute(f'SELECT local_screen FROM {table} ORDER BY message_id')
            self.assertEqual([r[0] for r in results], [queue.SKIPPED, queue.READY, queue.READY, queue.READY])

    def test_pressure_rule_applies_to_new_unchecked_rows_in_both_lanes(self):
        long_generic = '今天晚些时候大家有空可以一起去看一下那个视频，之后再群里聊聊。' * 3
        downstream = [msg(0, long_generic), msg(1, long_generic), msg(2, '多少钱？'),
                      msg(3, long_generic, context=['有人问 CCmax 中转价格'])]
        self.store.insert_messages(downstream)
        # Rows already allowed through local screening must not be retroactively skipped.
        self.store.conn.execute("UPDATE messages SET local_screen=? WHERE message_id='0'", (queue.READY,))
        self.store.conn.commit()
        with patch.object(pf, 'PRESSURE_HIGH_WATER', 1):
            scope, params = queue.downstream_scope(['g'])
            self.assertEqual(queue.sweep(self.store.conn, scope=scope, params=params), 1)
        self.assertEqual([tuple(r) for r in self.store.conn.execute(
            'SELECT message_id,local_screen FROM messages ORDER BY message_id')],
            [('0', queue.READY), ('1', queue.SKIPPED), ('2', queue.READY), ('3', queue.READY)])

        upstream = [msg(11, long_generic), msg(12, '有 CCmax 中转吗？'),
                    msg(13, long_generic, context_before=['稳定提供 CCmax 中转'])]
        with patch.object(pf, 'PRESSURE_HIGH_WATER', 1):
            self.up.process_batch(upstream, classify=self.fail, review=self.fail, limit=0)
        self.assertEqual([tuple(r) for r in self.up.db.execute(
            'SELECT message_id,status,local_screen FROM upstream_review_queue ORDER BY message_id')],
            [('11', 'screened', queue.SKIPPED), ('12', 'pending', queue.READY),
             ('13', 'pending', queue.READY)])
        # Below the real threshold, the same long text remains eligible for JEV.
        self.store.insert_messages([msg(4, long_generic)])
        scope, params = queue.downstream_scope(['g'])
        self.assertEqual(queue.sweep(self.store.conn, scope=scope, params=params), 0)
        self.assertEqual(self.store.conn.execute(
            "SELECT local_screen FROM messages WHERE message_id='4'").fetchone()[0], queue.READY)
        self.up.process_batch([msg(14, long_generic)], classify=self.fail, review=self.fail, limit=0)
        self.assertEqual(tuple(self.up.db.execute(
            "SELECT status,local_screen FROM upstream_review_queue WHERE message_id='14'").fetchone()),
            ('pending', queue.READY))

    def test_offline_replay_preview_and_backup(self):
        import recheck_backlog
        import sqlite3
        from contextlib import closing
        self.store.insert_messages([msg(1, '.每日任务'), msg(2, AD)])
        self.store.conn.execute('UPDATE messages SET local_screen=1')
        self.store.conn.commit()
        self.up.process_batch([msg(3, AD)], classify=self.fail, review=self.fail, limit=0)
        self.up.db.execute("UPDATE upstream_review_queue SET payload_json=json_set(payload_json,'$.text','.每日任务')")
        self.up.db.commit()
        preview = recheck_backlog.replay(self.root)
        self.assertEqual(preview['downstream'], dict(before=2, after=1, skipped=1))
        self.assertEqual(self.store.conn.execute('SELECT sum(processed) FROM messages').fetchone()[0], 0)
        self.assertFalse(list(self.root.glob('before-recheck-*')))
        lock = wr.InstanceLock(self.cfg.lock)
        self.assertTrue(lock.acquire())
        try:
            with self.assertRaises(RuntimeError):
                recheck_backlog.replay(self.root, apply=True)
        finally:
            lock.release()
        result = recheck_backlog.replay(self.root, apply=True)
        with closing(sqlite3.connect(result['backup'])) as backup:
            self.assertEqual(backup.execute('SELECT sum(processed) FROM messages').fetchone()[0], 0)
        self.assertEqual(result['downstream'], preview['downstream'])
        self.assertEqual(recheck_backlog.replay(self.root)['downstream']['skipped'], 0)
        self.store.insert_messages([msg(4, '新消息')])
        restored = recheck_backlog.replay(self.root, undo=Path(result['backup']))
        self.assertEqual((restored['messages'], restored['upstream_review_queue']), (1, 1))
        self.assertEqual(self.store.conn.execute('SELECT count(*) FROM messages WHERE processed=0').fetchone()[0], 3)
        self.assertEqual(self.up.db.execute('SELECT status FROM upstream_review_queue').fetchone()[0], 'pending')

    def test_recheck_ready_backlog_reapplies_local_screen_without_reopening_dead_letters(self):
        long_generic = '今天晚些时候大家有空可以一起去看一下那个视频，之后再群里聊聊。' * 3
        self.store.insert_messages([msg(1, long_generic), msg(2, AD), msg(3, long_generic)])
        self.store.conn.execute("UPDATE messages SET local_screen=?", (queue.READY,))
        self.store.conn.execute("UPDATE messages SET dead_letter=1,last_error='RuntimeError',retry_count=7 WHERE message_id='3'")
        self.store.conn.commit()
        with patch.object(pf, 'PRESSURE_HIGH_WATER', 1):
            scope, params = queue.downstream_scope(['g'])
            skipped = queue.sweep(self.store.conn, scope=scope, params=params,
                                  recheck_ready=True, include_dead_letter=True)
        self.assertEqual(skipped, 2)
        self.assertEqual([tuple(r) for r in self.store.conn.execute(
            'SELECT message_id,processed,dead_letter,local_screen,retry_count FROM messages ORDER BY message_id')],
            [('1', 1, 0, queue.SKIPPED, 0), ('2', 0, 0, queue.READY, 0),
             ('3', 0, 1, queue.SKIPPED, 7)])

        self.up.process_batch([msg(11, long_generic), msg(12, AD)],
                              classify=self.fail, review=self.fail, limit=0)
        with patch.object(pf, 'PRESSURE_HIGH_WATER', 1):
            self.assertEqual(queue.sweep(self.up.db, upstream=True, recheck_ready=True), 1)
        self.assertEqual([tuple(r) for r in self.up.db.execute(
            'SELECT message_id,status,local_screen,score FROM upstream_review_queue ORDER BY message_id')],
            [('11', 'screened', queue.SKIPPED, None), ('12', 'pending', queue.READY, None)])
        with self.assertRaises(ValueError):
            queue.sweep(self.store.conn, include_dead_letter=True)

    def test_runtime_noise_preserved_without_fake_jev_answers(self):
        for text in ['有吗？', '？', '0.65', '收', '出', '收到，求个渠道', '👍 可以接吗', '价格？']:
            self.assertFalse(pf.noise(text))
        rows = [msg(i, text) for i, text in enumerate(['😂', '哈哈哈', '收到', '谢谢！', '有吗？'])]
        seen = []
        def classify(items, **kwargs):
            seen.extend(i['text'] for i in items)
            return [{'item': i, 'error': 'temporary failure'} for i in items]
        runtime = wr.WebRuntime(self.cfg, collector=lambda cfg: (rows, []), jev=classify)
        runtime._upstream_thread = object()
        with patch.object(runtime, 'review_pending', return_value={}):
            result = runtime.scan()
        self.assertEqual((seen, result['local_skipped']), (['有吗？'], 4))
        db = self.store.conn
        self.assertEqual(tuple(db.execute('SELECT COUNT(*),SUM(processed),SUM(retry_count) FROM messages').fetchone()), (5, 4, 1))
        self.assertEqual(db.execute('SELECT count(*) FROM jev_results').fetchone()[0], 0)
        check = Mock(return_value=.5)
        result = self.up.process_batch(rows, classify=check, review=self.fail)
        self.assertEqual((check.call_count, result['local_skipped'], result['status']['pending']), (1, 4, 0))
        self.assertEqual(self.up.db.execute('SELECT count(score) FROM upstream_review_queue').fetchone()[0], 1)

    def test_sweep_old_queue_before_network_keeps_sources_and_retry_scores(self):
        rows = [msg(i, '感谢分享') for i in range(1101)] + [msg(1200,'+1'),msg(1201,'收'),
                msg(1202,'赌场充值送彩金，点击进入'),msg(1203,'赌场充值送彩金，CCmax 中转？'),
                msg(1204,'谢谢',group_peer='other')]
        self.store.insert_messages(rows)
        db = self.store.conn
        scope, params = queue.downstream_scope(['g'])
        self.assertEqual(queue.sweep(db,scope=scope,params=params),1102)
        self.assertEqual(queue.sweep(db,scope=scope,params=params),0)
        self.assertEqual(len(self.store.pending_batch(50,screened=True)),3)
        self.assertEqual(db.execute('SELECT count(*) FROM messages').fetchone()[0],len(rows))
        self.up.allowed_groups = {'g'}
        result = self.up.process_batch(rows,classify=lambda i:.9,review=Mock(side_effect=ValueError),limit=1)
        self.assertEqual(result['local_skipped'],1102)
        self.assertEqual([result['status'][k] for k in ('ready','local_pending','review_pending')],[2,0,1])
        self.assertEqual(db.execute('SELECT count(*) FROM upstream_review_queue WHERE local_screen=0').fetchone()[0],1)
        rt = wr.WebRuntime(self.cfg)
        self.assertEqual([rt._jev_backlog()[k] for k in ('local_pending','ready','local_skipped')],[1,3,1102])

    def test_expiry_strict_boundary_with_ready_and_retry_backlog(self):
        db = self.store.conn
        now = datetime(2026, 12, 16, 10, tzinfo=timezone.utc)
        old = now - timedelta(days=7, seconds=1)
        self.store.insert_messages([msg(1, time=str(int(old.timestamp()))),
                                    msg(2, time='2026-12-09T18:00:00+08:00'),
                                    msg(3, time=old.isoformat(), group_peer='different'),
                                    msg(4, time='bad-date')])
        db.execute("UPDATE messages SET collected_at=?,retry_count=2,next_attempt_at=datetime('now','+1 hour')", (now.isoformat(),))
        db.commit()
        queue.sweep(db)
        scope, params = queue.downstream_scope(['g'])
        def run():
            return queue.expire_backlog(db, scope=scope, params=params, now=now.isoformat())
        with patch.object(pf,'HIGH_WATER',4):
            self.assertEqual(run(),0)
        with patch.object(pf,'HIGH_WATER',3):
            self.assertEqual(run(),1)
            self.assertEqual(run(),0)
        self.assertEqual([tuple(r) for r in db.execute('SELECT message_id,processed FROM messages ORDER BY message_id')],
                         [('1',1),('2',0),('3',0),('4',0)])
        self.assertEqual(db.execute('SELECT count(*) FROM jev_results').fetchone()[0],0)
        self.assertEqual(db.execute('SELECT local_screen FROM messages WHERE message_id="1"').fetchone()[0],queue.EXPIRED)

    def test_old_messages_never_reach_jev_in_overloaded_runtime(self):
        old = [msg(i,time='2020-01-01T00:00:00Z') for i in range(501)]
        seen = []
        def classify(items, **kwargs):
            seen.extend(i['message_id'] for i in items)
            return []
        rt = wr.WebRuntime(self.cfg,collector=lambda cfg:(old+[msg(600)],[]),jev=classify)
        rt._upstream_thread = object()
        with patch.object(rt,'review_pending',return_value={}):
            rt.scan()
        self.assertEqual(seen,['600'])
        with open_store(self.cfg.database) as reopened:
            self.assertEqual(reopened.insert_messages(old),0)
            self.assertEqual([r['message_id'] for r in reopened.pending_batch(50)], ['600'])

    def test_upstream_expiry_preserves_score_and_report_retries(self):
        db = self.up.db
        self.up.allowed_groups = {'g'}
        rows = [msg(i,time='2020-01-01T00:00:00Z') for i in range(4)]
        rows += [msg(4,time='2020-01-01T00:00:00Z',group_peer='other')]
        self.up.process_batch(rows,classify=self.fail,review=self.fail,limit=0)
        db.execute("UPDATE upstream_review_queue SET score=.8,last_error='missing evidence' WHERE message_id='1'")
        db.execute("UPDATE upstream_review_queue SET score=.9,last_error='report enqueue: busy' WHERE message_id='2'")
        db.execute("UPDATE upstream_review_queue SET status='reviewed',score=.9 WHERE message_id='3'")
        db.commit()
        with patch.object(pf,'HIGH_WATER',2):
            status = self.up.process_batch(rows,classify=self.fail,review=self.fail)['status']
        self.assertEqual((status['expired'],status['review_pending'],status['reviewed'],status['screened']), (2,1,1,0))
        self.assertEqual([tuple(r) for r in db.execute('SELECT status,score FROM upstream_review_queue ORDER BY message_id')],
                         [('screened',None),('screened',.8),('pending',.9),('reviewed',.9),('pending',None)])

    def test_expired_review_is_terminal_without_creating_a_verdict(self):
        review = wr.ReviewQueue(self.cfg.database)
        self.addCleanup(review.close)
        rows = [msg(i,time='2020-01-01T00:00:00Z',purchase_intent_score=.9) for i in range(4)]
        review.enqueue_many(rows)
        review.db.execute("UPDATE review_queue SET status='running' WHERE message_id='2'")
        review.db.execute("UPDATE review_queue SET status='completed' WHERE message_id='3'")
        with patch.object(pf,'HIGH_WATER',2):
            self.assertEqual(queue.expire_backlog(review.db,reviews_only=True),2)
        self.assertEqual(review.status(),dict(expired=2,pending=0,running=1,completed=1))
        self.assertEqual(review.enqueue_many(rows),0)
        self.assertEqual(review.db.execute('SELECT count(*) FROM llm_reviews').fetchone()[0],0)

    def test_recovery_requires_live_success_and_replays_only_snapshot_once(self):
        db = self.store.conn
        self.store.insert_messages([msg(i, '有吗') for i in range(6)])
        db.execute("DELETE FROM store_migrations WHERE name='jev_replay_snapshot_v1'")
        db.execute("UPDATE messages SET dead_letter=1,last_error='RuntimeError' WHERE message_id='0'")
        db.execute("UPDATE messages SET dead_letter=1,last_error='Other' WHERE message_id='1'")
        db.commit()
        queue.install(db,'messages')
        db.execute("UPDATE messages SET dead_letter=1,last_error='RuntimeError' WHERE message_id='2'")
        db.commit()
        def run(cached):
            def classify(items, **kwargs):
                return [dict(item=items[0],cache_key='test',usage_owner=not cached,cached=cached)]
            rt = wr.WebRuntime(self.cfg,collector=lambda cfg:([],[]),jev=classify)
            rt._upstream_thread = object()
            with patch.object(rt,'review_pending',return_value={}):
                rt.scan()
            return rt._jev_backlog()
        self.assertEqual(run(True)['exhausted'],3)
        out = run(False)
        self.assertEqual((out['exhausted'],out['replayed']),(2,1))
        db.execute("UPDATE messages SET dead_letter=1,last_error='RuntimeError' WHERE message_id='0'")
        db.commit()
        self.assertEqual(run(False)['exhausted'],3)

    def test_net_drain_estimate(self):
        d = queue.DrainEstimate()
        self.assertEqual(d.update(0,500,'a'),{})
        self.assertEqual(d.update(120,400,'a')['eta_minutes'],8)
        self.assertIsNone(d.update(180,510,'a')['eta_minutes'])
        self.assertEqual(d.update(181,300,'b'),{})
        self.assertEqual(d.update(500,20,'b'),{})
        self.assertEqual(d.update(501,0,'b')['eta_minutes'],0)

    def test_priority_is_scoped_persistent_and_keeps_oldest(self):
        self.store.insert_messages([msg(i, '普通讨论' if i <= 450 else '找个渠道') for i in range(1, 501)])
        self.store.insert_messages([msg(9999, group_peer='different')])
        self.assertEqual(self.store.pending_batch(10, ['different'])[0]['message_id'], '9999')
        self.assertFalse(pf.enabled(self.store.conn, 'downstream'))
        batch = self.store.pending_batch(10, ['g'])
        self.assertEqual([i['message_id'] for i in batch], list(map(str, [500,499,498,497,496,495,494,1,2,3])))
        self.assertFalse(pf.enabled(self.up.db, 'upstream'))
        self.store.mark_processed(('g',str(i),'88') for i in range(1,300))
        with open_store(self.cfg.database) as reopened:
            self.assertEqual(reopened.pending_batch(10, ['g'])[0]['message_id'], '500')
            reopened.mark_processed([('g','300','88')])
            self.assertEqual(reopened.pending_batch(10, ['g'])[0]['message_id'], '301')
            self.assertFalse(pf.enabled(reopened.conn, 'downstream'))

    def test_upstream_priority_respects_retry_and_original_order_after_recovery(self):
        rows = [msg(i, '普通讨论' if i <= 490 else '还有吗') for i in range(1,501)]
        seen = []
        def classify(i):
            seen.append(i['message_id'])
            return .3
        run = lambda items: self.up.process_batch(items, classify=classify, review=self.fail, limit=10)
        run(rows)
        self.assertEqual(seen, list(map(str,[500,499,498,497,496,495,494,1,2,3])))
        self.up.db.execute("UPDATE upstream_review_queue SET last_error='failed', updated_at=datetime('now','-2 minutes') WHERE message_id='4'")
        self.up.db.commit()
        seen.clear()
        run([])
        self.assertIn('4', seen)
        self.assertIn('5', seen)
        self.assertIn('493', seen)
        self.up.db.execute("UPDATE upstream_review_queue SET status='screened' WHERE cast(message_id as integer)<=300")
        self.up.db.commit()
        self.assertFalse(run([msg(600)])['status']['priority_mode'])
        self.assertNotIn('600', seen)

    def test_downstream_reuses_only_compatible_long_text(self):
        a = msg(1, screen_day='2026-12-16')
        b = dict(a, message_id='2', group_peer='other', text='🔥 ' + AD + ' ✨')
        raw = {'answers': {'lead_type':'buyer','fit':'compatible','product_need':'ccmax'}}
        with patch.object(jev_classify, 'classify_public', return_value=raw) as call:
            out = observer.run_jev([a,b], store=self.store)
            self.assertEqual([r['usage_owner'] for r in out], [True,False])
            self.assertTrue(observer.run_jev([dict(b,message_id='3')], store=self.store)[0]['cached'])
            self.assertEqual(call.call_count, 1)
        for changes in [dict(text=AD+' 0.8'),dict(sender_peer='99'),
                        dict(context=['另一条']),dict(target_profile='changed'),dict(screen_day='2026-12-17')]:
            self.assertNotEqual(observer.cache_key(a,'m'), observer.cache_key(dict(b,**changes),'m'))
        for changes in [dict(text='多少钱'),dict(sender_peer='unknown'),dict(text=AD+' [telegram-handle]')]:
            self.assertNotEqual(observer.cache_key(dict(a,**changes),'m'), observer.cache_key(dict(a, message_id='3', **changes),'m'))

    def test_upstream_retries_and_reviews_each_source_after_one_success(self):
        classify = Mock(side_effect=[RuntimeError('offline'),.9,.4])
        review = Mock(return_value={'decision':'supplier','relation':'direct','reason':'明确供货','evidence':'CCmax 中转'})
        def run(items):
            return self.up.process_batch(items, classify=classify, review=review, workers=3)
        first = run([msg(1),msg(2, '🔥 '+AD, group_peer='other')])
        self.assertEqual((first['failed'],first['jev_reused']),(2,0))
        self.up.db.execute("UPDATE upstream_review_queue SET updated_at=datetime('now','-2 minutes')")
        self.up.db.commit()
        self.assertEqual(run([])['reviewed'],2)
        self.assertEqual(run([msg(3),msg(4,AD+' 价格0.8')])['reviewed'],1)
        self.assertEqual(classify.call_count,3)

        self.assertCountEqual([c.args[0]['message_id'] for c in review.call_args_list], ['1','2','3'])


if __name__ == '__main__':
    unittest.main()
