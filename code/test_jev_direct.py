import unittest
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

if __name__ == '__main__':
    unittest.main()
