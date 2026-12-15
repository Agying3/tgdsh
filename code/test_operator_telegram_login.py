import io
import sys
import time
import unittest
from unittest.mock import Mock, patch

import operator_telegram_login as tg


class TelegramLoginTests(unittest.TestCase):
    def setUp(self):
        self.flow = tg.TelegramLogin(Mock())

    def test_terminal_frames_only_and_white_half_blocks(self):
        white = '█' * 41
        top = '█' * 4 + '▄' * 7 + '█' * 30
        bottom = top.replace('▄', '▀')
        frame = [white, white, top, bottom, *([white] * 16), '▀' * 41]
        results = list(tg.pixels(['login instructions', *frame, 'url:must-not-appear', *frame]))
        self.assertEqual(len(results), 2)
        self.assertTrue(all(len(row) == 41 and set(row) <= set('01') for row in results[0]))
        self.assertEqual([row[4:11] for row in results[0][4:8]], ['1111111','0000000','0000000','1111111'])
        self.assertFalse(list(tg.pixels(frame[:-1])))

    def test_transport_failure_is_not_an_invitation_to_log_in(self):
        with patch.object(tg.subprocess, 'run', return_value=Mock(returncode=1, stderr=b'network error')):
            with self.assertRaises(RuntimeError):
                tg.authorized(['fake'])

    def test_no_second_connection_to_live_runtime(self):
        with patch.object(tg.operator_monitor, 'snapshot', return_value={'running':True}), patch.object(tg,'authorized') as check:
            with self.assertRaises(RuntimeError):
                self.flow.begin('owner')
            launch = Mock()
            self.flow.start(launch, mode='both')
            launch.assert_called_once_with(self.flow.config, mode='both')
            check.assert_not_called()

    def test_job_expiry_does_not_cancel_next_login(self):
        first = self.flow.process = Mock()
        first.poll.return_value = None
        self.flow.owner = 'owner'
        self.flow.matrix = ['1']
        with self.assertRaises(RuntimeError):
            self.flow.begin('other')
        with self.assertRaises(RuntimeError):
            self.flow.start(Mock())
        self.flow._expire(first)
        first.kill.assert_called_once()
        self.assertIsNone(self.flow.matrix)
        self.assertEqual(self.flow.status('owner')['state'], 'expired')
        second = self.flow.process = Mock()
        self.flow._expire(first)
        second.kill.assert_not_called()

    def test_cli_stream_to_admin_and_cancel(self):
        fake = "import sys,time;sys.stderr.reconfigure(encoding='utf-8');print(('█'*41+'\\n')*2+('█'*5+'▄'*31+'█'*5+'\\n')*18+'▀'*41,file=sys.stderr,flush=True);time.sleep(10)"
        with patch.object(tg.operator_monitor, 'snapshot', return_value={'running':False}), \
                patch.object(tg, 'command', return_value=[sys.executable, '-c', fake]), \
                patch.object(tg, 'authorized', return_value=False):
            self.flow.begin('owner')
            self.addCleanup(self.flow.cancel, 'owner')
            for _ in range(60):
                if self.flow.status('owner')['state'] != 'connecting':
                    break
                time.sleep(.05)
            self.assertEqual(len(self.flow.status('owner')['matrix']), 41)
            self.assertEqual(self.flow.status('other'), {'state':'idle'})
            child = self.flow.process
            self.flow.cancel('owner')
            self.assertIsNotNone(child.poll())
            self.assertIsNone(self.flow.matrix)

    def test_success_requires_independent_account_check(self):
        for verified in (False, True):
            child = self.flow.process = Mock(stderr=io.StringIO(''))
            child.wait.return_value = 0
            self.flow.owner = 'owner'
            self.flow.frame_time = time.monotonic()
            with patch.object(tg, 'authorized', return_value=verified):
                self.flow._read(['fake'], child, Mock())
            self.assertEqual(self.flow.state, 'ready' if verified else 'error')
            self.assertIsNone(self.flow.process)
