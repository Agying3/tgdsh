"""Exercise the operator policy with a temporary checkpoint and an offline browser."""
import os
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import operator_monitor as monitor


class PrefilterPanelTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.config = monitor.runtime.Config(root, root / 'groups.json')

    def status(self, **overrides):
        values = dict(heartbeat_at=time.time(), health={'state':'healthy'},
                      analysis_pipelines={'upstream':True, 'downstream':True},
                      upstream={'priority_mode':True}, scan={'priority_mode':False})
        monitor.runtime.write_status(self.config, **{**values, **overrides})
        with patch.object(monitor.runtime, 'InstanceLock') as lock:
            lock.return_value.acquire.return_value = False
            return monitor.snapshot(self.config)

    def test_modes_reported_not_guessed_from_depth(self):
        view = self.status(jev_backlog={'pending':9900})['prefilter']
        self.assertIs(view['upstream'], True)
        self.assertIs(view['downstream'], False)
        self.assertIsNone(self.status(scan={'priority_mode':'false'})['prefilter']['downstream'])
        self.assertIsNone(self.status(upstream={})['prefilter']['upstream'])

    def test_phase_counts_safe_and_independent(self):
        view = self.status(jev_backlog=dict(pending=51000,ready=50000,local_pending=1000,secret='no'),
                           upstream=dict(pending=333,ready=13,review_pending=320,jev_reused=-1))
        self.assertEqual(view['jevPending'],50000)
        self.assertNotIn('secret',view['queues']['downstream'])
        self.assertEqual(view['queues']['upstream']['review_pending'],320)
        self.assertIsNone(view['queues']['upstream']['jev_reused'])

    @unittest.skipUnless(os.getenv('PANEL_BROWSER_TEST'), 'opt-in browser integration')
    def test_priority_visible_and_cleared_on_disconnect(self):
        from playwright.sync_api import sync_playwright, expect
        static = Path(__file__).parent / 'operator_web_static'
        status = self.status(jev_backlog=dict(pending=50200, ready=50000, local_pending=200,
                             local_skipped=900, jev_reused=35, replayed=7804, exhausted=0, eta_minutes=90),
                             upstream=dict(priority_mode=True, local_pending=0, ready=23000, review_pending=17,
                                           seconds=130, eta_minutes=None))
        def serve(route):
            path = route.request.url.removeprefix('http://panel.test/')
            if path == 'api/people':
                return route.fulfill(json={'csrf':'test', 'user':{'role':'admin'}, 'people':[]})
            if path == 'api/runtime/policy':
                lane = {'threshold':0.5, 'contextMessages':20}
                return route.fulfill(json=dict(version='preview-' + 'v'*40, upstream=lane, downstream=lane,
                                                 models={'review':'test-' + 'x'*60}))
            if path == 'api/status' and status:
                return route.fulfill(json=status)
            if path.startswith('api/'):
                return route.fulfill(status=503, json={})
            return route.fulfill(path=static / (path or 'index.html'))
        with sync_playwright() as engine:
            browser = engine.chromium.launch(channel='msedge', headless=True)
            page = browser.new_page(viewport={'width':1280,'height':900})
            page.set_default_timeout(5000)
            page.route('**/*', serve)
            page.goto('http://panel.test/')
            page.click('#statusTab')
            expect(page.locator('.queueLane')).to_have_count(2)
            for text in ['23,000','积压未减少','50,000','约 1.5 小时','7,804']:
                expect(page.locator('#queueLanes')).to_contain_text(text)
            expect(page.locator('#prefilter li')).to_have_count(3)
            expect(page.locator('#priorityUp')).to_have_text('上游 · 优先处理已开启')
            expect(page.locator('#priorityDown')).to_have_text('下游 · 按常规顺序')
            for term in ['500 条','200 条','300 条','70%','超过 7 天']:
                expect(page.locator('#priorityRule')).to_contain_text(term)
            page.locator('.stage').first.click()
            page.locator('#stageInfo button').click()
            expect(page.locator('#policyPanel')).to_be_focused()
            for width in (1280, 820, 720, 390, 320):
                page.set_viewport_size({'width':width, 'height':850})
                for night in (False, True):
                    page.evaluate("n => document.body.classList.toggle('night',n)", night)
                    with self.subTest(width=width, night=night):
                        clipped = page.locator('#pipeline, .queueLane, .stage, #policyPanel, .paneBar, .policyCard, #policyRelay, .ruleLabel').evaluate_all('''els => els
                            .filter(el => el.scrollWidth > el.clientWidth + 1 || el.getBoundingClientRect().right > innerWidth)
                            .map(el => el.id || el.className)''')
                        self.assertEqual(clipped, [])
            for state, label in [('stale','待确认'), ('paused','已暂停'), ('stopped','未运行')]:
                status.update(state=state, running=state!='stopped')
                page.evaluate('updateStatus(true)')
                expect(page.locator('#priorityUp')).to_contain_text(label)
                expect(page.locator('.priorityLanes .on')).to_have_count(0)
            status.clear()
            page.evaluate('updateStatus(true)')
            expect(page.locator('#priorityUp')).to_contain_text('连接中断')
            expect(page.locator('#queueLanes')).to_contain_text('暂停估算')
            browser.close()
