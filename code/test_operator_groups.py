"""Offline group controls, same-process watcher changes and immutable history."""
import json
import time
import unittest
from unittest.mock import Mock, patch
from contextlib import nullcontext

import operator_groups as groups
import test_operator_auth as panels
import test_web_runtime as runtimes
import web_runtime as wr
from dsh_review import ReviewQueue


def chat(ident, name):
    return {'peer':{'type':'channel','id':ident,'username':name,'name':name.upper()},
            'last_message':'never cache chat text'}


def inventory():
    return {'folders':[{'title':'供需','members':[chat(3,'first')]},
                       {'title':'常看','members':[chat(3,'first'), chat(4,'second')]}],
            'chats':[chat(3,'first'),chat(4,'second'),{'peer':{'id':9,'name':'private','type':'user'}}]}


class GroupPanel(unittest.TestCase):
    setUp = panels.PanelRoleTests.setUp
    request = panels.PanelRoleTests.request
    login = panels.PanelRoleTests.login

    def test_api_access_aliases_preservation_and_stale_save(self):
        cfg = self.directory.config
        cfg.groups.write_text(json.dumps({'interval_seconds':1020, 'groups':[{'peer':'id:3','enabled':True}]}))
        groups.write_inventory(cfg, inventory())
        cache = groups.inventory_path(cfg).read_text(encoding='utf8')
        self.assertNotIn('private', cache)
        self.assertNotIn('never cache', cache)
        cookie, csrf, _ = self.login('i','view-pass')
        self.request('groups',cookie=cookie,status=403)
        for path in ('groups/config','groups/refresh'):
            self.request(path,b'{}',cookie,csrf,403)
        cookie, csrf, _ = self.login('root','admin-pass')
        self.request('groups/config',cookie=cookie,status=405)
        self.request('groups',b'{}',cookie,csrf,405)
        self.request('groups/refresh',b'{}',cookie,'wrong',403)
        result = self.request('groups',cookie=cookie)[0]
        self.assertEqual(result['inventoryCount'],2)
        self.assertFalse(result['running'])
        rows = {g['peer']:g for g in result['groups']}
        self.assertEqual(set(rows),{'id:3','second'})
        self.assertEqual(set(rows['id:3']['folders']),{'供需','常看'})
        payload = dict(revision=result['revision'],groups=[
            dict(peer=peer,enabled=peer=='second',strict_prefilter=True) for peer in rows])
        body = json.dumps(payload).encode()
        for invalid in [payload['groups'][:1], payload['groups']*2,
                        [dict(payload['groups'][0],peer='private'),payload['groups'][1]]]:
            self.request('groups/config',json.dumps(dict(payload,groups=invalid)).encode(),cookie,csrf,400)
        self.request('groups/config',body,cookie,csrf)
        self.request('groups/config',body,cookie,csrf,409)
        self.assertEqual(json.loads(cfg.groups.read_text(encoding='utf8'))['interval_seconds'],1020)
        self.assertEqual(groups.selection(cfg)[2],{'second'})
        deadline=time.monotonic()+5
        while not result['_cache']['ready'] and time.monotonic()<deadline:
            time.sleep(.02)
            result=self.request('groups',cookie=cookie)[0]
        self.assertTrue(result['_cache']['ready'])

    def test_dated_folder_history_only_intersects_verified_groups(self):
        raw=inventory()
        cfg=self.data.config
        groups.write_inventory(cfg, dict(raw, folders=[{'title':'Unread'}]))
        old=[dict(title='历史',members=[dict(type='channel',id=x) for x in (3,99)])]
        with self.data.store.db as db:
            db.execute("INSERT INTO runtime_control(key,value,updated_at) VALUES('folder_choices',?,CURRENT_TIMESTAMP)",
                       (json.dumps(old),))
        rows=groups.catalog(cfg)[-1]
        self.assertEqual(len(rows),2)
        self.assertRegex(rows[0]['folders'][0],r'历史 · [0-9-]{10}')
        self.assertEqual(rows[1]['folders'],[])

    def test_renamed_handle_preserves_old_cursor_and_isolates_new_owner(self):
        cfg=self.directory.config
        cfg.groups.write_text(json.dumps([dict(peer='first',id='3',type='channel',strict_prefilter=True)]))
        raw=inventory()
        raw['chats']=[chat(3,'renamed'),chat(7,'first')]
        groups.write_inventory(cfg,raw)
        rows={g['id']:g for g in groups.catalog(cfg)[-1]}
        self.assertEqual(rows['3']['peer'],'first')
        self.assertTrue(rows['3']['strict_prefilter'])
        self.assertEqual(rows['7']['peer'],'id:7')
        self.assertFalse(rows['7']['enabled'])
        mapping=wr.gotd_collector.resolve_groups(groups.selection(cfg)[1],raw['chats'])
        self.assertEqual(set(mapping),{('channel','3')})

    def test_refresh_failure_and_partial_results_keep_last_good_inventory(self):
        cfg = self.directory.config
        groups.write_inventory(cfg,inventory())
        before=groups.inventory_path(cfg).read_bytes()
        for raw in ({'chats':[]}, {'folders':[],'chats':[{}]},dict(inventory(),folder_error='partial'),
                    {'folders':[],'chats':[]}):
            result=groups.refresh(cfg,lambda:raw,lambda c:[])
            self.assertEqual(result['status'],'failed')
            self.assertEqual(before,groups.inventory_path(cfg).read_bytes())


class RuntimeGroups(unittest.TestCase):
    setUp = runtimes.WebRuntimeTests.setUp
    def tearDown(self):
        self.doCleanups()
        runtimes.WebRuntimeTests.tearDown(self)
    runtime = runtimes.WebRuntimeTests.runtime

    def configure(self, *active):
        self.config.groups.write_text(json.dumps({'groups':[
            dict(peer=p,enabled=p in active,strict_prefilter=p=='second') for p in ('first','second','missing')]}))

    def test_failed_reload_and_empty_selection(self):
        rt = self.runtime()
        rt.gotd.process.read=Mock(return_value=inventory()['chats'])
        rt.watcher=Mock(groups={},exclusive=lambda:nullcontext())
        state={}
        self.configure('first')
        rt.service_group_controls(state)
        original=rt.watcher.groups
        self.assertTrue(rt.persist_watch_event(runtimes.item(21,'first')))
        self.addCleanup(rt.close_watch_store)
        self.configure('missing','second')
        rt.service_group_controls(state)
        self.assertEqual(state['groups_config_reload']['status'],'failed')
        self.assertIs(rt.watcher.groups,original)
        self.assertEqual(rt._pipeline_groups('upstream'),{'first'})
        self.assertEqual(rt._pipeline_groups('downstream'),{'first'})
        self.assertFalse(rt.persist_watch_event(runtimes.item(22,'second')))
        self.configure('second')
        rt.service_group_controls(state)
        self.assertEqual(set(rt.watcher.groups),{('channel','4')})
        self.assertFalse(rt.persist_watch_event(runtimes.item(23,'first')))
        self.assertTrue(rt.persist_watch_event(runtimes.item(24,'second')))
        self.assertEqual(rt._selection()[2],{'second'})
        self.configure()
        rt.service_group_controls(state)
        self.assertEqual(rt.watcher.groups,{})
        rt.watcher.stop.assert_not_called()
        self.assertFalse(rt.persist_watch_event(runtimes.item(25,'second')))
        self.assertEqual(rt._jev_backlog()['pending'],0)
        self.assertEqual(rt._watch_store().conn.execute('SELECT count(*) FROM messages').fetchone()[0],2)

    def test_exclusive_directory_and_scoped_review(self):
        rt=self.runtime()
        self.configure('first')
        rt._active_groups=groups.selection(self.config)
        queue = ReviewQueue(self.config.database)
        self.addCleanup(queue.close)
        for peer in ('first','second'):
            queue.enqueue(dict(runtimes.item(26,peer),purchase_intent_score=.92))
        rt.review_pending()
        self.assertEqual([x['group_peer'] for x in self.adapter.calls],['first'])
        self.assertEqual(queue.status()['pending'],1)
        groups.request_inventory_refresh(self.config,'user')
        with patch.object(rt,'telegram_access',return_value=nullcontext()) as access, patch.object(rt.gotd,'discover',return_value=inventory()):
            rt.service_group_controls({})
            access.assert_called_once()
        self.assertEqual(groups.refresh_status(self.config)['status'],'done')
        self.assertEqual(len(groups.read_inventory(self.config)['groups']),2)

    def test_restart_after_bad_save_and_reused_handle(self):
        self.configure('first')
        rt=self.runtime()
        rt.gotd.process.read=Mock(return_value=inventory()['chats'])
        rt.service_group_controls({})
        self.assertEqual(rt._selection()[1][0].identity, ('channel','3'))
        self.configure('second','missing')
        other=self.runtime()
        other.gotd.process.read=rt.gotd.process.read
        state={}
        other.service_group_controls(state)
        self.assertEqual(state['groups_config_reload']['status'],'failed')
        self.assertEqual(other._pipeline_groups('upstream'),{'first'})
        self.configure('first','second')
        other.gotd.process.read.return_value=[chat(999,'first'),chat(4,'second')]
        other.service_group_controls(state)
        self.assertEqual(state['groups_config_reload']['status'],'failed')
        self.assertEqual(other._selection()[1][0].identity, ('channel','3'))
        self.assertFalse(wr.gotd_collector.resolve_groups(other._selection()[1],[chat(999,'first')]))
        self.assertFalse(wr.gotd_collector.resolve_groups(other._selection()[1],[dict(chat(3,'first'),left=True)]))

    def test_live_status_does_not_assume_every_enabled_lane_is_scanning(self):
        rt=self.runtime()
        self.configure('first','second')
        (self.root/'analysis-pipelines.json').write_text('{"upstream":["first","missing"]}')
        rt.gotd.process.read=Mock(return_value=inventory()['chats'])
        state={}
        rt.service_group_controls(state)
        groups.write_inventory(self.config,inventory())
        wr.write_status(self.config,**state,analysis_pipelines={'upstream':True,'downstream':False},
                        watch_started=True,watch_groups={'first':{'status':'watching'},'second':{'status':'connecting'}})
        result=groups.snapshot(Mock(config=self.config),'7',{},True)
        rows={r['peer']:r for r in result['groups']}
        self.assertEqual(rows['first']['scans'],['上游'])
        self.assertEqual(rows['second']['scans'],[])
        self.assertEqual(rows['second']['listening'],'等待来信')
        self.assertFalse(any(r['scans'] for r in groups.snapshot(Mock(config=self.config),'7',{},False)['groups']))
