"""Offline checks for the operator-only inbox and digest scheduler."""
import datetime as dt
import tempfile
import unittest
from contextlib import closing, nullcontext
from pathlib import Path
from unittest.mock import patch

import operator_notifications as alerts
from review_notify import NotificationOutbox
import test_operator_list as fixtures
import web_runtime as wr
import operator_web as web


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        files = tempfile.TemporaryDirectory()
        self.addCleanup(files.cleanup)
        self.path = Path(files.name) / 'test.db'
        self.box = NotificationOutbox(self.path)
        self.addCleanup(self.box.close)
        self.db = self.box.db
        alerts.prepare(self.db)

    def delivery(self, mode):
        self.db.execute('INSERT OR REPLACE INTO panel_delivery VALUES(1,?)', (mode,))

    def add(self, key, priority=False, lane='up'):
        return alerts.record(self.box, 'owner', 'scope', key, '123', lane, priority,
                             [(key+':1','one'),(key+':2','two')])

    def test_modes_replay_and_multipart(self):
        self.delivery('web')
        self.assertEqual(self.add('a', True), 0)
        self.delivery('priority')
        self.assertEqual(self.add('a', True), 0)
        self.assertEqual(self.add('b'), 0)
        self.assertEqual(self.add('c', True), 2)
        self.assertEqual(self.db.execute('SELECT count(*) FROM panel_events').fetchone()[0],3)
        self.assertEqual(self.db.execute('SELECT count(*) FROM private_notification_outbox').fetchone()[0],2)

    def test_hourly_restart_single_digest_and_buyer_dedup(self):
        self.delivery('hourly')
        self.add('a')
        self.add('b')
        self.add('d', lane='down')
        self.add('e', lane='down')
        self.assertEqual(self.db.execute('SELECT count(*) FROM panel_events').fetchone()[0],3)
        due = self.db.execute('SELECT max(due) FROM panel_events').fetchone()[0]
        with closing(NotificationOutbox(self.path)) as box, patch.object(alerts.time, 'time',return_value=due+1):
            alerts.schedule(box, 'owner')
            alerts.schedule(box, 'owner')
        row, = self.db.execute('SELECT * FROM private_notification_outbox')
        self.assertEqual(row['group_peer'],alerts.DIGEST)
        self.assertIn('上游 1 人',row['payload'])
        self.assertIn('下游 1 人',row['payload'])

    def test_daily_cutoff_and_rollback(self):
        now = dt.datetime(2026,12,14,9,0)
        self.assertEqual(alerts.deadline('daily',now.timestamp()),(now+dt.timedelta(days=1)).timestamp())
        self.assertEqual(alerts.deadline('daily',now.timestamp()-1),now.timestamp())
        with patch.object(self.box,'enqueue',side_effect=ValueError('failure')), self.assertRaises(ValueError):
            self.add('a')
        self.assertEqual(self.add('a'),2)

    def test_switching_off_cancels_digest_keeps_direct_replies(self):
        data = fixtures.OperatorListTests()
        self.addCleanup(data.doCleanups)
        data.setUp()
        directory = web.Directory(data.config)
        alerts.inbox(directory, 'daily')
        data.vendors([55])
        alerts.inbox(directory, 'web')
        data.vendors([56],mid=44)
        runtime = data.runtime
        runtime.operator_enabled = runtime.operator_verified = True
        with closing(NotificationOutbox(data.config.outbox)) as box:
            self.assertIsNone(box.db.execute('SELECT 1 FROM panel_events WHERE due IS NOT NULL').fetchone())
            box.enqueue(wr.commands.DESTINATION,wr.commands.REPLY_SCOPE,'cmd','reply')
        with patch.object(runtime,'telegram_access',return_value=nullcontext()), \
             patch.object(runtime,'_send_operator_message',return_value='remote') as send:
            runtime.flush_operator()
            send.assert_called_once_with('reply')
        self.assertEqual(alerts.inbox(directory)['unread'],2)
