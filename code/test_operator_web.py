import io
import json
import time
import threading
import unittest
from unittest.mock import patch

import operator_web as web
import test_operator_list as fixtures


class PanelTests(unittest.TestCase):
    def setUp(self):
        self.data = fixtures.OperatorListTests()
        self.addCleanup(self.data.doCleanups)
        self.data.setUp()
        self.data.vendors([55, 56])
        self.data.buyers()
        self.directory = web.Directory(self.data.config)
        self.app = web.Panel(self.directory, 'test-code')
        self.cookie = self.csrf = ''
        for name, value in [('command', ['fake-tg']), ('authorized', True)]:
            stub = patch.object(web.operator_telegram_login, name, return_value=value)
            stub.start()
            self.addCleanup(stub.stop)

    def request(self, path, status=200, body=None, **extra):
        response = {}
        def start(line, headers):
            response.update(headers)
            response['status'] = int(line.split()[0])
        env = dict(PATH_INFO='/api/' + path, HTTP_HOST='panel.example.org', HTTP_COOKIE=self.cookie,
                   HTTP_X_CSRF=self.csrf, HTTP_X_PANEL='1', REQUEST_METHOD='GET' if body is None else 'POST',
                   CONTENT_LENGTH=str(len(body or b'')), **{'wsgi.input': io.BytesIO(body or b'')})
        env.update(extra)
        result = b''.join(self.app(env, start))
        self.assertEqual(response['status'], status, path)
        self.assertEqual(response['Cache-Control'], 'no-store')
        if 'Set-Cookie' in response:
            cookie = response['Set-Cookie']
            for flag in ('HttpOnly', 'SameSite=Strict', 'Secure'):
                self.assertIn(flag, cookie)
            self.cookie = cookie.split(';')[0]
        self.headers = response
        payload = json.loads(result)
        if status == 200 and (path.startswith('statistics') or path.startswith('group-rank/')):
            deadline = time.monotonic() + 20
            while payload.get('_cache', {}).get('ready') is not True or payload['_cache'].get('stale'):
                if time.monotonic() >= deadline:
                    self.fail(f'{path} snapshot did not become current: {payload.get("_cache")}')
                time.sleep(0.01)
                result = b''.join(self.app(env, start))
                payload = json.loads(result)
        return payload

    def login(self):
        self.request('login', body=b'test-code')
        result = self.request('people')
        self.csrf = result['csrf']
        self.assertFalse(result['running'])
        return result['people']

    def test_qr_only_in_requesting_admin_session_and_no_start_without_login(self):
        self.request('telegram/begin', 401, b'')
        self.login()
        self.request('telegram/begin', 403, b'', HTTP_X_CSRF='bad')
        self.request('telegram/status', 403)
        with patch.object(web.operator_telegram_login, 'authorized', return_value=False), \
                patch.object(web.operator_runtime_control, 'start') as launch:
            for path, body in [('runtime/start', b''), ('runtime/control', b'{"action":"start","mode":"both"}')]:
                self.assertTrue(self.request(path, body=body)['loginRequired'])
            launch.assert_not_called()
        self.assertEqual(self.request('telegram/begin', body=b'')['state'], 'ready')
        owner = self.cookie, self.csrf
        flow = self.app.telegram
        flow.owner = self.cookie.split('=', 1)[1]
        flow.state, flow.matrix, flow.frame_time = 'scan', ['001'], web.time.monotonic()
        self.assertEqual(self.request('telegram/status', body=b'')['matrix'], ['001'])
        self.login()
        self.assertEqual(self.request('telegram/status', body=b''), {'state':'idle'})
        self.request('telegram/cancel', body=b'')
        self.assertIsNotNone(flow.matrix)
        self.cookie, self.csrf = owner
        self.request('logout', body=b'')
        self.assertIsNone(flow.matrix)

    def test_jev_limits_save_without_restart_and_reject_invalid_values(self):
        self.login()
        defaults = self.request('runtime/config')['settings']
        self.assertEqual(defaults['jev_workers'], web.runtime.JEV_DEFAULT_WORKERS)
        self.assertEqual(defaults['jev_rate_per_minute'], web.runtime.JEV_DEFAULT_RATE_PER_MINUTE)
        update = {"jev_workers": 23, "jev_rate_per_minute": 2400}
        saved = self.request('runtime/config', body=json.dumps(update).encode())
        self.assertFalse(saved['restartRequired'])
        self.assertTrue(saved['jevLimitsChanged'])
        self.assertEqual(saved['settings']['jev_workers'], 23)
        self.assertEqual(saved['settings']['jev_rate_per_minute'], 2400)
        self.assertEqual(saved['settings']['jev_rate_per_minute'] / 60, 40)

        persisted = web.runtime.load_runtime_settings(self.data.config.data, self.data.config.groups)
        self.assertEqual(persisted['jev_workers'], 23)
        self.assertEqual(persisted['jev_rate_per_minute'], 2400)
        for invalid in ({"jev_workers": True}, {"jev_workers": 0}, {"jev_workers": 51},
                        {"jev_rate_per_minute": 0}, {"jev_rate_per_minute": 4801},
                        {"jev_rate_per_minute": float('nan')}):
            with self.subTest(invalid=invalid):
                result = self.request('runtime/config', 400, body=json.dumps(invalid).encode())
                self.assertIn('error', result)

    def test_admin_can_read_and_update_model_configuration_without_returning_keys(self):
        self.login()
        payload = {
            'jev_endpoint': 'https://jev.example/v1/systemone', 'jev_model': 'jev-next',
            'jev_api_key': 'apikey-test-1234', 'model_review_endpoint': 'https://review.example/v1',
            'model_review_model': 'deepseek-test', 'model_review_api_key': 'sk-review-5678'}
        secret_path = patch.object(web.runtime, 'runtime_secrets_path', return_value=self.data.config.data / 'test-secrets.json')
        secret_path.start()
        self.addCleanup(secret_path.stop)
        result = self.request('runtime/config', body=json.dumps(payload).encode())
        self.assertTrue(result['restartRequired'])
        self.assertEqual(result['secrets']['jev_api_key']['tail'], '1234')
        self.assertNotIn('apikey-test-1234', json.dumps(result))
        self.assertNotIn('sk-review-5678', json.dumps(result))
        saved_settings = web.runtime.load_runtime_settings(self.data.config.data, self.data.config.groups)
        self.assertEqual(saved_settings['jev_endpoint'], payload['jev_endpoint'])
        self.assertEqual(saved_settings['model_review_model'], payload['model_review_model'])
        saved = web.runtime.load_runtime_secrets(self.data.config.data.parent)
        self.assertEqual(saved['TYPESAFE_API_KEY'], 'apikey-test-1234')
        self.assertEqual(saved['MODEL_REVIEW_API_KEY'], 'sk-review-5678')
        self.request('runtime/config', 403, body=json.dumps(payload).encode(), HTTP_X_CSRF='bad')

    def test_admin_model_listing_and_fallback_configuration(self):
        self.login()
        endpoint = 'https://review.example/v1/chat/completions'
        payload = json.dumps({'endpoint':endpoint, 'provider':'primary'}).encode()
        self.request('runtime/models', 403, body=payload, HTTP_X_CSRF='bad')
        self.request('runtime/models', 400, body=payload)
        settings = {'model_review_endpoint':endpoint, 'model_review_model':'primary', 'model_review_fallback_endpoint':'https://backup.example/v1', 'model_review_fallback_model':'spare'}
        with patch.object(web.runtime, 'runtime_secrets_path', return_value=self.data.config.data / 'secrets.json'):
            self.request('runtime/config', body=json.dumps(settings | {'model_review_api_key':'demo-secret','model_review_fallback_api_key':'backup-secret'}).encode())
            self.assertEqual(self.request('runtime/config')['settings']['model_review_fallback_model'], 'spare')
            view = self.request('runtime/config', body=b'{"model_review_model":"spare"}')
            self.assertNotIn('backup-secret', str(view))
            self.assertEqual(view['secrets']['model_review_fallback_api_key']['tail'], 'cret')
            self.request('runtime/config', 400, body=b'{"model_review_fallback_endpoint":"https://other.example"}')
            self.request('runtime/config', 400, body=b'{"model_review_fallback_api_key":"demo-secret"}')
            self.request('runtime/config', 400, body=b'{"model_review_fallback_endpoint":"http://review.example/v2","model_review_fallback_api_key":"new-key"}')
            self.request('runtime/config', 400, body=b'{"model_review_endpoint":"https://new.example"}')
            with patch.object(web.urllib.request, 'build_opener') as build:
                self.request('runtime/models', 400, body=b'{"endpoint":"https://new.example","provider":"primary"}')
                self.request('runtime/models', 400, body=json.dumps({'provider':'fallback','endpoint':endpoint}).encode())
                self.request('runtime/models', 400, body=b'{"endpoint":"https://backup.example/v1"}')
                build.assert_not_called()
                opener = build.return_value.open
                opener.return_value.__enter__.return_value.read.return_value = b'{"data":[{"id":"z"},{"id":"a"},{"id":"z"},{"id":"demo-secret"}]}'
                self.assertEqual(self.request('runtime/models', body=payload), {'models':['a','z']})
                request = opener.call_args.args[0]
                self.assertEqual(request.full_url, 'https://review.example/v1/models')
                self.assertEqual(request.get_header('Authorization'), 'Bearer demo-secret')
                opener.return_value.__enter__.return_value.read.return_value = b'{"data":[{"id":"spare"},{"id":"backup-secret"}]}'
                backup = b'{"provider":"fallback","endpoint":"https://backup.example/v1"}'
                self.assertEqual(self.request('runtime/models', body=backup), {'models':['spare']})
                request = opener.call_args.args[0]
                self.assertEqual(request.full_url, 'https://backup.example/v1/models')
                self.assertEqual(request.get_header('Authorization'), 'Bearer backup-secret')
                opener.side_effect = OSError('demo-secret')
                failed = self.request('runtime/models', 400, body=payload)
                self.assertNotIn('demo-secret', str(failed))
            self.request('runtime/config', body=b'{"model_review_fallback_model":"","model_review_fallback_endpoint":""}')
            self.assertNotIn('MODEL_REVIEW_FALLBACK_API_KEY', web.runtime.load_runtime_secrets(self.data.config.data.parent))
            self.assertEqual(self.request('runtime/config')['settings']['model_review_fallback_model'], '')

    def test_shared_model_url_keeps_separate_keys_on_save_and_model_listing(self):
        self.login()
        endpoint = 'https://review.example/v1'
        settings = {'model_review_endpoint': endpoint, 'model_review_model': 'same',
                    'model_review_fallback_endpoint': endpoint, 'model_review_fallback_model': 'same',
                    'model_review_api_key': 'main-test', 'model_review_fallback_api_key': 'backup-test'}
        with patch.object(web.runtime, 'runtime_secrets_path', return_value=self.data.config.data / 'secrets.json'):
            view = self.request('runtime/config', body=json.dumps(settings).encode())
            self.assertEqual(view['settings']['model_review_fallback_endpoint'], endpoint)
            for update in ({'model_review_api_key': ' backup-test '},
                           {'model_review_fallback_api_key': 'main-test'},
                           {'model_review_api_key': 'new-test', 'model_review_fallback_api_key': 'new-test'}):
                result = self.request('runtime/config', 400, body=json.dumps(update).encode())
                self.assertIn('不能相同', result['error'])
            self.request('runtime/config', 400, body=b'{"clear_model_review_key":true}')
            with patch.object(web.urllib.request, 'build_opener') as build:
                send = build.return_value.open
                send.return_value.__enter__.return_value.read.return_value = b'{"data":[{"id":"same"}]}'
                for role, key in [('primary', 'main-test'), ('fallback', 'backup-test')]:
                    payload = json.dumps({'provider': role, 'endpoint': endpoint}).encode()
                    self.assertEqual(self.request('runtime/models', body=payload), {'models': ['same']})
                    request = send.call_args.args[0]
                    self.assertEqual(request.full_url, endpoint + '/models')
                    self.assertEqual(request.get_header('Authorization'), 'Bearer ' + key)

    def test_runtime_policy_is_readonly_and_redacts_credentials(self):
        self.login()
        settings = {'threshold': 0.63, 'context': 12, 'jev_model': 'jev-current',
                    'model_review_model': 'review-current', 'model_review_api_key': 'must-not-leak'}
        with patch.object(web.runtime, 'load_runtime_settings', return_value=settings):
            payload = self.request('runtime/policy')
        self.assertEqual(payload['version'], 'ccmax-evidence-v3')
        self.assertIn('CCmax', ' '.join(payload['upstream']['include']))
        self.assertEqual(payload['upstream']['threshold'], 0.63)
        self.assertEqual(payload['downstream']['contextMessages'], 12)
        self.assertEqual(payload['upstream']['contextMessages'], 20)
        self.assertIn('upstream_intent_score > 0.63', payload['upstream']['review'])
        self.assertIn('purchase_intent_score > 0.63', payload['downstream']['review'])
        self.assertEqual(payload['models'], {'jev': 'jev-current', 'review': 'review-current'})
        self.assertNotIn('must-not-leak', json.dumps(payload))
        self.assertNotIn('api-key', json.dumps(payload).lower())

    def test_policy_never_displays_profile_or_secret_as_model(self):
        self.login()
        settings = {'model_review_target_profile': 'private-notes', 'jev_model': 'sk-not-a-real-secret'}
        with patch.object(web.runtime, 'load_runtime_settings', return_value=settings):
            payload = self.request('runtime/policy')
        self.assertEqual(payload['models'], {'jev': '未提供', 'review': '未提供'})

    def test_status_distinguishes_saved_settings_from_worker_and_reports_jev_recovery(self):
        self.login()
        cfg = self.data.config
        lock = web.runtime.InstanceLock(cfg.lock)
        self.assertTrue(lock.acquire())
        self.addCleanup(lock.release)
        web.runtime.write_status(cfg, analysis_pipelines={'upstream':True, 'downstream':False},
                                 upstream={'failed':1}, policy_version=web.runtime.POLICY_VERSION)
        web.operator_runtime_control.set_mode(cfg, 'both')
        with self.data.pipeline.db as db:
            db.execute("""UPDATE upstream_review_queue SET score=NULL, status='pending', screened_at=NULL,
                         last_error='HTTP 401 API key expired confidential', updated_at=CURRENT_TIMESTAMP""")
        result = self.request('status')
        self.assertEqual(result['policyVersion'], web.runtime.POLICY_VERSION)
        self.assertTrue(result['analysis_pipelines']['downstream'])
        self.assertFalse(result['reportedMode']['downstream'])
        self.assertIn('401', str(result['issues']))
        self.assertNotIn('confidential', str(result))
        with self.data.pipeline.db as db:
            db.execute("UPDATE upstream_review_queue SET screened_at=CURRENT_TIMESTAMP WHERE sender_peer='55'")
        self.assertNotIn('401', str(self.request('status')['issues']))

    def test_admin_can_request_bot_start_and_readonly_cannot(self):
        self.login()
        with patch.object(web.operator_runtime_control, 'start', return_value=(202, {
                'started': True, 'message': '启动请求已发送。'})) as start:
            result = self.request('runtime/start', 202, b'')
        self.assertTrue(result['started'])
        start.assert_called_once_with(self.directory.config)

        salt = b"r" * 16
        store = web.operator_auth.UserStore({'i': {'role': 'readonly', 'salt': salt,
            'expected': web.operator_auth._derive('readonly-test', salt, 100_000), 'iterations': 100_000}})
        self.app = web.Panel(self.directory, store)
        self.request('login', body=json.dumps({'username': 'i', 'password': 'readonly-test'}).encode())
        self.csrf = self.request('people')['csrf']
        with patch.object(web.operator_runtime_control, 'start') as start:
            self.request('runtime/start', 403, b'')
        for name in ('begin', 'status', 'cancel'):
            self.request('telegram/' + name, 403, b'')
        start.assert_not_called()

    def test_runtime_control_supports_admin_modes_and_rejects_readonly(self):
        self.login()
        payload = json.dumps({'action': 'mode', 'mode': 'upstream'}).encode()
        with patch.object(web.operator_runtime_control, 'set_mode', return_value={
                'upstream_enabled': True, 'downstream_enabled': False}) as set_mode:
            result = self.request('runtime/control', 200, payload)
        self.assertEqual(result['mode'], 'upstream')
        set_mode.assert_called_once_with(self.directory.config, 'upstream')

        salt = b"s" * 16
        store = web.operator_auth.UserStore({'i': {'role': 'readonly', 'salt': salt,
            'expected': web.operator_auth._derive('readonly-test', salt, 100_000), 'iterations': 100_000}})
        self.app = web.Panel(self.directory, store)
        self.request('login', body=json.dumps({'username': 'i', 'password': 'readonly-test'}).encode())
        self.csrf = self.request('people')['csrf']
        with patch.object(web.operator_runtime_control, 'stop') as stop:
            self.request('runtime/control', 403, json.dumps({'action': 'stop'}).encode())
        stop.assert_not_called()

    def test_runtime_control_rejects_invalid_payload_and_applies_start_mode(self):
        self.login()
        self.request('runtime/control', 400, b'{"action":"mode"}')
        with patch.object(web.operator_runtime_control, 'start', return_value=(202, {
                'started': True, 'message': 'started'})) as start:
            self.request('runtime/control', 202, json.dumps({'action': 'start', 'mode': 'downstream'}).encode())
        start.assert_called_once_with(self.directory.config, mode='downstream')

    def test_readonly_hides_telegram_identity_and_group_metadata(self):
        salt = b"r" * 16
        expected = web.operator_auth._derive('readonly-test', salt, 100_000)
        store = web.operator_auth.UserStore({'i': {'role': 'readonly', 'salt': salt,
                                                    'expected': expected, 'iterations': 100_000}})
        target_number = next(p['number'] for p in self.directory.listing()['people'] if p['username'] == 'real_buyer')
        self.app = web.Panel(self.directory, store)
        self.request('login', body=json.dumps({'username': 'i', 'password': 'readonly-test'}).encode())
        listing = self.request('people')
        self.csrf = listing['csrf']
        person = next(p for p in listing['people'] if p['number'] == target_number)
        self.assertTrue(person['name'])
        self.assertNotIn('real_buyer', json.dumps(listing, ensure_ascii=False))
        detail = self.request(f"people/{person['number']}")
        self.assertEqual(detail['username'], '')
        self.assertTrue(detail['sources'])
        self.assertTrue(all(s['group'] == '' and s['link'] == '' for s in detail['sources']))
        serialized = json.dumps(detail, ensure_ascii=False)
        self.assertNotIn('real_buyer', serialized)
        self.assertNotIn('资源群', serialized)
        self.assertNotIn('t.me/', serialized)
        ref = next((s['ref'] for s in detail['sources'] if s['ref']), None)
        if ref:
            context = self.request(f"people/{person['number']}/context/{ref}")
            self.assertNotIn('资源群', json.dumps(context, ensure_ascii=False))
            self.assertNotIn('real_buyer', json.dumps(context, ensure_ascii=False))
        stats = self.request('statistics')
        self.assertTrue(all(g['name'] == '群名已隐藏' for g in stats['groups']))

    def test_tunnel_enforces_browser_https_before_login(self):
        self.app = web.Panel(self.directory, 'test-code', 'panel.example.org')
        http = {'HTTP_CF_VISITOR': '{"scheme":"http"}'}
        https = {'HTTP_CF_VISITOR': '{"scheme":"https"}'}
        self.request('', 308, PATH_INFO='/', **http)
        self.assertEqual(self.headers['Location'], 'https://panel.example.org/')
        self.request('login', 403, b'test-code', **http)
        self.request('login', 403, b'test-code')
        self.request('login', 403, b'test-code', HTTP_CF_VISITOR='broken')
        self.request('login', 403, b'test-code', HTTP_HOST='unrelated.example.org', **https)
        self.assertFalse(self.app.sessions)
        self.request('login', 200, b'test-code', **https)
        self.assertIn('Strict-Transport-Security', self.headers)
        self.request('people', 200, **https)
        self.request('status', 401, HTTP_HOST='127.0.0.1:8765', HTTP_COOKIE='')

    def test_login_logout_and_expiry(self):
        for path in ('people', 'people/1', 'status'):
            self.request(path, 401)
        self.request('people/1/contact', 401, b'')
        self.request('login', 403, b'test-code', HTTP_X_PANEL='')
        self.request('login', 400, b'x', CONTENT_LENGTH='-1')
        self.request('login', 400, b'x', CONTENT_LENGTH='oops')
        self.login()
        self.request('people/1/contact', 403, b'', HTTP_X_CSRF='bad')
        self.request('people/1/contact', 404)
        self.request('people/999/contact', 404, b'')
        self.request('people/1/remove', 404, b'')
        self.assertFalse(any(p['contacted'] for p in self.request('people')['people']))
        old = self.cookie
        self.request('logout', body=b'')
        self.request('people', 401, HTTP_COOKIE=old)
        self.login()
        with patch.object(web.time, 'monotonic', return_value=web.time.monotonic()+43201):
            self.request('people', 401)

    def test_notification_privacy_and_read_state(self):
        self.request('notifications', 401)
        self.login()
        self.request('notifications', 403, b'web', HTTP_X_CSRF='bad')
        self.request('notifications', 400, b'invalid')
        result = self.request('notifications', body=b'web')
        self.assertEqual(result['mode'], 'web')
        self.assertTrue(result['unread'])
        self.assertNotIn('sender_peer', json.dumps(result))
        self.assertTrue(all(e['number'] for e in result['events']))
        mid = result['events'][0]['id']
        self.assertEqual(self.request('notifications', body=f'read:{mid}'.encode())['unread'], result['unread']-1)
        self.data.vendors([600], mid=70)
        self.assertEqual(self.request('notifications', body=f'through:{mid}'.encode())['unread'], 1)
        self.assertEqual(self.request('notifications')['mode'], 'web')


    def test_relay_accounts_are_hidden_from_list_detail_and_bulk_actions(self):
        self.login()
        self.data.vendors([80, 81, 82, 83])
        with self.data.pipeline.db:
            for peer, name in {
                '80': '港澳台-盗刷官key 1', '81': '亿鸿发_02',
                '82': '芒星广告代发✦', '83': '亿鸿发资源群管理员',
            }.items():
                self.data.pipeline.db.execute('UPDATE upstream_profiles SET display_name=? WHERE sender_peer=?', (name, peer))
        self.directory.version = None
        result = self.request('people')
        visible_names = {person['name'] for person in result['people']}
        self.assertEqual(result['relayHiddenCount'], 3)
        self.assertIn('亿鸿发资源群管理员', visible_names)
        self.assertFalse({'港澳台-盗刷官key 1','亿鸿发_02','芒星广告代发✦'} & visible_names)
        all_people = self.directory.load()
        hidden_numbers = [p['number'] for p in all_people.values()
                          if web.roster.is_relay_identity(p['name'], p['username'])]
        self.assertEqual(len(hidden_numbers), 3)
        for number in hidden_numbers:
            self.request(f'people/{number}', 404)
        visible = next(p for p in result['people'] if p['name'] == '亿鸿发资源群管理员')
        self.request('people/bulk', 404,
                     json.dumps({'numbers':[hidden_numbers[0], visible['number']], 'action':'contact'}).encode())
        self.assertFalse(next(p for p in self.request('people')['people'] if p['number']==visible['number'])['contacted'])
        self.assertEqual(self.data.pipeline.db.execute(
            "SELECT count(*) FROM upstream_profiles WHERE sender_peer IN ('80','81','82')").fetchone()[0], 3)

    def test_relay_notifications_filtered_before_limit_receipts_and_statistics(self):
        self.login()
        before = self.request('notifications')
        stats = self.request('statistics')
        self.data.vendors([80], mid=80)
        with self.data.pipeline.db as db:
            db.execute("UPDATE upstream_profiles SET display_name='02✦亿鸿发③' WHERE sender_peer='80'")
        with web.closing(web.NotificationOutbox(self.data.config.outbox)) as box:
            box.db.executemany("INSERT INTO panel_events(report,peer,lane,important,created) VALUES(?, '80', 'up', 0, 100)",
                               [(f'relay-{n}',) for n in range(105)])
            box.db.execute("INSERT INTO panel_events(report,peer,lane,important,created) VALUES('old', '999', 'up', 0, 100)")
        result = self.request('notifications')
        self.assertIsNone(result['events'][0]['number'])
        self.assertEqual(result['events'][1:], before['events'])
        self.assertEqual(result['unread'], before['unread'] + 1)
        latest = result['events'][0]['id']
        self.assertEqual(self.request('notifications', body=f'through:{latest}'.encode())['unread'], 0)
        with web.closing(web.NotificationOutbox(self.data.config.outbox)) as box:
            self.assertEqual(box.db.execute("SELECT count(*) FROM panel_user_receipts r JOIN panel_events e ON r.event_id=e.id WHERE e.peer='80'").fetchone()[0], 0)
        after = self.request('statistics')
        for key in ('total', 'groups', 'days'):
            self.assertEqual(after[key], stats[key])

    def test_preview_is_audited_separately_and_never_changes_contact(self):
        people = self.login()
        path = 'people/' + str(people[0]['number'])
        preview = self.request(path + '/preview')
        self.request(path + '/preview', 404, b'')
        actions = {event['action'] for event in self.request('audit')['events']}
        self.assertIn('lead.detail.preview', actions)
        self.assertNotIn('lead.detail.view', actions)
        self.assertEqual(preview, self.request(path))
        self.assertEqual(people, self.request('people')['people'])

    def test_client_cannot_suppress_access_audit_with_refresh_header(self):
        people = self.login()
        self.request('notifications', HTTP_X_PANEL_REFRESH='1')
        self.request('people/' + str(people[0]['number']), HTTP_X_PANEL_REFRESH='1')
        events = self.request('audit')['events']
        actions = {event['action'] for event in events}
        self.assertIn('notification.view', actions)
        self.assertIn('lead.detail.view', actions)

    def test_contact_write_does_not_wait_for_roster_refresh_lock(self):
        people = self.login()
        target = next(person for person in people if not person['contacted'])
        self.directory.load_lock.acquire()
        done = threading.Event()
        result = []
        worker = threading.Thread(target=lambda: (result.append(
            self.directory.person(target['number'], 'contact')), done.set()), daemon=True)
        try:
            worker.start()
            self.assertTrue(done.wait(1), 'contact write waited for a roster rebuild lock')
            self.assertEqual(result, [{'contacted': True}])
        finally:
            self.directory.load_lock.release()
        updated = self.request('people')
        self.assertTrue(next(p for p in updated['people'] if p['number'] == target['number'])['contacted'])

    def test_revision_token_changes_after_contact_update(self):
        self.request('revision', 401)
        people = self.login()
        before = self.request('revision')['revision']
        self.request(f"people/{people[0]['number']}/contact", body=b'')
        after = self.request('revision')['revision']
        self.assertNotEqual(before, after)

    def test_weekly_statistics(self):
        self.request('statistics', 401)
        self.login()
        with self.data.pipeline.db as db:
            db.execute('DELETE FROM jev_usage_requests')
            db.execute("INSERT INTO jev_usage_requests VALUES('one','model',30,4,0.003,CURRENT_TIMESTAMP)")
        result = self.request('statistics')
        self.assertEqual(len(result['days']), 7)
        self.assertEqual(result['days'][-1]['up'], 2)
        self.assertEqual(result['days'][-1]['down'], 2)
        self.assertEqual(result['total'], 3)
        self.assertEqual(result['jev']['inputs'], 30)
        self.assertNotIn('real_buyer', json.dumps(result))

    def test_statistics_ranges_and_distinct_people(self):
        self.login()
        with self.data.pipeline.db as db:
            db.execute('DELETE FROM jev_usage_requests')
            for age in (0, 29, 30, 100):
                db.execute("INSERT INTO jev_usage_requests VALUES(?, 'm', 4, 1, .002, datetime('now', ?))",
                           (str(age), f'-{age} days'))
            db.execute("UPDATE upstream_reviews SET reviewed_at=datetime('now','-10 days') WHERE sender_peer='56'")
        week = self.request('statistics')
        month = self.request('statistics/30')
        all_time = self.request('statistics/all')
        self.assertEqual([r['jev']['requests'] for r in (week, month, all_time)], [1,2,4])
        self.assertEqual([r['newPeople'] for r in (week, month, all_time)], [2,3,3])
        self.assertEqual(len(month['days']), 30)
        self.assertEqual(month['days'][-11]['up'], 1)
        self.assertEqual(month['reviewCounts']['up'], 2)
        self.assertTrue(all_time['monthly'])
        self.assertGreaterEqual(len(all_time['days']), 4)
        self.assertEqual(all_time['days'][1]['up'], 0)
        self.assertEqual(sum(d['down'] for d in all_time['days']), 2)
        self.assertEqual(all_time['days'][0]['day'], all_time['start'][:7])
        self.assertEqual(all_time['days'][-1]['day'], all_time['end'][:7])

    def test_attempt_limit_and_recovery(self):
        for _ in range(15):
            self.request('login', 401, b'wrong')
        self.request('login', 429, b'test-code')
        with patch.object(web.time, 'monotonic', return_value=web.time.monotonic()+61):
            self.request('login', body=b'test-code')

    def test_shared_contacts_and_merged_evidence(self):
        with patch.object(web.runtime, 'WebRuntime', side_effect=AssertionError('bot created')):
            people = self.login()
            self.assertEqual(len(people), 3)
            both, = [p for p in people if p['up'] and p['down']]
            self.assertEqual(both['username'], 'real_buyer')
            path = 'people/' + str(both['number'])
            detail = self.request(path)
            self.assertEqual({s['lane'] for s in detail['sources']}, {'上游', '下游'})
            self.assertIn('https://t.me/resgroup/1', [s['link'] for s in detail['sources']])
            self.assertTrue(self.request(path+'/contact', body=b'')['contacted'])
            self.assertIn('共 2 人', self.data.send('#list'))
            self.assertIn('real_buyer', self.data.send('#list 已联系'))
            self.data.send(f"恢复 {both['number']}")
            self.assertFalse(any(p['contacted'] for p in self.request('people')['people']))
            self.data.send(f"{both['number']} 已联系")
            self.assertTrue(any(p['contacted'] for p in self.request('people')['people']))
            self.assertFalse(self.request(path+'/restore', body=b'')['contacted'])
            self.assertEqual(web.Directory(self.data.config).listing()['people'], people)

    def test_inbox_group_search_and_bounded_source_context(self):
        with self.data.pipeline.db as db:
            db.executemany("INSERT INTO messages(group_peer,message_id,sender_peer,sender,text) VALUES(?,?,?,?,?)",
                [('resgroup',str(i),'399','邻居',f'消息{i}\n  sk-abcdefghijk') for i in range(30, 65)] +
                [('elsewhere','32','400','其他人','不应跨群')])
        people = self.login()
        both, = [p for p in people if p['up'] and p['down']]
        self.assertIn('资源群', both['groups'])
        self.assertTrue(both['time'])
        self.assertNotIn('full', both)
        path = 'people/' + str(both['number'])
        item = self.request(path)['sources'][0]
        self.assertIn(item['quote'], item['full'])
        route = '/context/' + item['ref']
        context = self.request(path + route)
        self.assertEqual(len(context['after']), 20)
        self.assertIn('\n  ', context['after'][0]['text'])
        self.assertNotRegex(str(context), 'abcdefghijk|不应跨群')
        other = next(p for p in people if p['number'] != both['number'])
        self.request('people/' + str(other['number']) + route, 404)
        self.request(path + route, 401, HTTP_COOKIE='')

    def test_damaged_profile_and_redacted_source(self):
        with self.data.pipeline.db as db:
            db.execute("UPDATE upstream_profiles SET current_details_json='[' WHERE sender_peer='56'")
            db.execute('UPDATE upstream_profiles SET current_details_json=? WHERE sender_peer=?', ('{"rpm":false}', '55'))
            db.execute('UPDATE upstream_reviews SET evidence=?', ('sk-abcdefghijk 13800138000 sample@example.org',))
            db.execute("UPDATE upstream_review_queue SET payload_json='null'")
        for p in self.login():
            data = self.request('people/'+str(p['number']))
            for row in data['sources']:
                if row['lane'] == '上游':
                    self.assertEqual(row['link'], '')
                    self.assertNotRegex(row['quote'], 'abcdefghijk|13800138000|example.org')

    def test_historical_only_and_bounded_sources(self):
        with self.data.pipeline.db as db:
            web.roster.set_contacts(db, {'730':'老客户'}, 'contacted')
        for i in range(35):
            self.data.vendors([56], mid=i+100)
        people = self.login()
        old, = [p for p in people if p['name']=='老客户']
        self.assertTrue(old['contacted'])
        self.request(f"people/{old['number']}/restore", body=b'')
        self.assertIn(dict(old, contacted=False), self.request('people')['people'])
        vendor, = [p for p in people if p['up'] and not p['down']]
        self.assertEqual(len(self.request(f"people/{vendor['number']}")['sources']), 30)

    def test_status_lifecycle_and_data_minimization(self):
        self.login()
        # This lifecycle test isolates status-file projection. Live database counts
        # are covered by the operator-monitor regression tests.
        live = patch.object(web.operator_monitor, '_live_queue_snapshot', return_value=None)
        live.start()
        self.addCleanup(live.stop)
        cfg = self.data.config
        self.assertEqual(self.request('status')['state'], 'offline')
        lock = web.runtime.InstanceLock(cfg.lock)
        self.assertTrue(lock.acquire())
        self.addCleanup(lock.release)
        cfg.status_file.write_text('[]', encoding='utf8')
        self.assertEqual(self.request('status')['state'], 'unknown')
        state = dict(health={'state':'healthy'}, phase='history', watch_groups={'secret-peer':{'status':'watching'}},
                     analysis_pipelines={'upstream':True, 'downstream':False}, upstream={'pending':37},
                     scan={'batch_size':20, 'jev_errors':2}, jev_backlog={'pending':0}, review={'queue':{'pending':6}})
        web.runtime.write_status(cfg, **state)
        status = self.request('status')
        self.assertEqual(status['state'], 'healthy')
        self.assertEqual((status['groups'], status['upPending'], status['reviewPending']), (1,37,6))
        self.assertIn('补读', status['phase'])
        self.assertFalse(status['downstream'])
        web.runtime.write_status(cfg, **state, poll_error='secret-token')
        status = self.request('status')
        self.assertEqual(status['state'], 'degraded')
        self.assertNotIn('secret', json.dumps(status))
        web.runtime.write_status(cfg, **state, scans_paused=True)
        self.assertEqual(self.request('status')['state'], 'paused')
        with patch.object(web.time, 'time', return_value=web.time.time()+901):
            self.assertEqual(self.request('status')['state'], 'stale')
        cfg.stop.touch()
        self.assertEqual(self.request('status')['state'], 'stopping')
        lock.release()
        self.assertEqual(self.request('status')['state'], 'stopped')
        cfg.stop.unlink()
        self.assertEqual(self.request('status')['state'], 'unexpected')

    def test_locked_checkpoint_recovers_on_next_write(self):
        cfg = self.data.config
        web.runtime.write_status(cfg, phase='history')
        with patch.object(type(cfg.status_file), 'replace', side_effect=PermissionError()):
            web.runtime.write_status(cfg, phase='screen')
        self.assertEqual(json.loads(cfg.status_file.read_text())['phase'], 'history')
        web.runtime.write_status(cfg, phase='idle')
        self.assertEqual(json.loads(cfg.status_file.read_text())['phase'], 'idle')
