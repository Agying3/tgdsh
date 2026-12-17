import json
import unittest
from contextlib import closing

import operator_group_rank as rank
import test_operator_auth as fixtures
from telegram_store import TelegramStore
from test_jev_joint import source, response


class GroupRankTests(unittest.TestCase):
    setUp = fixtures.PanelRoleTests.setUp
    request = fixtures.PanelRoleTests.request
    login = fixtures.PanelRoleTests.login

    def test_grades_require_representative_sample(self):
        self.assertEqual(rank.grade(199, 199, 10), '观察')
        self.assertEqual(rank.grade(1000, 799, 0), '观察')
        self.assertEqual([rank.grade(1000, 800, n) for n in (5, 4, 1, 0)], ['A','B','B','C'])

    def test_operator_permissions_and_persistent_override(self):
        cookie, csrf, _ = self.login('i','view-pass')
        body = b'{"group":"othergroup","grade":"C"}'
        self.request('group-grade',body,cookie,csrf,403)
        data = self.request('group-rank/7',cookie=cookie)[0]
        self.assertTrue(data['groups'])
        self.assertNotIn('othergroup', str(data))
        self.assertTrue(all('group' not in g and g['name']=='群名已隐藏' for g in data['groups']))
        cookie, csrf, _ = self.login('root','admin-pass')
        self.request('group-grade',body,cookie,'bad',403)
        self.request('group-grade',body.replace(b'C',b'D'),cookie,csrf,400)
        self.request('group-grade',body.replace(b'othergroup',b'unknown'),cookie,csrf,400)
        self.request('group-grade',body,cookie,csrf)
        for period in ('7','30','all'):
            rows = self.request('group-rank/'+period,cookie=cookie)[0]['groups']
            row = next(r for r in rows if r['group']=='othergroup')
            self.assertEqual((row['targets'],row['grade'],row['auto']),(2,'C','观察'))
        self.request('group-grade',body.replace(b'C',b'auto'),cookie,csrf)
        self.assertIsNone(next(g for g in rank.snapshot(self.directory,'7',True)['groups'] if g['group']=='othergroup')['manual'])

    def test_one_direction_duplicates_pending_and_expired(self):
        self.data.vendors([55,56],mid=5)
        with closing(TelegramStore(self.data.config.database)) as store:
            store.insert_messages([source(mid,group_peer='resgroup',sender_peer=peer) for mid,peer in [(1,'55'),(5,'55'),(6,'56')]] + [source(7,group_peer='empty')])
            def rows():
                return {r['group']:r for r in rank.snapshot(self.directory,'all',True)['groups']}
            result = rows()
            self.assertEqual(result['empty']['targets'],0)
            group = result['resgroup']
            self.assertEqual((group['completed'],group['doneDown'],group['targets'],group['pending']),(3,None,1,1))
            store.conn.execute("UPDATE upstream_review_queue SET last_error='expired_7d' WHERE group_peer='resgroup' AND message_id='6'")
            store.conn.commit()
            self.assertEqual(rows()['resgroup']['completed'],2)

    def test_usage_by_request_and_unassigned_history(self):
        messages = [source(i) for i in (100,101)]
        with closing(TelegramStore(self.data.config.database)) as store:
            store.insert_messages(messages)
            store.record_jev_usage(cache_key='past',model='old',input_tokens=55,output_tokens=0,estimated_usd=0)
            for i,owner in [(100,True),(101,False)]:
                store.record_jev_classification(cache_key='buy',usage_owner=owner,group_peer='g',message_id=str(i),sender_peer='88',input_tokens=43)
            answer = response()
            answer['answers']['upstream_intent_score'] = .2
            answer['usage']['output_tokens'] = 'unavailable'
            self.data.pipeline.process_batch(messages,classify=lambda _:answer,review=self.fail)
            view = rank.snapshot(self.directory,'all',True)
            self.assertGreaterEqual(view['unassigned'],55)
            self.assertEqual(next(g for g in view['groups'] if g['group']=='g')['inputs'],55)
            self.assertEqual(dict(store.conn.execute("SELECT lane,input_tokens FROM jev_usage_sources JOIN jev_usage_requests USING(cache_key) WHERE group_peer='g'")),{'down':43,'up':12})
