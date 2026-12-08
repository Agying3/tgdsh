#!/usr/bin/env python3
"""Offline tests for Telethon group configuration parsing."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from telethon_collector import load_groups, load_local_env, parse_proxy


class GroupConfigTests(unittest.TestCase):
    def test_http_proxy_tuple_matches_telethon_signature(self):
        proxy = parse_proxy("http://127.0.0.1:2080")
        self.assertEqual((proxy[1], proxy[2], proxy[3], proxy[4], proxy[5]), ("127.0.0.1", 2080, None, None, True))

    def test_loads_private_env_file_without_overriding_existing_env(self):
        import os
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "env"
            path.write_text('TELEGRAM_API_ID=12345\nTELEGRAM_API_HASH="hash-value"\n', encoding="utf-8")
            path.chmod(0o600)
            with patch.dict(os.environ, {}, clear=True):
                load_local_env(path)
                self.assertEqual(os.environ["TELEGRAM_API_ID"], "12345")
                self.assertEqual(os.environ["TELEGRAM_API_HASH"], "hash-value")

    def test_rejects_world_readable_env_file(self):
        import os
        if os.name == "nt":
            self.skipTest("Windows uses ACLs instead of POSIX mode bits")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "env"
            path.write_text("TELEGRAM_API_ID=12345\\n", encoding="utf-8")
            path.chmod(0o644)
            with self.assertRaisesRegex(PermissionError, "mode 0600"):
                load_local_env(path)

    def test_deduplicates_peer_and_normalizes_username(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "groups.json"
            path.write_text(json.dumps({"groups": [
                {"peer": "-123", "username": "@public_one", "name": "one"},
                {"peer": "-123", "username": "public_duplicate", "name": "duplicate"},
                {"peer": "-456", "username": "private_group", "status": "private"},
                {"peer": "-789", "name": "missing username"},
                {"peer": "-999", "handle": "@public_two", "name": "two"}
            ]}), encoding="utf-8")
            self.assertEqual(load_groups(path), [
                {"peer": "-123", "handle": "@public_one", "name": "one"},
                {"peer": "-999", "handle": "@public_two", "name": "two"},
            ])


if __name__ == "__main__":
    unittest.main()
