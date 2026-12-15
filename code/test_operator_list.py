import re
import sqlite3
import tempfile
import unittest
from contextlib import closing, nullcontext
from pathlib import Path
from unittest.mock import patch

import command_entry as commands
import operator_list
import web_runtime as wr
from telegram_store import TelegramStore
from test_web_runtime import item, FakeAdapter, fake_jev
from upstream_pipeline import UpstreamPipeline


class OperatorListTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.config = wr.Config(root, root / 'groups.json')
        for name in ('LEAD_STATES', 'GROUP_NAMES', 'ENABLE_MARKER'):
            self.addCleanup(setattr, commands, name, getattr(commands, name))
        (root / 'command-entry.enabled').touch()
        self.runtime = wr.WebRuntime(self.config, collector=lambda cfg: ([], []), jev=fake_jev, adapter=FakeAdapter())
        self.runtime.prepare()
        self.store = commands.CommandStore(str(self.config.audit))
        self.addCleanup(self.store.close)
        self.pipeline = UpstreamPipeline(self.config.database, self.config.outbox)
        self.addCleanup(self.pipeline.close)
        self.mid = 0

    def send(self, text):
        self.mid += 1
        result = self.runtime.route_operator_message(text, str(self.mid), self.store, defer_chat=True)
        self.assertFalse(result['chat_eligible'])
        return result['reply']

    def vendors(self, ids, price='0.8', mid=1):
        messages = [dict(item(mid + i, 'resgroup', str(peer)), sender=f'商家{peer}', group_name='资源群',
                         text=f'可供货 CCmax 中转，价格 {price}') for i, peer in enumerate(ids)]
        return self.pipeline.process_batch(messages, classify=lambda _: .9, review=lambda m: {
            'decision': 'pending' if m['sender_peer'] == '56' else 'supplier', 'relation': 'direct',
            'evidence': m['text'], 'reason': '自述可供货', 'details': {'price': price}})

    def buyers(self):
        self.runtime.collector = lambda cfg: ([dict(item(12, 'othergroup'), sender_username='real_buyer'),
                                              item(13, 'different'), item(14, 'othergroup', '57')], [])
        with patch.object(wr.jev_classify, 'classify_upstream', return_value=0.1):
            self.runtime.scan()

    def test_filters_single_account_both_lanes_and_detail(self):
        self.vendors([55, 56])
        self.buyers()
        result = self.send('#list')
        self.assertIn('共 3 人', result)
        self.assertIn('明确供货/下游客户', result)
        self.assertIn('潜在上游', result)
        self.assertIn('商家56（无用户名）', result)
        self.assertEqual(result.count('<code>@real_buyer</code>'), 1)
        self.assertIn('共 2 人', self.send('#list 上游'))
        self.assertIn('共 2 人', self.send('#list 下游'))
        detail = self.send('详情 01')
        self.assertIn('上游供货', detail)
        self.assertIn('下游客户', detail)
        self.assertIn('https://t.me/resgroup/1', detail)
        self.assertIn('采购 CCMax', detail)
        self.assertIn('已收到', self.send('上游补充 01 确认支持先用后付'))
        self.assertIn('已收到', self.send('上游补充 @real_buyer 已同意测试'))

    def test_history_restore_does_not_destroy_dedupe_evidence(self):
        self.buyers()
        with closing(commands.LeadStates()) as states:
            states.set_status('othergroup:12', 'othergroup', '12', 'buyer', 'contacted')
        with closing(TelegramStore(self.config.database)) as store:
            store.seed_contacts(['57'])
        self.assertIn('共 0 人', self.send('#list'))
        history = self.send('#list 已联系')
        self.assertIn('共 2 人', history)
        number = re.search(r'(\d+) <code>@real_buyer', history)[1]
        self.send('恢复 ' + number)
        self.assertIn('共 1 人', self.send('#list'))
        self.assertIn('共 2 人', self.send('#list 全部'))
        with closing(commands.LeadStates()) as states:
            self.assertEqual(states.status_of('othergroup:12')['status'], 'contacted')
        self.assertFalse(operator_list.suppress_pending(self.config, 'lead:othergroup:12'))
        self.assertTrue(operator_list.suppress_pending(self.config, 'lead:othergroup:14'))

    def test_number_mark_and_restore_apply_to_legacy_target_query(self):
        self.buyers()
        listing = self.send('#list')
        number = re.search(r'(\d+) <code>@real_buyer', listing)[1]
        with closing(commands.LeadStates()) as states:
            def report():
                return commands.build_report(str(self.config.database), states, commit=False,
                                             outbox=str(self.config.outbox))['stats']
            self.send(number + ' 已联系')
            self.assertGreater(report()['contacted'], 0)
            states.set_status('othergroup:12', 'othergroup', '12', 'buyer', 'contacted')
            self.send('恢复 ' + number)
            self.assertEqual(report()['contacted'], 0)

    def test_batch_mark_invalid_id_duplicate_delivery_and_price_update(self):
        self.vendors([55, 56, 57])
        self.send('#list')
        self.assertIn('未修改', self.send('01 999 已联系'))
        self.assertIn('共 3 人', self.send('#list'))
        self.send('01 03 已联系')
        mid = str(self.mid)
        self.assertIn('共 1 人', self.send('#list'))
        self.assertIn('共 2 人', self.send('#list 已联系'))
        self.assertEqual(self.vendors([55], '0.65', 99)['queued'], 1)
        self.assertIn('共 1 人', self.send('#list 上游'))
        self.send('恢复 01')
        self.assertFalse(self.runtime.route_operator_message('01 03 已联系', mid, self.store)['first_time'])
        self.assertIn('共 2 人', self.send('#list'))
        with closing(sqlite3.connect(self.config.outbox)) as db:
            text = db.execute('SELECT payload FROM private_notification_outbox ORDER BY rowid DESC LIMIT 1').fetchone()[0]
        self.assertIn('🔵 上游更新', text)
        self.assertIn('价格下调', text)
        self.assertIn('0.8 → 0.65', text)
        self.assertNotIn('💬', text)

    def test_paging_keeps_numbers_after_reorder_and_restart(self):
        self.vendors(range(100, 113))
        first = self.send('#list')
        self.assertIn('第 1/2 页', first)
        self.assertEqual(len(re.findall(r'^\d+ ', first, re.M)), 10)
        self.vendors([999], mid=90)
        shown = re.search(r'^(\d+) ', first, re.M)[1]
        self.send(shown + ' 已联系')
        self.runtime.prepare()
        second = self.send('下一页')
        self.assertEqual(len(re.findall(r'^\d+ ', second, re.M)), 3)
        self.assertIn('共 12 人 · 第 2/2 页', second)
        self.assertNotIn('商家999', second)
        self.assertIn('最后一页', self.send('下一页'))
        self.assertIn('商家100', self.send('详情 01'))
        self.assertIn('共 14 人', self.send('#list 全部'))
        self.assertIn('商家999', self.send('详情 14'))

    def test_historical_contacts_remain_in_history_and_detail_shows_all_downstream_sources(self):
        self.buyers()
        # The details view retains every downstream source for a merged account.
        row = commands.candidate_rows(str(self.config.database), ('lead',), -1,
                                      confirmed_buyers=True)[0]
        second = dict(row, group_peer='secondgroup', group_name='secondgroup',
                      handle='secondgroup', message_id='999', message_time='2026-12-13 10:00',
                      reason='第二群中的求购证据', evidence='希望采购 CCMax')
        person = {'number': 3, 'peer': '57', 'username': 'real_buyer', 'name': 'buyer',
                  'contacted': False, 'down': [row, second]}
        detail = operator_list._detail(self.pipeline, person)
        self.assertIn('othergroup', detail)
        self.assertIn('secondgroup', detail)
        self.assertIn('希望采购 CCMax', detail)
        self.assertIn('第二群中的求购证据', detail)
        # Even a manually retained legacy contact with no current candidate remains queryable.
        with closing(TelegramStore(self.config.database)) as store:
            store.seed_contacts(['700'])
        history = self.send('#list 已联系')
        self.assertIn('共 1 人', history)
        self.assertIn('700（无用户名）', history)
        number = re.search(r'(\d+) 700（无用户名）', history)[1]
        self.send('恢复 ' + number)
        self.assertIn(number + ' 700（无用户名）', self.send('#list'))
        self.assertIn(number + ' 700（无用户名）', self.send('#list 全部'))
        self.assertIn('只有联系历史', self.send('详情 ' + number))

    def test_punctuation_never_marks_the_entire_batch(self):
        self.buyers()
        self.send('#list')
        self.assertIn('01 已标记', self.send('01 已联系。'))
        self.assertIn('共 1 人', self.send('#list'))
        self.assertEqual(operator_list.HELP, self.send('01-02 已联系'))
        self.assertIn('共 1 人', self.send('#list'))
        self.assertIn('02 已标记', self.send('编号 02 已联系'))


    def test_known_relay_variants_are_hidden_without_merging_or_false_prefix_matches(self):
        self.vendors([80, 81, 82, 83])
        names = {
            '80': '港澳台-盗刷官key ①',
            '81': '亿鸿发_02',
            '82': '芒星广告代发✦',
            '83': '亿鸿发资源群管理员',
        }
        with self.pipeline.db:
            for peer, name in names.items():
                self.pipeline.db.execute('UPDATE upstream_profiles SET display_name=? WHERE sender_peer=?', (name, peer))
        from operator_web import Directory
        directory = Directory(self.config)
        listing = directory.listing()
        visible = {person['name'] for person in listing['people']}
        self.assertEqual(listing['relayHiddenCount'], 3)
        self.assertEqual(visible, {'亿鸿发资源群管理员'})
        self.assertEqual(len({person['number'] for person in directory.load().values()}), 4)
        self.assertEqual(self.pipeline.db.execute(
            "SELECT count(*) FROM upstream_profiles WHERE sender_peer IN ('80','81','82','83')").fetchone()[0], 4)
        self.assertTrue(operator_list.is_relay_identity('港澳台-盗刷官key 1'))
        self.assertTrue(operator_list.is_relay_identity('芒星广告代发📣'))
        self.assertFalse(operator_list.is_relay_identity('亿鸿发资源群管理员'))

    def test_legacy_name_does_not_hide_distinct_accounts(self):
        self.vendors([55, 56])
        with self.pipeline.db:
            self.pipeline.db.execute("UPDATE upstream_profiles SET display_name='同名'")
        with closing(TelegramStore(self.config.database)) as store:
            store.seed_contacts(['同名'])
        self.assertIn('共 2 人', self.send('#list'))
        history = self.send('#list 已联系')
        self.assertIn('共 1 人', history)
        number = re.search(r'(\d+) 同名（无用户名）', history)[1]
        self.send('恢复 ' + number)
        self.assertIn('共 3 人', self.send('#list'))
        self.assertIn('只有联系历史', self.send('详情 ' + number))
        self.send(number + ' 已联系')
        self.send('01 已联系')
        self.assertIn('共 1 人', self.send('#list'))

    def test_failed_page_enqueue_recovers_once_after_restart(self):
        self.vendors(range(100, 113))
        self.send('#list')
        self.runtime._operator_events = [{'id': '200', 'out': False, 'text': '下一页'}]
        with patch.object(commands, 'queue_reply', side_effect=sqlite3.OperationalError('busy')):
            with self.assertRaises(sqlite3.OperationalError):
                self.runtime.process_operator_events()
        self.runtime.prepare()
        operator_list.recover_replies(self.config)
        operator_list.recover_replies(self.config)
        with closing(sqlite3.connect(self.config.outbox)) as db:
            rows = db.execute('SELECT payload FROM private_notification_outbox WHERE message_id=?',
                              (f'cmd:{commands.ALLOWED_PEER}:200',)).fetchall()
        self.assertEqual(len(rows), 1)
        self.assertIn('第 2/2 页', rows[0][0])
        self.assertIn('最后一页', self.send('下一页'))

    def test_operator_only_and_pending_downstream_suppressed(self):
        with self.assertRaises(PermissionError):
            operator_list.handle(self.config, ('list', ''), 'other')
        self.buyers()
        self.send('#list')
        self.send('01 02 已联系')
        self.runtime.operator_verified = self.runtime.operator_enabled = True
        with patch.object(self.runtime, 'telegram_access', return_value=nullcontext()), \
                patch.object(self.runtime, '_send_operator_message') as send:
            self.runtime.flush_operator()
            self.assertEqual(send.call_count, 2)
            self.assertTrue(all('新确认目标' not in call.args[0] for call in send.call_args_list))
        self.runtime.collector = lambda cfg: ([item(123, 'newgroup')], [])
        with patch.object(wr.jev_classify, 'classify_upstream', return_value=0.1):
            self.assertEqual(self.runtime.scan()['leads_queued'], 0)
        self.assertIn('共 0 人', self.send('#list'))
