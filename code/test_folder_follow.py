"""Simulate Telegram folders and a live watch without Telegram or paid models."""
import json
import unittest
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import gotd_folders
import operator_groups as groups
import test_web_runtime as runtime
import web_runtime as wr
from test_operator_groups import chat


TRACE = """← (1ms) messages.dialogFilters
  filters:
  - dialogFilterDefault
  - dialogFilter
      groups: true
      id: 7
      title: textWithEntities
        text: All
  - dialogFilterChatlist
      id: 5
      title: textWithEntities
        text: 🤢
        entities:

      pinned_peers:
      - inputPeerChannel
          channel_id: 3
          access_hash: 929292
      include_peers:
      - inputPeerChannel
          channel_id: 3
      - inputPeerChat
          chat_id: 4
      - inputPeerUser
          user_id: 100
          access_hash: 666
{
  "schema":1,"data":{"folders":[]}
}"""


class Directory(unittest.TestCase):
    def test_shared_folder_excludes_private_peers_and_secrets(self):
        result = gotd_folders.parse_directory(TRACE)
        self.assertEqual(result,[dict(id=5,title='🤢',explicit=True,
            members=[dict(type='channel',id='3'),dict(type='chat',id='4')])])

    def test_standard_explicit_membership_and_exclusions(self):
        trace = TRACE.replace('dialogFilterChatlist','dialogFilter').replace('\n{',
            '\n      exclude_peers:\n      - inputPeerChat\n          chat_id: 4\n{')
        self.assertEqual(gotd_folders.parse_directory(trace)[0]['members'],[dict(type='channel',id='3')])

    def test_reject_changed_or_truncated_format(self):
        for bad in [TRACE[:-4],TRACE.replace('include_peers','channels'),TRACE.replace('chat_id: 4',''),
                    TRACE.replace('inputPeerChat','inputPeerOther')]:
            with self.assertRaises(ValueError):
                gotd_folders.parse_directory(bad)


def directory(*ids):
    return dict(chats=[chat(3,'first'),chat(4,'second'),chat(6,'manual')],
                folders=[dict(id=5, title='🤢', explicit=True,
                              members=[dict(type='channel',id=k) for k in ids])], membershipKnown=True)


class Follow(unittest.TestCase):
    runtime = runtime.WebRuntimeTests.runtime

    def setUp(self):
        runtime.WebRuntimeTests.setUp(self)
        self.addCleanup(runtime.WebRuntimeTests.tearDown, self)
        self.cfg = self.config
        self.panel = SimpleNamespace(config=self.cfg)
        self.cfg.groups.write_text(json.dumps({'groups':[
            dict(peer='first',enabled=True,strict_prefilter=True),dict(peer='manual',enabled=True)]}))
        groups.write_inventory(self.cfg,directory(3,4))
        self.save()

    def save(self, follow=5, **toggles):
        _, _, revision, _, rows = groups.catalog(self.cfg)
        payload = dict(revision=revision,followFolder=follow,groups=[
            dict(peer=r['peer'], enabled=toggles.get(r['peer'],r['enabled']),
                 strict_prefilter=r['strict_prefilter']) for r in rows])
        groups.save(self.panel,payload,'admin')

    def enabled(self):
        return {g.peer for g in groups.selection(self.cfg)[1]}

    def refresh(self,*ids):
        return groups.refresh(self.cfg,lambda:directory(*ids),None)

    def test_manual_exclusions_remain_disabled_and_auto_removals_rejoin(self):
        self.assertEqual(self.refresh(3,4)['added'],1)
        before=groups.document(self.cfg)[1]
        self.assertEqual(self.refresh(3,4)['added'],0)
        self.assertEqual(before,groups.document(self.cfg)[1])
        self.assertEqual(self.refresh(4)['removed'],1)
        self.assertEqual(self.enabled(),{'manual','second'})
        self.save(second=False)
        self.refresh(3)
        self.refresh(3,4)
        self.assertEqual(self.enabled(),{'first','manual'})
        self.assertEqual(groups.selection(self.cfg)[2],{'first'})
        self.save(second=True)
        self.save(follow=None)
        self.refresh(3)
        self.assertEqual(self.enabled(),{'manual','first','second'})

    def test_invalid_or_missing_folder_keeps_last_known_good(self):
        self.refresh(3,4)
        before=self.cfg.groups.read_bytes(), groups.inventory_path(self.cfg).read_bytes()
        for bad in [directory(), directory(3,22),dict(directory(3),folders=[]),
                    dict(directory(3),folders=[dict(directory(3)['folders'][0],title='new')])]:
            self.assertEqual(groups.refresh(self.cfg,lambda:bad,None)['status'],'failed')
            self.assertEqual(before,(self.cfg.groups.read_bytes(),groups.inventory_path(self.cfg).read_bytes()))
        for invalid in (7,True,'5'):
            with self.assertRaises(ValueError):
                self.save(follow=invalid)

    def test_running_watcher_refreshes_only_when_due_and_retries_after_failure(self):
        rt=self.runtime()
        rt.watcher=Mock(groups={},exclusive=lambda:nullcontext())
        rt.gotd.process.read=Mock(return_value=directory()['chats'])
        rt.gotd.discover=Mock(side_effect=[directory(3,4),TimeoutError(),directory(3)])
        state={}
        rt.service_group_controls(state)
        self.assertEqual(len(rt.watcher.groups),3)
        self.assertGreater(rt._next_follow-wr.time.monotonic(),890)
        rt.service_group_controls(state)
        self.assertEqual(rt.gotd.discover.call_count,1)
        rt._next_follow=0
        rt.service_group_controls(state)
        rt.service_group_controls(state)
        self.assertEqual(rt.gotd.discover.call_count,2)
        self.assertLess(rt._next_follow-wr.time.monotonic(),60)
        self.assertEqual(len(rt.watcher.groups),3)
        groups.request_inventory_refresh(self.cfg,'admin')
        rt.service_group_controls(state)
        self.assertEqual(len(rt.watcher.groups),2)
        self.assertNotIn(('channel','4'),rt.watcher.groups)

    def test_refresh_does_not_overwrite_concurrent_selection(self):
        def discover():
            self.save(first=False)
            return directory(3,4)
        self.assertEqual(groups.refresh(self.cfg,discover,None)['status'],'failed')
        self.assertEqual(self.enabled(),{'manual'})

    def test_explicit_telegram_switch_stops_following_old_folder(self):
        wr.select_folder_groups(self.cfg,dict(id=8,title='other',members=[dict(type='channel',id=4)]))
        self.refresh(3)
        self.assertEqual(self.enabled(),{'id:4'})
        self.assertNotIn('follow_folder',groups.document(self.cfg)[0])
