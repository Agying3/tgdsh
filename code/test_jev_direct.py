import io
import unittest
import urllib.error
from email.message import Message
from unittest.mock import patch, MagicMock
import jev_classify

class DirectTests(unittest.TestCase):
    def test_direct_without_proxy(self):
        response = MagicMock()
        response.__enter__.return_value.read.return_value = b'{"answers":{}}'
        opener = MagicMock()
        opener.open.return_value = response
        with patch.object(jev_classify, 'PROXIES', []), patch('jev_classify.urllib.request.build_opener', return_value=opener) as build:
            jev_classify._request({}, 'test-key')
            self.assertEqual(build.call_args.args[0].proxies, {})
            opener.open.assert_called_once()

    def test_explicit_proxy(self):
        response = MagicMock()
        response.__enter__.return_value.read.return_value = b'{"answers":{}}'
        opener = MagicMock()
        opener.open.return_value = response
        with patch.object(jev_classify, 'PROXIES', ['http://localhost:9000']), patch('jev_classify.urllib.request.build_opener', return_value=opener) as build:
            jev_classify._request({}, 'test-key')
            self.assertEqual(build.call_args.args[0].proxies['https'], 'http://localhost:9000')

    def test_home_key_and_purchase_question(self):
        import os
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as td:
            key_path = Path(td) / '.config' / 'jev-observer' / 'api-key'
            key_path.parent.mkdir(parents=True)
            key_path.write_text('test-key', encoding='utf-8')
            with patch.dict(os.environ, {}, clear=True), patch.object(jev_classify.Path, 'home', return_value=Path(td)), patch.object(jev_classify, '_request', return_value={}) as request:
                jev_classify.classify_public('participant', 'need CCmax')
                self.assertEqual(request.call_args.args[1], 'test-key')
                self.assertIn('purchase_intent_score', request.call_args.args[0]['questions'])

class RequestRateLimiterTests(unittest.TestCase):
    def test_shared_slots_follow_rpm_and_live_reconfiguration(self):
        clock = [0.0]
        limiter = jev_classify.RequestRateLimiter(
            60, clock=lambda: clock[0], sleeper=lambda delay: clock.__setitem__(0, clock[0] + delay))
        limiter.acquire()
        self.assertEqual(clock[0], 0.0)
        limiter.acquire()
        self.assertAlmostEqual(clock[0], 1.0)

        limiter.configure(120)
        limiter.acquire()
        self.assertAlmostEqual(clock[0], 1.5)
        self.assertEqual(limiter.rate_per_minute, 120)

        limiter.configure(60)
        limiter.acquire()
        self.assertAlmostEqual(clock[0], 2.5)

    def test_rate_change_does_not_clear_shared_429_cooldown(self):
        clock = [0.0]
        limiter = jev_classify.RequestRateLimiter(
            4800, clock=lambda: clock[0], sleeper=lambda delay: clock.__setitem__(0, clock[0] + delay))
        limiter.acquire()
        limiter.cooldown(3)
        limiter.configure(2400)
        limiter.acquire()
        self.assertGreaterEqual(clock[0], 3.0)

    def test_invalid_rates_are_rejected(self):
        limiter = jev_classify.RequestRateLimiter()
        for value in (0, -1, 4801, float('nan'), float('inf')):
            with self.subTest(value=value), self.assertRaises(ValueError):
                limiter.configure(value)

    def test_429_without_retry_after_uses_shared_exponential_cooldown(self):
        clock = [0.0]
        limiter = jev_classify.RequestRateLimiter(
            4800, clock=lambda: clock[0], sleeper=lambda delay: clock.__setitem__(0, clock[0] + delay))
        failure = urllib.error.HTTPError('https://jev.example', 429, 'busy', Message(), io.BytesIO(b''))
        response = io.BytesIO(b'{"answers":{}}')
        opener = MagicMock()
        opener.open.side_effect = [failure, response]
        with patch.object(jev_classify, 'REQUEST_LIMITER', limiter), \
             patch.object(jev_classify, 'PROXIES', []), \
             patch.object(jev_classify.urllib.request, 'build_opener', return_value=opener), \
             patch.object(jev_classify.time, 'sleep', return_value=None):
            self.assertEqual(jev_classify._request({}, 'test-key'), {'answers': {}})
        self.assertGreaterEqual(clock[0], 2.0)

    def test_429_retry_after_pauses_all_requests_through_shared_limiter(self):
        clock = [0.0]
        limiter = jev_classify.RequestRateLimiter(
            4800, clock=lambda: clock[0], sleeper=lambda delay: clock.__setitem__(0, clock[0] + delay))
        headers = Message()
        headers['Retry-After'] = '3'
        failure = urllib.error.HTTPError('https://jev.example', 429, 'busy', headers, io.BytesIO(b''))
        response = io.BytesIO(b'{"answers":{}}')
        opener = MagicMock()
        opener.open.side_effect = [failure, response]
        with patch.object(jev_classify, 'REQUEST_LIMITER', limiter), \
             patch.object(jev_classify, 'PROXIES', []), \
             patch.object(jev_classify.urllib.request, 'build_opener', return_value=opener), \
             patch.object(jev_classify.time, 'sleep', return_value=None):
            self.assertEqual(jev_classify._request({}, 'test-key'), {'answers': {}})
        self.assertGreaterEqual(clock[0], 3.0)


if __name__ == '__main__':
    unittest.main()
