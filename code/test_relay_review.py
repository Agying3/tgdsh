import sqlite3
import tempfile
import unittest
from pathlib import Path

import relay_review


class RelayReviewTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = sqlite3.connect(Path(self.tmp.name) / 'relay.sqlite3')
        self.db.row_factory = sqlite3.Row
        self.db.executescript('''
            CREATE TABLE upstream_profiles(sender_peer TEXT PRIMARY KEY, display_name TEXT);
            CREATE TABLE telegram_sender_names(sender_peer TEXT PRIMARY KEY, username TEXT);
        ''')
        self.addCleanup(self.db.close)

    def test_match_is_persisted_and_reason_is_explainable(self):
        state = relay_review.review(self.db, '80', '芒星广告代发✦', '')
        self.assertEqual(state['status'], 'candidate')
        self.assertIn('昵称', state['reason'])
        self.assertTrue(relay_review.is_hidden(self.db, '80', '芒星广告代发✦', ''))

    def test_cleared_operator_decision_overrides_future_alias_match(self):
        relay_review.review(self.db, '81', '亿鸿发_02', '')
        relay_review.set_review(self.db, '81', 'cleared', reviewer='7378507277', reason='已核实为普通客户')
        self.assertFalse(relay_review.is_hidden(self.db, '81', '亿鸿发_02', ''))

    def test_downstream_peer_is_kept_separate_from_upstream_hidden_state(self):
        self.db.execute("INSERT INTO upstream_profiles VALUES('82','港澳台-盗刷官key 1')")
        self.db.execute("INSERT INTO telegram_sender_names VALUES('82','buyer82')")
        self.db.commit()
        hidden = relay_review.hidden_peers(self.db)
        self.assertEqual(hidden, {'82'})
        self.assertTrue(relay_review.is_hidden(self.db, '82', '港澳台-盗刷官key 1', 'buyer82'))


if __name__ == '__main__':
    unittest.main()
