"""Offline tests for panel passwords, roles, read receipts, and audit history."""
import io
import json
import tempfile
import time
from contextlib import closing
import unittest
from unittest.mock import patch
from pathlib import Path

import operator_auth as auth
import operator_notifications as notifications
import operator_web as web
from review_notify import NotificationOutbox
import test_operator_list as fixtures


class UserStoreTests(unittest.TestCase):
    def test_hashes_are_salted_and_passwords_are_not_saved(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "users.json"
            auth.write_users(path, {"root": ("admin", "admin-password"), "i": ("readonly", "view-password")})
            raw = path.read_text(encoding="utf-8")
            self.assertNotIn("admin-password", raw)
            store = auth.UserStore.load(path)
            self.assertEqual(store.verify("root", "admin-password"), {"username": "root", "role": "admin"})
            self.assertEqual(store.verify("i", "view-password"), {"username": "i", "role": "readonly"})
            self.assertIsNone(store.verify("root", "wrong"))
            self.assertIsNone(store.verify("missing", "admin-password"))
            with self.assertRaises(FileExistsError):
                auth.write_users(path, {"root": ("admin", "replacement")})


class PanelRoleTests(unittest.TestCase):
    def setUp(self):
        self.data = fixtures.OperatorListTests()
        self.addCleanup(self.data.doCleanups)
        self.data.setUp()
        self.data.vendors([55])
        self.data.buyers()
        self.directory = web.Directory(self.data.config)
        self.app = web.Panel(self.directory, auth.UserStore({
            "root": {"role": "admin", "salt": b"a" * 16, "expected": auth._derive("admin-pass", b"a" * 16), "iterations": auth.ITERATIONS},
            "admin": {"role": "admin", "salt": b"b" * 16, "expected": auth._derive("admin-pass", b"b" * 16), "iterations": auth.ITERATIONS},
            "i": {"role": "readonly", "salt": b"c" * 16, "expected": auth._derive("view-pass", b"c" * 16), "iterations": auth.ITERATIONS},
        }))

    def request(self, path, body=None, cookie="", csrf="", status=200):
        headers = {}
        def start(line, values):
            headers.update(values)
            headers["status"] = int(line.split()[0])
        env = {"PATH_INFO": "/api/" + path,
               "HTTP_HOST": "localhost:8765",
               "HTTP_COOKIE": cookie,
               "HTTP_X_CSRF": csrf,
               "HTTP_X_PANEL": "1",
               "REQUEST_METHOD": "GET" if body is None else "POST",
               "CONTENT_LENGTH": str(len(body or b"")),
               "wsgi.input": io.BytesIO(body or b"")}
        result = b"".join(self.app(env, start))
        self.assertEqual(headers["status"], status, path)
        payload = json.loads(result)
        if status == 200 and (path.startswith("statistics") or path.startswith("group-rank/")):
            deadline = time.monotonic() + 20
            while payload.get("_cache", {}).get("ready") is not True or payload["_cache"].get("stale"):
                if time.monotonic() >= deadline:
                    self.fail(f"{path} snapshot did not become current: {payload.get('_cache')}")
                time.sleep(0.01)
                result = b"".join(self.app(env, start))
                payload = json.loads(result)
        return payload, headers

    def login(self, username, password):
        payload = json.dumps({"username": username, "password": password}).encode()
        response, headers = self.request("login", payload)
        cookie = headers["Set-Cookie"].split(";", 1)[0]
        people, _ = self.request("people", cookie=cookie)
        return cookie, people["csrf"], people

    def test_unicode_credentials_and_invalid_input(self):
        password = '通行证' * 60
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'users.json'
            with patch.object(auth.getpass, 'getpass', side_effect=[password, password, 'invalid', 'invalid']), patch('builtins.print'):
                auth.initialize(path)
            self.app = web.Panel(self.directory, auth.UserStore.load(path))
            self.assertEqual(self.login('admin', password)[2]['user']['role'], 'admin')
            self.assertIsNone(self.app.user_store.verify('i', ''))
            self.assertIsNone(self.app.user_store.verify('i', 'x' * 1025))

    def test_readonly_role_is_enforced_by_server(self):
        cookie, csrf, data = self.login("i", "view-pass")
        self.assertEqual(data["user"], {"username": "i", "role": "readonly"})
        number = data["people"][0]["number"]
        self.request(f"people/{number}/contact", b"", cookie, csrf, 403)
        self.request("people/bulk", json.dumps({"numbers": [number], "action": "contact"}).encode(), cookie, csrf, 403)
        self.request("audit", cookie=cookie, status=403)
        self.request("notifications", b"daily", cookie, csrf, 403)
        self.request("runtime/models", b"{}", cookie, csrf, 403)
        for path in ("statistics/30", "statistics/all"):
            stats, _ = self.request(path, cookie=cookie)
            self.assertTrue(stats['groups'])
            self.assertEqual({g['name'] for g in stats['groups']}, {'群名已隐藏'})

    def test_notification_reads_are_per_admin_and_audited(self):
        with closing(NotificationOutbox(self.data.config.outbox)) as box:
            notifications.prepare(box.db)
            box.db.execute("INSERT INTO panel_events(report,peer,lane,important,created) VALUES('test-event','55','up',0,100)")
        root_cookie, root_csrf, root = self.login("root", "admin-pass")
        admin_cookie, admin_csrf, admin = self.login("admin", "admin-pass")
        event_id = self.request("notifications", cookie=root_cookie)[0]["events"][0]["id"]
        before, _ = self.request("notifications", cookie=root_cookie)
        result, _ = self.request("notifications", f"read:{event_id}".encode(), root_cookie, root_csrf)
        self.assertEqual(result["unread"], before["unread"] - 1)
        self.assertEqual(result["events"][0]["readBy"], ["root"])
        self.assertTrue(result["events"][0]["seen"])
        admin_before, _ = self.request("notifications", cookie=admin_cookie)
        result, _ = self.request("notifications", cookie=admin_cookie)
        self.assertEqual(result["unread"], admin_before["unread"])
        self.assertFalse(result["events"][0]["seen"])
        self.assertEqual(result["events"][0]["readBy"], ["root"])
        result, _ = self.request("notifications", f"read:{event_id}".encode(), admin_cookie, admin_csrf)
        self.assertEqual(result["events"][0]["readBy"], ["admin", "root"])
        audit, _ = self.request("audit", cookie=root_cookie)
        self.assertTrue(any(row["username"] == "root" and row["action"] == "notification.read" for row in audit["events"]))
        self.assertTrue(any(row["username"] == "admin" and row["action"] == "notification.read" for row in audit["events"]))


    def test_notification_multi_read_marks_only_selected_events_per_account(self):
        with closing(NotificationOutbox(self.data.config.outbox)) as box:
            notifications.prepare(box.db)
            box.db.executemany(
                "INSERT INTO panel_events(report,peer,lane,important,created) VALUES(?, '55', 'up', 0, 100)",
                [('bulk-one',), ('bulk-two',), ('bulk-three',)])
        cookie, csrf, _ = self.login('root', 'admin-pass')
        before, _ = self.request('notifications', cookie=cookie)
        unread_ids = [event['id'] for event in before['events'] if not event['seen']]
        selected = unread_ids[:2]
        self.assertEqual(len(selected), 2)
        result, _ = self.request('notifications', f"read:{selected[0]},{selected[1]}".encode(), cookie, csrf)
        states = {event['id']: event['seen'] for event in result['events']}
        self.assertTrue(all(states[event_id] for event_id in selected))
        self.assertTrue(any(not seen for event_id, seen in states.items() if event_id not in selected))
        self.assertEqual(result['unread'], before['unread'] - 2)
        audit, _ = self.request('audit', cookie=cookie)
        read_ids = {row['resource'] for row in audit['events'] if row['action'] == 'notification.read'}
        self.assertTrue({str(event_id) for event_id in selected}.issubset(read_ids))

    def test_notification_read_actions_reject_duplicates_and_oversize_batches(self):
        self.login('root', 'admin-pass')
        self.assertFalse(notifications.valid_action('read:1,1'))
        self.assertFalse(notifications.valid_action('read:' + ','.join(str(i) for i in range(1, 102))))
        self.assertTrue(notifications.valid_action('read:' + ','.join(str(i) for i in range(1, 101))))

    def test_readonly_receipt_does_not_count_as_admin_read(self):
        with closing(NotificationOutbox(self.data.config.outbox)) as box:
            notifications.prepare(box.db)
            box.db.execute("INSERT INTO panel_events(report,peer,lane,important,created) VALUES('test-event','55','up',0,100)")
        cookie, csrf, _ = self.login("i", "view-pass")
        event_id = self.request("notifications", cookie=cookie)[0]["events"][0]["id"]
        before, _ = self.request("notifications", cookie=cookie)
        result, _ = self.request("notifications", f"read:{event_id}".encode(), cookie, csrf)
        self.assertEqual(result["unread"], before["unread"] - 1)
        self.assertNotIn("readBy", result["events"][0])
        admin_cookie, _, _ = self.login("root", "admin-pass")
        admin_before, _ = self.request("notifications", cookie=admin_cookie)
        result, _ = self.request("notifications", cookie=admin_cookie)
        self.assertEqual(result["unread"], admin_before["unread"])
        self.assertEqual(result["events"][0]["readBy"], [])


if __name__ == "__main__":
    unittest.main()
