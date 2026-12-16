import json
import os
from pathlib import Path
import time
import unittest
from unittest.mock import patch

import operator_health as h
import test_operator_web as panel


class HealthTests(unittest.TestCase):
    def test_old_errors_new_success_and_stopped(self):
        s = dict(checked=5000, started=2000, state='degraded', running=True)
        row = dict(up=4900, down=4000, failed=4700)
        self.assertEqual(h.model_state(s, row, [dict(at=4800, state='bad')])[0], 'ok')
        row['failed'] = 4999
        self.assertEqual(h.model_state(s, row, [dict(at=4901, state='ok')])[0], 'bad')
        self.assertEqual(h.model_state(s, row, [dict(at=5000, state='ok')])[0], 'ok')
        self.assertEqual(h.model_state(s, {'down': 3100}, [])[0], 'idle')
        s['running'] = False
        self.assertEqual(h.model_state(s, row, [])[0], 'idle')
        self.assertEqual(h.telegram_state(s)[0], 'idle')
        self.assertIsNone(h.failure_reason('ValueError: upstream evidence is missing'))

    def test_validates_scores_and_review_content(self):
        cfg = dict(jev_endpoint='https://example.org/test', jev_model='jev',
                   model_review_endpoint='https://example.org/v1', model_review_model='test')
        env = dict(TYPESAFE_API_KEY='fake', MODEL_REVIEW_API_KEY='fake')
        with patch.object(h.urllib.request, 'build_opener') as opener:
            response = opener.return_value.open.return_value.__enter__.return_value
            response.read.return_value = b'{"answers":{"purchase_intent_score":{"noul":0}}}'
            self.assertEqual(h.check_model('jev', cfg, env)[0], 'ok')
            response.read.return_value = b'{"answers":{"purchase_intent_score":2}}'
            self.assertEqual(h.check_model('jev', cfg, env)[0], 'bad')
            response.read.return_value = b'{"choices":[]}'
            self.assertEqual(h.probe('primary', None, cfg, env)['state'], 'bad')
            response.read.return_value = json.dumps({'choices':[{'message':{'content':{
                'decision':'not_lead','target_fit':'no','reason':'unrelated','evidence':''}}}]}).encode()
            self.assertEqual(h.probe('primary', None, cfg, env)['state'], 'ok')

    def test_only_explicit_admin_check_calls_models_and_never_returns_errors_raw(self):
        client = panel.PanelTests()
        self.addCleanup(client.doCleanups)
        client.setUp()
        path, body = 'runtime/check', b'{"service":"llm"}'
        client.request(path, 401, body)
        client.login()
        client.request(path, 403, body, HTTP_X_CSRF='wrong')
        client.request(path, 400, b'{"service":"llm","url":"x"}')
        client.request(path, 400, b'{"service":"other"}')
        def check(target, settings, env):
            if target == 'primary':
                raise RuntimeError('review HTTP failure 503 SENSITIVE')
            return 'ok', '通过'
        with patch.object(h.web_runtime, 'load_runtime_settings', return_value={'model_review_fallback_model':'backup'}), \
             patch.object(h, 'check_model', side_effect=check) as model:
            client.request('status')
            client.request(path, body=b'{"service":"telegram"}')
            model.assert_not_called()
            rows = client.request(path, body=body)
            self.assertEqual(rows['llm']['label'], '仅备用通过')
            self.assertNotIn('SENSITIVE', json.dumps(rows))
            self.assertIn('503', rows['llm']['tests'][0]['label'])
            self.assertEqual(rows['llm']['tests'][1]['passed'], 1)
            client.request(path, 429, body)
            client.request(path, 429, b'{"service":"all"}')
            self.assertEqual(model.call_count, 2)
            client.app.health.reset()
            self.assertFalse(client.request('status')['services']['llm']['tests'])
            next(iter(client.app.sessions.values()))[2]['role'] = 'readonly'
            client.request(path, 403, body)

    @unittest.skipUnless(os.getenv('PANEL_BROWSER_TEST'), 'opt-in browser integration')
    def test_service_controls(self):
        from playwright.sync_api import sync_playwright, expect
        now = int(time.time())
        static = Path(__file__).parent / 'operator_web_static'
        calls, errors = [], []
        user = {'username':'tester', 'role':'admin'}
        def serve(route):
            path = route.request.url.removeprefix('http://panel.test/')
            if path == 'api/people':
                return route.fulfill(json={'csrf':'demo','user':user,'people':[]})
            if path == 'api/status':
                return route.fulfill(json=state)
            if path == 'api/runtime/check':
                calls.append(route.request.post_data_json['service'])
                state['services']['llm'].update(state='warn',label='仅备用通过',tests=[
                    dict(target='primary', state='bad', label='HTTP 503 · 服务暂不可用', at=now, ms=509, model='main', passed=0,total=1),
                    dict(target='fallback', state='ok', label='通过', at=now, ms=1532, model='spare', passed=1,total=1)])
                return route.fulfill(json=state['services'])
            if path.startswith('api/'):
                return route.fulfill(status=503,json={})
            return route.fulfill(path=static / (path or 'index.html'))
        with sync_playwright() as engine:
            browser = engine.chromium.launch(channel='msedge',headless=True)
            for width in (1280,390,320):
                state = dict(state='degraded',running=True,heartbeat=now,phase='正在筛选',issues=[],groups=18,
                    upstream=True, downstream=True, checked=now, services={
                    'telegram':dict(state='ok',label='收信正常',received=now),
                    'jev':dict(state='ok',label='处理正常',down=now),
                    'llm':dict(state='bad',label='最近调用失败',up=now-70)})
                page = browser.new_page(viewport={'width':width,'height':830},has_touch=width<500,reduced_motion='reduce')
                page.set_default_timeout(5000)
                page.on('pageerror',lambda error:errors.append(str(error)))
                page.route('**/*',serve)
                page.goto('http://panel.test/')
                click = page.tap if width<500 else page.click
                click('#statusTab')
                expect(page.locator('#serviceCards')).to_contain_text('最近调用失败')
                click('#checkAll')
                expect(page.locator('#serviceDetail')).to_contain_text('仅备用通过')
                self.assertEqual(calls[-1], 'all')
                for theme in ('day','night'):
                    page.evaluate("night=>document.body.classList.toggle('night',night)",theme=='night')
                    self.assertTrue(page.locator('#serviceHealth').evaluate('''el=>el.scrollWidth<=el.clientWidth+1 &&
                        el.getBoundingClientRect().right<=innerWidth && [...el.querySelectorAll('.serviceCard')].every(c=>c.scrollWidth<=c.clientWidth+1)'''))
                    if os.getenv('PANEL_PREVIEW'):
                        page.locator('#serviceHealth').screenshot(path=Path(os.environ['PANEL_PREVIEW'])/f'health-{theme}-{width}.png')
                click('.serviceCard:nth-child(2) .serviceCheck')
                expect(page.locator('#serviceDetail')).to_contain_text('JEV 初筛')
                self.assertEqual(calls[-1], 'jev')
                click('.serviceCard:nth-child(2) .serviceSummary')
                expect(page.locator('#serviceDetail')).to_be_hidden()
                page.close()
            browser.close()
        self.assertEqual(errors, [])
