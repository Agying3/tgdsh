"""Run with PANEL_BROWSER_TEST=1 and Playwright + Edge installed. Uses only temporary contacts."""
import os
import json
import datetime as dt
import threading
import time
import unittest
from pathlib import Path
from wsgiref.simple_server import make_server, WSGIRequestHandler, WSGIServer

import operator_web as web
import operator_auth
import test_operator_list as fixtures


class BrowserServer(WSGIServer):
    request_queue_size = 32


class Quiet(WSGIRequestHandler):
    def log_message(self, *args):
        pass


@unittest.skipUnless(os.getenv('PANEL_BROWSER_TEST'), 'opt-in browser integration')
class BrowserTests(unittest.TestCase):
    def test_lead_summary_survives_delayed_and_failed_detail(self):
        from playwright.sync_api import sync_playwright, expect
        assets = Path(__file__).parent / 'operator_web_static'
        pending = []

        def serve(route):
            path = route.request.url.removeprefix('http://panel.test/')
            if path == 'api/session':
                return route.fulfill(json={'csrf': 'test', 'user': {'role': 'admin'}})
            if path == 'api/people':
                return route.fulfill(json={'people': [dict(number=1, name='测试联系人',
                    down=True, contacted=False, downSummary='测试采购摘要', groups=[], facts={})]})
            if path == 'api/people/1':
                pending.append(route)
                return
            if path.startswith('api/'):
                return route.fulfill(json={})
            return route.fulfill(path=assets / (path or 'index.html'))

        with sync_playwright() as engine:
            browser = engine.chromium.launch(channel='msedge', headless=True)
            page = browser.new_page()
            page.route('**/*', serve)
            with page.expect_request('**/api/people/1'):
                page.goto('http://panel.test/', wait_until='domcontentloaded')
            detail = page.locator('#detail')
            expect(detail).to_contain_text('测试联系人')
            expect(detail).to_contain_text('测试采购摘要')
            expect(detail.get_by_role('status')).to_have_text('正在加载原文和来源…')
            pending[0].fulfill(status=503, json={'error': '暂时无法读取原文'})
            expect(detail).to_contain_text('测试采购摘要')
            expect(detail.get_by_role('button', name='重试')).to_be_visible()
            with page.expect_request('**/api/people/1'):
                detail.get_by_role('button', name='重试').click()
            pending[1].fulfill(json={'notes': [['下游客户', '完整复核说明']], 'sources': [dict(
                lane='下游', group='测试来源群', quote='完整采购原文', full='完整采购原文', reason='完整复核说明')], 'fields': []})
            expect(detail).to_contain_text('完整采购原文')
            browser.close()

    def test_session_and_runtime_controls_open_before_roster_snapshot(self):
        from playwright.sync_api import sync_playwright, expect
        assets = Path(__file__).parent / 'operator_web_static'
        pending = []

        def serve(route):
            path = route.request.url.removeprefix('http://panel.test/')
            if path == 'api/session':
                return route.fulfill(json={'csrf': 'test', 'user': {'role': 'admin'}})
            if path == 'api/people':
                pending.append(route)
                return
            if path.startswith('api/'):
                return route.fulfill(json={})
            return route.fulfill(path=assets / (path or 'index.html'))

        with sync_playwright() as engine:
            browser = engine.chromium.launch(channel='msedge', headless=True)
            page = browser.new_page()
            page.route('**/*', serve)
            page.goto('http://panel.test/', wait_until='domcontentloaded')
            expect(page.locator('#statusTab')).to_be_visible()
            expect(page.locator('#sync')).to_have_text('名单加载中…')
            page.locator('#statusTab').click()
            expect(page.locator('#monitor')).to_be_visible()
            self.assertEqual(len(pending), 1)
            pending[0].fulfill(json={'people': [], '_cache': {'ready': True}})
            browser.close()

    def test_group_rank_controls_and_layout(self):
        from playwright.sync_api import sync_playwright, expect
        assets = Path(__file__).parent / 'operator_web_static'
        saved, periods = [], []
        def serve(route):
            path = route.request.url.removeprefix('http://panel.test/')
            if path == 'api/session':
                return route.fulfill(json={'csrf':'test', 'user':{'role':'admin'}})
            if path == 'api/people':
                return route.fulfill(json={'csrf':'test', 'user':{'role':'admin'}, 'people':[]})
            if path == 'api/group-grade':
                saved.append(route.request.post_data_json)
                return route.fulfill(json={})
            if path.startswith('api/group-rank/'):
                periods.append(path.split('/')[-1])
                row = dict(group='first',name='资源讨论组' * 8, messages=18000, targets=22, up=18, down=4,
                           completed=17600, doneUp=17600, doneDown=None, pending=15, inputs=20000000,
                           skippedUp=13000, skippedDown=0, auto='B', grade='B', manual=None)
                return route.fulfill(json=dict(groups=[row,dict(row,group='other',name='测试群')],unassigned=10,outside=0,
                                               _cache={'ready':True,'stale':False,'refreshing':False}))
            if path.startswith('api/'):
                return route.fulfill(status=503,json={})
            return route.fulfill(path=assets / (path or 'index.html'))
        with sync_playwright() as engine:
            browser = engine.chromium.launch(channel='msedge', headless=True)
            page = browser.new_page()
            page.set_default_timeout(5000)
            page.route('**/*', serve)
            page.goto('http://panel.test/')
            page.click('#groupsTab')
            page.get_by_text('群聊价值排行',exact=True).click()
            expect(page.locator('.gradeCard')).to_have_count(2)
            for width in [1280,320]:
                page.set_viewport_size({'width':width,'height':740})
                for night in [False,True]:
                    page.evaluate("dark => document.body.classList.toggle('night',dark)", night)
                    page.locator('.groupRank summary').click()
                    for target in ['#content','.groupRank','.gradeCard']:
                        self.assertTrue(page.locator(target).first.evaluate('e => e.scrollWidth <= e.clientWidth+1'),target)
                    page.locator('.gradeControls').first.get_by_text('C', exact=True).click()
                    expect(page.locator('.gradeBadge').last).to_have_text('C')
                    page.locator('.gradeControls').last.get_by_text('自动',exact=True).click()
                    expect(page.locator('.gradeBadge').last).to_have_text('B')
            for period in ('30','all'):
                page.locator(f'.groupRank [data-period="{period}"]').click()
                expect(page.locator('.gradeCard')).to_have_count(2)
            self.assertEqual(periods,['7','30','all'])
            self.assertEqual([s['grade'] for s in saved],['C','auto']*4)
            browser.close()

    def test_contact_feedback_stays_with_saved_person(self):
        from playwright.sync_api import sync_playwright, expect
        static = Path(__file__).parent / 'operator_web_static'
        people = [dict(number=n, name=('长昵称' * 16 if n == 1 else f'联系人{n}'),
                       groups=[], up=True, contacted=False, facts={}, time='2026-12-16T09:00:00Z')
                  for n in range(1, 5)]
        pending, previews, detail_reads = [], [], []

        def serve(route):
            path = route.request.url.removeprefix('http://panel.test/')
            if path == 'api/session':
                return route.fulfill(json={'csrf':'test', 'user':{'role':'admin'}})
            if path == 'api/people':
                return route.fulfill(json={'csrf':'test', 'user':{'role':'admin'}, 'people':people})
            if path.endswith('/contact'):
                pending.append(route)
                return
            if path.endswith('/restore'):
                return route.fulfill(json={'contacted':False})
            if path.endswith('/preview'):
                previews.append(path)
                return route.fulfill(json={'sources':[], 'notes':[['上游', '预加载内容']], 'fields':[]})
            if path == 'api/people/2' and len(previews) == 3:
                detail_reads.append(route)
                return
            if path.startswith('api/people/'):
                return route.fulfill(json={'sources':[], 'notes':[], 'fields':[]})
            if path.startswith('api/'):
                return route.fulfill(status=503, json={})
            return route.fulfill(path=static / (path or 'index.html'))

        with sync_playwright() as engine:
            browser = engine.chromium.launch(channel='msedge', headless=True)
            page = browser.new_page(viewport={'width':320, 'height':700}, has_touch=True)
            page.set_default_timeout(4000)
            page.route('**/*', serve)
            page.goto('http://panel.test/')
            page.locator('.personMain').first.tap()
            expect(page.locator('.sheet .letter')).to_be_visible()
            page.evaluate("window.otherRow = document.querySelectorAll('.person')[1]")
            page.tap('#mark')
            expect(page.locator('#mark[aria-busy=true]')).to_be_disabled()
            expect(page.locator('.contactStamp')).to_have_text('标记中…')
            expect(page.locator('#toast button')).to_have_count(0)
            pending.pop().fulfill(status=503, json={'error':'保存失败'})
            expect(page.locator('#toast')).to_have_text('保存失败')
            expect(page.locator('.contactStamp')).to_have_count(0)
            expect(page.locator('.person')).to_have_count(4)
            expect(page.locator('#mark')).to_be_enabled()
            page.tap('#mark')
            expect(page.locator('#mark')).to_be_disabled()
            page.evaluate("window.firstStamp = document.querySelector('.contactStamp')")
            page.tap('#next')
            expect(page.locator('.personHead h1')).to_have_text('联系人2')
            page.evaluate("window.currentSheet = document.querySelector('.sheet')")
            pending.pop().fulfill(json={'contacted':True})
            expect(page.locator('#toast strong')).to_have_text(people[0]['name'])
            expect(page.locator('#toast .contactStamp')).to_have_text('已联系 ✓')
            self.assertTrue(page.evaluate('firstStamp.isConnected'))
            self.assertTrue(page.evaluate("currentSheet.isConnected && otherRow.isConnected"))
            self.assertTrue(page.evaluate("""() => {
                const toast = document.querySelector('#toast').getBoundingClientRect();
                return toast.left >= 0 && toast.right <= innerWidth &&
                    toast.bottom <= document.querySelector('#mark').getBoundingClientRect().top;
            }"""))
            page.tap('#toast button')
            expect(page.locator('.person')).to_have_count(4)
            expect(page.locator('.personHead h1')).to_have_text(people[0]['name'])
            page.emulate_media(reduced_motion='reduce')
            page.tap('#mark')
            expect(page.locator('#mark')).to_be_disabled()
            pending.pop().fulfill(json={'contacted':True})
            expect(page.locator('.personHead h1')).to_have_text('联系人2')
            expect(page.locator('.contactStamp')).to_have_css('animation-name','none')
            expect(page.locator('#detail .focus h2')).to_have_text('预加载内容')
            self.assertEqual(previews, ['api/people/2/preview'] * 3)
            detail_reads.pop().fulfill(json={'sources':[], 'notes':[['上游', '最新内容']], 'fields':[]})
            expect(page.locator('#detail .focus h2')).to_have_text('最新内容')
            self.assertTrue(page.evaluate('otherRow.isConnected'))
            # Changing the filter while the save is pending must not report a failed save.
            page.tap('#mark')
            expect(page.locator('#mark')).to_be_disabled()
            page.tap('#back')
            page.fill('#query', '联系人4')
            expect(page.locator('.person')).to_have_count(1)
            pending.pop().fulfill(json={'contacted':True})
            expect(page.locator('#toast .contactStamp')).to_have_text('已联系 ✓')
            expect(page.locator('#toast strong')).to_have_text('联系人2')
            expect(page.locator('.person strong')).to_have_text('联系人4')
            browser.close()

    def test_revision_refresh_keeps_contact_action_available_and_preserves_contact(self):
        from playwright.sync_api import sync_playwright, expect
        static = Path(__file__).parent / 'operator_web_static'
        people = [dict(number=1, name='测试目标', groups=['测试群'], up=True, contacted=False,
                       facts={}, time='2026-12-16T09:00:00Z')]
        reads = {'people': 0, 'revision': 0}
        stalled_roster, contact_calls = [], []

        def serve(route):
            path = route.request.url.removeprefix('http://panel.test/')
            if path == 'api/session':
                return route.fulfill(json={'csrf':'test', 'user':{'role':'admin'}})
            if path == 'api/people':
                reads['people'] += 1
                snapshot = [dict(person) for person in people]
                if reads['people'] == 2:
                    stalled_roster.append((route, snapshot))
                    return
                return route.fulfill(json={'csrf':'test', 'user':{'role':'admin'}, 'people':snapshot})
            if path == 'api/revision':
                reads['revision'] += 1
                return route.fulfill(json={'revision':'v1' if reads['revision'] == 1 else 'v2'})
            if path == 'api/people/1/contact':
                contact_calls.append(path)
                people[0]['contacted'] = True
                return route.fulfill(json={'contacted':True})
            if path.startswith('api/people/'):
                return route.fulfill(json={'sources':[], 'notes':[], 'fields':[]})
            if path.startswith('api/'):
                return route.fulfill(status=503, json={})
            return route.fulfill(path=static / (path or 'index.html'))

        with sync_playwright() as engine:
            browser = engine.chromium.launch(channel='msedge', headless=True)
            page = browser.new_page()
            page.set_default_timeout(7000)
            page.route('**/*', serve)
            page.goto('http://panel.test/')
            expect(page.locator('#mark')).to_be_enabled()
            # Revision is polled every two seconds; the next token causes one roster read.
            deadline = time.monotonic() + 8
            while not stalled_roster and time.monotonic() < deadline:
                page.wait_for_timeout(100)
            self.assertEqual(len(stalled_roster), 1)
            expect(page.locator('#mark')).to_be_enabled()
            page.click('#mark')
            expect(page.locator('#toast .contactStamp')).to_have_text('已联系 ✓')
            self.assertEqual(contact_calls, ['api/people/1/contact'])
            self.assertEqual(len(stalled_roster), 1)
            route, stale_snapshot = stalled_roster.pop()
            self.assertFalse(stale_snapshot[0]['contacted'])
            route.fulfill(json={'csrf':'test', 'user':{'role':'admin'}, 'people':stale_snapshot})
            expect(page.locator('#rows .person')).to_have_count(0)
            self.assertTrue(people[0]['contacted'])
            browser.close()

    def test_panel_motion_and_confirmed_states(self):
        from playwright.sync_api import sync_playwright, expect
        static = Path(__file__).parent / 'operator_web_static'
        people = [dict(number=n, name=f'联系人{n}', groups=[], up=n == 1, down=n == 2,
                       contacted=False, facts={}, time='2026-12-16T09:00:00Z') for n in [1, 2]]
        status = dict(state='stopped', running=False, phase='', checked=1700000000, upstream=True)
        errors = []

        def serve(route):
            path = route.request.url.removeprefix('http://panel.test/')
            if path == 'api/session':
                return route.fulfill(json={'csrf':'test', 'user':{'role':'admin'}})
            if path == 'api/people':
                return route.fulfill(json={'csrf':'test', 'user':{'role':'admin'}, 'people':people})
            if path == 'api/status':
                return route.fulfill(json=status)
            if path == 'api/people/bulk':
                return route.fulfill(json={'contacted':True, 'numbers':[2]})
            if path.endswith(('/contact', '/restore')):
                return route.fulfill(json={'contacted':path.endswith('/contact')})
            if path.startswith('api/people/'):
                return route.fulfill(json={'sources':[], 'notes':[], 'fields':[]})
            if path.startswith('api/'):
                return route.fulfill(status=503, json={})
            return route.fulfill(path=static / (path or 'index.html'))

        with sync_playwright() as engine:
            browser = engine.chromium.launch(channel='msedge', headless=True)
            page = browser.new_page(viewport={'width':1280, 'height':800})
            page.set_default_timeout(5000)
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.route('**/*', serve)
            page.goto('http://panel.test/')
            page.click('[data-lane=up]')
            page.fill('#query', '无匹配')
            expect(page.locator('#rows .empty')).to_be_visible()
            expect(page.locator('.allClear')).to_have_count(0)
            page.fill('#query', '')
            page.click('#mark')
            expect(page.locator('#rows .empty')).to_be_visible()
            expect(page.locator('.allClear')).to_have_count(0)
            page.click('[data-lane=all]')
            page.click('#mark')
            expect(page.locator('.clearTitle')).to_have_text('ALL CLEAR!')
            page.click('#toast button')
            expect(page.locator('#rows .person')).to_have_count(1)
            expect(page.locator('.allClear')).to_have_count(0)
            page.check('#selectVisible')
            page.click('#bulkAction')
            expect(page.locator('.clearTitle')).to_be_visible()
            page.click('#settingsTab')
            page.locator('.setting input').first.check()
            expect(page.locator('.themeMoon')).to_have_css('opacity','1')
            page.keyboard.press('Escape')
            expect(page.locator('#settingsTab')).to_be_focused()
            page.click('#min')
            expect(page.locator('#restore')).to_be_focused()
            page.click('#restore')
            expect(page.locator('#min')).to_be_focused()
            expect(page.locator('#monitor.powerOn')).to_have_count(0)
            status.update(state='healthy', running=True, phase='正在学习筛选规则')
            page.click('#pet')
            expect(page.locator('#monitor.powerOn #taskPixels')).to_be_visible()
            self.assertIsNone(page.locator('#taskPixels').get_attribute('aria-valuenow'))
            status.update(state='stopped', running=False)
            page.click('#pet')
            expect(page.locator('#taskPixels')).to_be_hidden()
            expect(page.locator('#monitor.powerOn')).to_have_count(0)
            page.set_viewport_size({'width':320, 'height':710})
            page.emulate_media(reduced_motion='reduce')
            page.click('#contactsTab')
            page.click('[data-state=done]')
            expect(page.locator('#rows .person')).to_have_count(2)
            self.assertTrue(page.evaluate('document.documentElement.scrollWidth <= innerWidth'))
            self.assertEqual(errors, [])
            browser.close()

    def test_choice_menus_and_model_config(self):
        from playwright.sync_api import sync_playwright, expect
        static = Path(__file__).parent / 'operator_web_static'
        writes, errors = [], []
        account = {'username': 'tester', 'role': 'admin'}
        alerts = {'events': [], 'mode': 'instant', 'unread': 0}

        def serve(route):
            path = route.request.url.removeprefix('http://panel.test/')
            if path == 'api/session':
                return route.fulfill(json={'csrf': 'demo', 'user': account})
            if path == 'api/people':
                return route.fulfill(json={'csrf': 'demo', 'user': account, 'people': []})
            if path == 'api/notifications':
                if route.request.method == 'POST':
                    alerts['mode'] = route.request.post_data
                    writes.append(alerts['mode'])
                return route.fulfill(json=alerts)
            if path == 'api/runtime/models':
                request = route.request.post_data_json
                expected = {'provider':'primary','endpoint':'https://api.tccxy.top/v1','api_key':''} if request.get('provider') == 'primary' else {'provider':'fallback','endpoint':'https://backup.example/v1','api_key':''}
                self.assertEqual(request, expected)
                return route.fulfill(json={'models':['updated-model','spare-model','x'*160]})
            if path == 'api/runtime/config':
                if route.request.method == 'POST':
                    writes.append(route.request.post_data_json)
                    return route.fulfill(json={'restartRequired': False, 'jevLimitsChanged': True})
                return route.fulfill(json={'settings': {'model_review_endpoint':'https://api.tccxy.top/v1','model_review_model': 'demo-model','model_review_fallback_endpoint':'https://backup.example/v1'},
                    'secrets': {'jev_api_key': {'configured': True, 'tail': 'TEST'},'model_review_api_key':{'configured':True,'tail':'MAIN'},'model_review_fallback_api_key':{'configured':True,'tail':'BACK'}}})
            if path.startswith('api/'):
                return route.fulfill(status=503, json={})
            return route.fulfill(path=static / (path or 'index.html'))

        with sync_playwright() as engine:
            browser = engine.chromium.launch(channel='msedge', headless=True)
            for width in (1280, 390, 320):
                page = browser.new_page(viewport={'width': width, 'height': 780},
                                        has_touch=width < 500, reduced_motion='reduce')
                page.set_default_timeout(4000)
                page.on('pageerror', lambda error: errors.append(str(error)))
                page.route('**/*', serve)
                press = page.tap if width < 500 else page.click

                def check_layout(selector, name):
                    self.assertTrue(page.locator(selector).evaluate('''el => {
                        const rect = el.getBoundingClientRect();
                        return rect.left >= 0 && rect.right <= innerWidth + 1 &&
                            rect.top >= 0 && rect.bottom <= innerHeight + 1 &&
                            el.scrollWidth <= el.clientWidth + 1 && document.documentElement.scrollWidth <= innerWidth;
                    }'''), (width, theme, selector))
                    if os.getenv('PANEL_PREVIEW'):
                        page.screenshot(path=Path(os.environ['PANEL_PREVIEW']) / f'{name}-{width}-{theme}.png')

                for theme in ('day', 'night'):
                    alerts['mode'] = 'instant'
                    writes.clear()
                    page.goto('http://panel.test/')
                    page.wait_for_selector('#noticeTab')
                    page.evaluate("night => document.body.classList.toggle('night',night)", theme == 'night')
                    colors = page.evaluate("""() => {
                        const style = getComputedStyle(document.body);
                        return ['--body-ink','--heading','--meta-ink'].map(name => style.getPropertyValue(name).trim());
                    }""")
                    self.assertEqual(len(set(colors)), 3, (theme, colors))
                    press('#noticeTab')
                    trigger = '.delivery .choiceTrigger'
                    press(trigger)
                    menu = page.locator('.delivery .choiceMenu')
                    expect(menu).to_be_visible()
                    check_layout('.delivery .choiceMenu', 'delivery')
                    page.keyboard.press('Escape')
                    expect(menu).to_be_hidden()
                    expect(page.locator(trigger)).to_be_focused()
                    press(trigger)
                    press('.inboxCenter h2')
                    expect(menu).to_be_hidden()
                    page.press(trigger, 'ArrowDown')
                    page.keyboard.press('ArrowDown')
                    page.keyboard.press('Enter')
                    expect(page.locator(trigger)).to_have_text('仅重点提醒')
                    press('#dismiss')
                    self.assertFalse(writes)
                    press('#noticeTab')
                    expect(page.locator(trigger)).to_have_text('逐条提醒')
                    press(trigger)
                    press('.delivery .choiceOption:last-child')
                    self.assertFalse(writes)
                    press('.delivery .primary')
                    expect(page.locator('.saved')).to_be_visible()
                    self.assertEqual(writes, ['web'])
                    press('#dismiss')
                    page.evaluate("""() => {
                        const sources = Array.from({length:30}, (_,i) => ({lane:'上游',kind:'群聊',
                            group:'测试群' + i + 'LongName'.repeat(8), time:'2026-01-01',
                            quote:'原话' + i, link:'https://t.me/demo/' + (i+1)}));
                        renderDetail({name:'模拟线索'}, {notes:[['上游','模拟说明']], sources, fields:[]});
                        $('desk').classList.add('reading');
                    }""")
                    press('.other .choiceTrigger')
                    expect(page.locator('.other .choiceMenu')).to_be_visible()
                    check_layout('.other .choiceMenu', 'sources')
                    page.keyboard.press('End')
                    expect(page.locator('.other .choiceOption').last).to_be_in_viewport()
                    page.keyboard.press('Enter')
                    expect(page.locator('.quote p')).to_have_text('原话29')
                    expect(page.locator('.links a')).to_have_attribute('href','https://t.me/demo/30')
                    press('.other .choiceTrigger')
                    expect(page.locator('.other .choiceOption').last).to_have_attribute('aria-selected', 'true')
                    page.keyboard.press('Home')
                    press('.other .choiceOption:first-child')
                    expect(page.locator('.quote p')).to_have_text('原话0')
                    press('#statusTab')
                    press('#runtimeConfig')
                    check_layout('.config-fields', 'config')
                    expect(page.locator('[name=jev_endpoint]')).to_have_css('border-radius', '8px')
                    expect(page.locator('.config-actions')).to_be_in_viewport(ratio=1)
                    self.assertTrue(page.eval_on_selector_all('.config-field input,.config-actions button',
                        '''items => items.length === 13 && items.every(el => {
                            const box = el.getBoundingClientRect(), form = el.form.getBoundingClientRect();
                            return box.left >= form.left && box.right <= form.right + 1;
                        })'''))
                    press('.config-check input')
                    expect(page.locator('[name=jev_api_key]')).to_be_disabled()
                    self.assertTrue(page.locator('.model-fetch').evaluate_all('items => items.length === 2 && items.every(item => item.disabled)'))
                    press('.config-actions .secondary')
                    self.assertEqual(writes, ['web'])
                    press('#runtimeConfig')
                    page.fill('[name=jev_api_key]', 'test-only')
                    expect(page.locator('.config-check input')).to_be_disabled()
                    page.fill('[name=jev_api_key]', '')
                    page.fill('[name=jev_workers]', '32')
                    page.fill('[name=jev_rate_per_minute]', '3600')
                    expect(page.locator('.config-group').filter(has_text='JEV 处理能力')).to_contain_text('约 60.00 次/秒')
                    press('.config-group[data-provider=primary] .model-fetch')
                    expect(page.locator('.model-row')).to_have_count(3)
                    check_layout('.config-fields', 'models')
                    press('.model-results .model-row:first-child .model-pick')
                    expect(page.locator('[name=model_review_model]')).to_have_value('updated-model')
                    press('.config-group[data-provider=fallback] .model-fetch')
                    expect(page.locator('.config-group[data-provider=fallback] .model-row')).to_have_count(3)
                    page.fill('.config-group[data-provider=fallback] .model-results input','SPARE')
                    expect(page.locator('.config-group[data-provider=fallback] .model-row')).to_have_count(1)
                    press('.config-group[data-provider=fallback] .model-results .model-row .model-pick')
                    expect(page.locator('[name=model_review_fallback_model]')).to_have_value('spare-model')
                    page.fill('[name=model_review_fallback_api_key]', 'backup-test-key')
                    expect(page.locator('.config-group[data-provider=fallback] .model-row')).to_have_count(0)
                    press('.config-actions [type=submit]')
                    expect(page.locator('#dialog')).to_be_hidden()
                    self.assertEqual(writes[1]['model_review_model'], 'updated-model')
                    self.assertEqual(writes[1]['model_review_fallback_model'], 'spare-model')
                    self.assertEqual(writes[1]['model_review_fallback_endpoint'], 'https://backup.example/v1')
                    self.assertEqual(writes[1]['model_review_fallback_api_key'], 'backup-test-key')
                    self.assertEqual(writes[1]['jev_workers'], 32)
                    self.assertEqual(writes[1]['jev_rate_per_minute'], 3600)
                    self.assertNotIn('new-test-key', str(writes[1]))
                page.close()
            account['role'] = 'readonly'
            page = browser.new_page()
            page.route('**/*', serve)
            page.goto('http://panel.test/')
            page.click('#noticeTab')
            expect(page.locator('.delivery')).to_contain_text('只读账号不能修改提醒设置')
            expect(page.locator('.delivery button')).to_have_count(0)
            self.assertFalse(errors)
            browser.close()

    def test_contact_workflow(self):
        from playwright.sync_api import sync_playwright, expect
        data = fixtures.OperatorListTests()
        self.addCleanup(data.doCleanups)
        data.setUp()
        data.vendors([55, 56, *range(100, 116), 300])
        data.buyers()
        with data.pipeline.db as db:
            db.execute("UPDATE upstream_profiles SET last_seen_at='2020-01-01'")
            db.execute("UPDATE upstream_profiles SET display_name='芒星广告代发_01' WHERE sender_peer='300'")
            examples = [
                ('晴川云', '自营 CCMax 号池，支持现签和先用后付。可提供小量测试，报价需进一步确认。', '我们是自营号池，现签不复用，支持先用后付，可以先小量试一下。'),
                ('海风科技', '提供多渠道 API 中转服务', '可供货'), ('林檎', '有稳定的模型资源，可按量结算', '可供货'),
                ('北岸工作室', '自营渠道，支持并发测试', '可供货'), ('青柠', '可提供 CCMax 企业渠道', '可供货'),
                ('银河技术社', '提供大规模模型调用接口', '可供货'), ('小鹿', '可对接现签渠道，支持测试', '可供货'),
                ('Echo', '提供模型 API 转售合作', '可供货'), ('海盐', '有号池管理和溯源能力', '可供货')]
            for i, (name, reason, quote) in enumerate(examples):
                peer = str(100+i)
                now = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=15+i*23)).isoformat()
                db.execute('UPDATE upstream_profiles SET display_name=?,last_seen_at=? WHERE sender_peer=?', (name,now,peer))
                db.execute('UPDATE upstream_reviews SET reason=?,evidence=? WHERE sender_peer=?', (reason,quote,peer))
                payload = json.loads(db.execute('SELECT payload_json FROM upstream_review_queue WHERE sender_peer=?',(peer,)).fetchone()[0])
                payload.update(time=now,group_name='AI 资源交流群',text=quote+' 详细条件可以进一步沟通。')
                db.execute('UPDATE upstream_review_queue SET payload_json=? WHERE sender_peer=?',(json.dumps(payload),peer))
            price = dict(value='0.7', evidence='价格 0.7，单渠道单模型 1500 RPM', group_name='AI 资源交流群', time=now, source_kind='group')
            details = dict(price=price, rpm=dict(price, value='1500'))
            db.execute('UPDATE upstream_profiles SET current_details_json=? WHERE sender_peer=?', (json.dumps(details),'101'))
            db.execute("INSERT OR REPLACE INTO telegram_sender_names(sender_peer,username) VALUES('100','sunny_cloud')")
        data.config.stop.touch()
        expected_up_pending = web.operator_monitor.snapshot(data.config)['upPending']
        web.runtime.write_status(data.config, phase='stopping', watch_groups={'group':{'status':'watching'}},
            analysis_pipelines={'upstream':True,'downstream':True}, upstream={'pending':93,'failed':2},
            jev_backlog={'pending':12000}, review={'queue':{'pending':3}}, phase_since=1700000000)
        salt = b'browser-test-salt'
        credentials = operator_auth.UserStore({'admin': {'role': 'admin', 'salt': salt,
            'expected': operator_auth._derive('test-pass', salt), 'iterations': operator_auth.ITERATIONS}})
        server = make_server('127.0.0.1', 0, web.Panel(web.Directory(data.config), credentials), handler_class=Quiet, server_class=BrowserServer)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        errors = []
        with sync_playwright() as engine:
            browser = engine.chromium.launch(channel='msedge', headless=True)
            page = browser.new_page(viewport={'width': 1320, 'height': 900}, has_touch=True, reduced_motion='reduce')
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.set_default_timeout(6000)
            page.goto('http://127.0.0.1:%d/' % server.server_port)
            page.set_viewport_size({'width':390,'height':820})
            for selector in ('#sign button', '.account-option', '#key'):
                self.assertIn('rgba(0, 0, 0, 0)', page.eval_on_selector(selector, '(el) => getComputedStyle(el).webkitTapHighlightColor'))
            page.set_viewport_size({'width':1320,'height':900})
            page.locator('input[name=loginAccount][value=admin]').check()
            page.fill('#key', 'test-pass')
            page.click('#sign button')
            expect(page.locator('.person')).to_have_count(19, timeout=20000)
            expect(page.locator('#relayNote')).to_contain_text('1 个')
            page.set_viewport_size({'width':390,'height':820})
            page.emulate_media(reduced_motion='no-preference')
            touch = page.context.new_cdp_session(page)

            def swipe(x, y, dx, dy=0, inspect=None):
                for step in range(7):
                    page.wait_for_timeout(24)
                    touch.send('Input.dispatchTouchEvent', {
                        'type': 'touchMove' if step else 'touchStart',
                        'touchPoints': [{'x': x+dx*step/6, 'y': y+dy*step/6}],
                    })
                if inspect:
                    inspect()
                touch.send('Input.dispatchTouchEvent', {'type':'touchEnd','touchPoints':[]})

            page.locator('#desk').evaluate('el => Promise.all(el.getAnimations({subtree:true}).filter(a => ["appear","slide"].includes(a.animationName)).map(a => a.finished))')
            row = page.locator('.personMain').nth(2)
            box = row.bounding_box()
            y = box['y'] + box['height']/2
            initial_x = row.bounding_box()['x']

            def check_drag():
                self.assertLess(row.bounding_box()['x'], initial_x - 28)
                expect(page.locator('.swiping:not(.swipeReady)')).to_have_count(1)

            swipe(245, y, -56, inspect=check_drag)
            expect(page.locator('.swiping')).to_have_count(0)
            expect(page.locator('.person')).to_have_count(19)
            expect(page.locator('.person').nth(2)).to_have_css('translate', 'none')
            self.assertAlmostEqual(row.bounding_box()['x'], initial_x, delta=1)
            swipe(245, y, -130, 90)
            expect(page.locator('.person')).to_have_count(19)
            expect(page.locator('#rows')).to_be_visible()
            page.evaluate("$('rows').scrollTop=0")
            number = row.get_attribute('data-number')
            page.evaluate("document.addEventListener('animationstart', e => {if(e.target.matches('.contactStamp')) document.body.dataset.stamped='yes'})")
            page.evaluate("""() => {
                const original = Element.prototype.animate;
                window.motions = [];
                Element.prototype.animate = function (...args) {
                    if (this.matches('.person,.contactStamp,.rowExit')) motions.push(this.className);
                    return original.apply(this,args);
                };
            }""")
            swipe(245, y, -135, inspect=lambda: expect(page.locator('.swipeReady')).to_have_count(1))
            expect(page.locator('.person')).to_have_count(18)
            # Fast saves may update the list before the browser emits animationstart.
            expect(page.locator('body')).to_have_attribute('data-stamped','yes')
            expect(page.locator('#toast .contactStamp')).to_have_text('已联系 ✓')
            expect(page.locator('#rows')).to_be_visible()
            expect(page.locator(f'.personMain[data-number="{number}"]')).to_have_count(0)
            self.assertIn('rowExit', page.evaluate('motions'))
            self.assertIn('person', page.evaluate('motions'))
            page.evaluate('motions.length = 0')
            page.tap('#toast button')
            expect(page.locator('.person')).to_have_count(19)
            self.assertIn('contactStamp', page.evaluate('motions'))
            self.assertIn('person', page.evaluate('motions'))
            row.tap()
            expect(page.locator('#detail .sheet')).to_be_visible()
            box = page.locator('#detail .sheet').bounding_box()
            swipe(28, box['y']+18, 140)
            expect(page.locator('#detail .sheet')).to_be_visible()
            swipe(90, box['y']+18, 140)
            expect(page.locator('#rows')).to_be_visible()
            page.emulate_media(reduced_motion='reduce')
            page.set_viewport_size({'width':1320,'height':900})
            page.click('#statusTab')
            expect(page.locator('#policyPanel')).to_be_visible()
            expect(page.locator('#policyVersion')).to_contain_text('ccmax-evidence-v3')
            expect(page.locator('#policyCards')).to_contain_text('上游供货 · 已启用')
            expect(page.locator('#policyCards ul').first).to_contain_text('CCmax')
            expect(page.locator('#policyCards ul').first).not_to_contain_text('[object HTMLLIElement]')
            for code in (404, 500):
                page.route('**/api/runtime/policy', lambda route: route.fulfill(status=code, json={}))
                page.evaluate('updateStatus(true)')
                expect(page.locator('#policyVersion')).to_have_text('说明暂不可用')
                expect(page.locator('#startBot')).to_be_enabled()
                expect(page.locator('#tgLogin')).to_be_enabled()
                expect(page.locator('#metrics')).to_be_visible()
                page.unroute('**/api/runtime/policy')
                page.evaluate('updateStatus(true)')
                expect(page.locator('#policyVersion')).to_contain_text('ccmax-evidence-v3')
            page.route('**/api/status', lambda route: route.fulfill(status=503, json={}))
            page.evaluate('updateStatus(true)')
            expect(page.locator('#condition')).to_have_text('状态连接中断')
            expect(page.locator('#scope')).to_contain_text('上次记录')
            expect(page.locator('#runtimeControls')).to_be_visible()
            page.evaluate('resetMonitor(); updateStatus(true)')
            expect(page.locator('#condition')).to_have_text('状态连接中断')
            expect(page.locator('#stopBot')).to_be_enabled()
            expect(page.locator('#startBot')).to_be_disabled()
            page.locator('#findUpstream').check()
            expect(page.locator('#startBot')).to_be_enabled()
            page.unroute('**/api/status')
            page.click('#reconnect')
            expect(page.locator('#reconnect')).to_be_hidden()
            expect(page.locator('#condition')).to_have_text('已按指令停止')
            page.click('#contactsTab')
            page.locator('#identityToggle').click()
            page.locator('[data-identity=username]').click()
            expect(page.locator('.person')).to_have_count(2)
            page.locator('#identityToggle').click()
            page.locator('[data-identity=nickname]').click()
            expect(page.locator('.person')).to_have_count(17)
            page.locator('#identityToggle').click()
            page.locator('[data-identity=all]').click()
            expect(page.locator('.person')).to_have_count(19)
            page.locator('.personSelect').nth(0).check()
            page.locator('.personSelect').nth(1).check()
            expect(page.locator('#selectionCount')).to_have_text('已选 2 位')
            page.click('#bulkAction')
            expect(page.locator('.person')).to_have_count(17)
            page.click('[data-state=done]')
            expect(page.locator('.person')).to_have_count(2)
            page.check('#selectVisible')
            page.click('#bulkAction')
            expect(page.locator('#rows .empty')).to_be_visible()
            page.click('[data-state=todo]')
            expect(page.locator('.person')).to_have_count(19)
            self.assertEqual(page.evaluate("getComputedStyle(document.body,'::selection').backgroundColor"), 'rgb(224, 214, 255)')
            expect(page.locator('#bot')).to_have_text('已按指令停止')
            expect(page.locator('#pet')).to_have_attribute('data-mode','sleep')
            def check_popup(name):
                for width in (1090,390,320):
                    page.set_viewport_size({'width':width,'height':820})
                    self.assertTrue(page.evaluate('''() => {
                        const box = document.getElementById('content');
                        return box.scrollWidth <= box.clientWidth + 1 && document.documentElement.scrollWidth <= innerWidth;
                    }'''), (name,width))
                    if os.getenv('PANEL_PREVIEW') and width > 320:
                        page.screenshot(path=Path(os.environ['PANEL_PREVIEW']) / f'{name}-{width}.png')
                page.set_viewport_size({'width':1320,'height':900})

            page.fill('#query', '找价格低于0.9的上游')
            expect(page.locator('.person')).to_have_count(18)
            expect(page.locator('#filters .chip')).to_have_count(2)
            page.locator('#filters .chip').first.click()
            expect(page.locator('#query')).to_have_value('上游')
            expect(page.locator('.person')).to_have_count(18)
            page.fill('#query','找价格低于0.9的上游')
            page.press('#query', 'Enter')
            page.fill('#query', '上游 RPM≥2000')
            expect(page.locator('.person')).to_have_count(0)
            page.click('#smart')
            check_popup('search')
            page.locator('.searchHelp .group').filter(has_text='低于').click()
            expect(page.locator('.person')).to_have_count(18)
            page.fill('#query', '')
            page.locator('#identityToggle').click()
            page.locator('[data-identity=nickname]').click()
            page.click('#noticeTab')
            expect(page.locator('.noticeItem')).not_to_have_count(0)
            unread_before = page.locator('.noticeItem.unread').count()
            page.locator('.noticeItem.unread .noticeSelect').nth(0).check()
            page.locator('.noticeItem.unread .noticeSelect').nth(1).check()
            page.get_by_role('button', name='标记所选已读').click()
            expect(page.locator('.noticeItem.unread')).to_have_count(unread_before - 2)
            expect(page.locator('.noticeItem.justRead')).to_have_count(2)
            expect(page.locator('#noticeTab')).to_have_attribute('title', f'{unread_before - 2} 条未读' if unread_before > 2 else '通知中心')
            expect(page.locator('.readBy').first).to_contain_text('admin')
            check_popup('notifications')
            page.click('.delivery .choiceTrigger')
            page.get_by_role('option', name='仅网页显示').click()
            page.click('.delivery .primary')
            expect(page.locator('.saved')).to_be_visible()
            page.get_by_role('button', name='全部已读').click()
            expect(page.locator('.noticeHead')).to_contain_text('0 条未读')
            page.locator('.noticeOpen').filter(has_text='晴川云').first.click()
            expect(page.locator('#identityToggle')).to_contain_text('\u6240\u6709\u8eab\u4efd')
            expect(page.locator('.personHead h1')).to_have_text('晴川云')
            page.click('#statsTab')
            expect(page.locator('.trendDay')).to_have_count(7)
            check_popup('statistics')
            page.locator('.trendDay').first.click()
            expect(page.locator('.legend')).to_contain_text('入库')
            page.click('.stat-periods button:nth-child(2)')
            expect(page.locator('.trendDay')).to_have_count(30)
            check_popup('statistics-month')
            page.click('.stat-periods button:last-child')
            expect(page.locator('.stat-content')).to_contain_text('新增人数')
            expect(page.locator('.stat-periods button:last-child')).to_have_attribute('aria-pressed','true')
            check_popup('statistics-all')
            page.click('#dismiss')
            page.click('#compareTab')
            page.locator('.pick').filter(has_text='晴川云').click()
            self.assertTrue(page.locator('.supplierPicker button').is_disabled())
            page.fill('.supplierPicker input[type=search]', '海风')
            page.locator('.pick').click()
            page.click('.supplierPicker button')
            expect(page.locator('.matrix tbody tr.diff')).to_have_count(2)
            expect(page.locator('.matrix tbody')).to_contain_text('未知')
            page.locator('.matrix tbody button').filter(has_text='0.8').click()
            expect(page.locator('.proof')).to_contain_text('价格 0.8')
            check_popup('compare')
            page.locator('.matrix thead button').first.click()
            expect(page.locator('.personHead h1')).to_have_text('晴川云')
            page.locator('.person').filter(has_text='晴川云').click()
            expect(page.locator('.quote')).to_have_count(1)
            page.locator('.person').filter(has_text='晴川云').evaluate("el => el.scrollIntoView({block:'start'})")
            page.context.grant_permissions(['clipboard-read','clipboard-write'])
            for index, expected in enumerate(['@sunny_cloud','AI 资源交流群']):
                page.locator('.copy').nth(index).click()
                self.assertEqual(page.evaluate('navigator.clipboard.readText()'), expected)
                expect(page.locator('.copy').nth(index)).to_have_class('copy copied')
            page.evaluate("document.getElementById('toast').hidden=true")
            expect(page.locator('.copy').first).to_contain_text('@sunny_cloud')
            for width in [1090, 768, 390, 320]:
                page.set_viewport_size({'width': width, 'height': 820})
                self.assertTrue(page.evaluate('document.documentElement.scrollWidth <= innerWidth && document.getElementById("detail").scrollWidth <= document.getElementById("detail").clientWidth'))
                if os.getenv('PANEL_PREVIEW') and width in [1090, 390]:
                    page.screenshot(path=Path(os.environ['PANEL_PREVIEW']) / f'inbox-{width}.png')
            page.click('.quote button')
            expect(page.locator('.full')).to_contain_text('进一步沟通')
            page.click('#dismiss')
            page.click('.links button')
            expect(page.locator('.highlight')).to_contain_text('先用后付')
            page.click('#dismiss')
            page.click('#back')
            page.fill('#query', 'AI 资源交流群')
            expect(page.locator('.person')).to_have_count(9)
            page.locator('.person').first.click()
            before = page.locator('.personHead h1').inner_text()
            page.click('#next')
            expect(page.locator('.personHead h1')).not_to_have_text(before)
            contact = page.locator('.personHead h1').inner_text()
            page.click('#mark')
            expect(page.locator('.person')).to_have_count(8)
            expect(page.locator('.personHead h1')).not_to_have_text(contact)
            page.reload()
            expect(page.locator('.person')).to_have_count(18)
            page.click('[data-state=done]')
            expect(page.locator('.person')).to_have_count(1)
            page.locator('.person').first.click()
            expect(page.locator('.personHead h1')).to_have_text(contact)
            page.click('#mark')
            expect(page.locator('#rows .empty')).to_be_visible()
            page.click('#toast button')
            expect(page.locator('.contacted')).to_have_count(1)
            page.click('#statusTab')
            expect(page.locator('#condition')).to_have_text('已按指令停止')
            expect(page.locator('.stage')).to_have_count(3)
            for width in (390,320):
                page.set_viewport_size({'width':width,'height':820})
                self.assertTrue(page.locator('.stage').evaluate_all("""els => els.every(el =>
                    el.scrollWidth <= el.clientWidth+1 && el.getBoundingClientRect().right <= innerWidth)"""))
            page.locator('.stage').first.click()
            expected = '未记录' if expected_up_pending is None else f"{expected_up_pending:,} 条"
            # The first status response can precede the background queue snapshot.
            if expected_up_pending is not None:
                page.wait_for_function('''expected => document.querySelector('#stageInfo').textContent
                    .includes('上游队列待处理：' + expected)''', arg=expected, timeout=18000)
            expect(page.locator('#stageInfo')).to_contain_text(f'上游队列待处理：{expected}')
            expect(page.locator('#stageInfo')).to_contain_text('下游最近一批：未记录')
            expect(page.locator('#scope')).to_have_text('最后一次运行记录')
            expect(page.locator('.metric')).to_have_count(4)
            # A stopped worker's old 'failed: 2' is superseded by the current empty database queue.
            expect(page.locator('#alerts')).to_be_hidden()
            controls = []
            running = False
            login_state = 'scan'
            qr_calls = []
            # The preview contains no real Telegram authorization data.
            def bit(x, y):
                if not (4 <= x < 37 and 4 <= y < 37):
                    return '0'
                for cx, cy in [(7, 7), (33, 7), (7, 33)]:
                    distance = max(abs(cx-x), abs(cy-y))
                    if distance < 5:
                        return str(int(distance in (0,1,3)))
                return str(int((x*y + y*y + x**3) % 17 < 8))
            matrix = [''.join(bit(x, y) for x in range(41)) for y in range(41)]

            def mock_login(route):
                qr_calls.append(route.request.url.rsplit('/', 1)[1])
                route.fulfill(json={'state':login_state, 'matrix':matrix, 'remaining':103})

            page.route('**/api/telegram/*', mock_login)
            page.click('#tgLogin')
            expect(page.locator('.qrPanel canvas')).to_be_visible()
            self.assertEqual(page.eval_on_selector('.qrPanel canvas', 'el => el.width'), 246)
            check_popup('telegram-demo')
            with page.expect_response('**/api/telegram/cancel'):
                page.keyboard.press('Escape')
            expect(page.locator('.qrPanel canvas')).to_have_count(0)
            self.assertEqual(qr_calls[-1], 'cancel')
            login_state = 'expired'
            page.click('#tgLogin')
            expect(page.locator('.qrPanel canvas')).to_be_hidden()
            login_state = 'ready'
            page.get_by_role('button', name='重新获取').click()
            expect(page.locator('#tgState')).to_have_text('已登录')
            self.assertEqual(controls, [])

            acknowledged = False

            def mock_status(route):
                response = route.fetch()
                status = response.json()
                if running:
                    status.update(running=True, state='healthy')
                    if acknowledged:
                        status.update(reportedMode={'upstream':True, 'downstream':False}, heartbeat=status['heartbeat']+5)
                route.fulfill(response=response, json=status)

            def mock_control(route):
                nonlocal running
                body = route.request.post_data_json
                if body['action'] == 'start' and login_state != 'ready':
                    route.fulfill(json={'loginRequired': True})
                    return
                controls.append((route.request.method, body))
                if body['action'] == 'mode':
                    web.operator_runtime_control.set_mode(data.config, body['mode'])
                else:
                    running = body['action'] == 'start'
                route.fulfill(json={'message': '演示启动成功' if running else '已应用'})

            page.route('**/api/status', mock_status)
            page.route('**/api/runtime/control', mock_control)
            up = page.get_by_role('checkbox', name='找上游')
            down = page.get_by_role('checkbox', name='找下游')
            expect(up).to_be_checked()
            expect(down).to_be_checked()
            up.uncheck()
            down.uncheck()
            expect(page.locator('#directionHint')).to_contain_text('至少勾选一个方向')
            expect(page.locator('#startBot')).to_be_disabled()
            expect(page.locator('#applyMode')).to_be_disabled()
            self.assertEqual(controls, [])
            for mode in ('downstream', 'both', 'upstream'):
                up.set_checked(mode != 'downstream')
                down.set_checked(mode != 'upstream')
                page.evaluate('updateStatus()')
                self.assertEqual(up.is_checked(), mode != 'downstream')
                self.assertEqual(down.is_checked(), mode != 'upstream')
                with page.expect_response('**/api/status'):
                    page.click('#applyMode')
                expect(page.locator('#applyMode')).to_be_disabled()
                self.assertEqual(controls[-1], ('POST', {'action': 'mode', 'mode': mode}))
            if os.getenv('PANEL_PREVIEW'):
                page.evaluate("document.getElementById('toast').hidden=true")
                for width in [1090, 390]:
                    page.set_viewport_size({'width': width, 'height': 820})
                    for theme in ['light', 'night']:
                        page.evaluate("night => document.body.classList.toggle('night', night)", theme == 'night')
                        page.screenshot(path=Path(os.environ['PANEL_PREVIEW']) / f'desk-{theme}-{width}.png')
                        page.locator('.overview').screenshot(path=Path(os.environ['PANEL_PREVIEW']) / f'control-{theme}-{width}.png')
                page.evaluate("document.body.classList.remove('night')")
            controls.clear()
            page.click('#startBot')
            expect(page.locator('#dialog .confirmPanel')).to_be_visible()
            expect(page.locator('#dialog')).to_contain_text('只会向指定运营账号汇报')
            for width in [390, 320]:
                page.set_viewport_size({'width': width, 'height': 820})
                self.assertTrue(page.evaluate('document.documentElement.scrollWidth <= innerWidth'))
                self.assertIn('rgba(0, 0, 0, 0)', page.evaluate('getComputedStyle(document.querySelector("button")).webkitTapHighlightColor'))
                self.assertTrue(page.locator('#dialog .confirmActions button').nth(0).is_visible())
            page.get_by_role('button', name='暂不启动').click()
            self.assertEqual(controls, [])
            login_state = 'scan'
            page.click('#startBot')
            page.locator('#content .confirmActions .primary').click()
            expect(page.locator('.qrPanel canvas')).to_be_visible()
            self.assertEqual(controls, [])
            login_state = 'ready'
            expect(page.locator('#toast')).to_contain_text('演示启动成功')
            self.assertEqual(controls, [('POST', {'action': 'start', 'mode': 'upstream'})])
            page.set_viewport_size({'width': 1320, 'height': 900})
            for width in [1320, 768, 390, 320]:
                page.set_viewport_size({'width': width, 'height': 900})
                self.assertTrue(page.evaluate('document.documentElement.scrollWidth <= innerWidth'))
                self.assertTrue(page.eval_on_selector('#runtimeControls', 'el => el.scrollWidth <= el.clientWidth + 2'))
            expect(page.locator('#condition')).to_have_text('运行正常')
            expect(page.locator('#runtimeSync')).to_contain_text('等待机器人确认')
            acknowledged = True
            expect(page.locator('#runtimeSync')).to_contain_text('机器人已确认：只找上游')
            up.uncheck()
            expect(page.locator('#applyMode')).to_be_disabled()
            page.click('#stopBot')
            page.get_by_role('button', name='暂不停止').click()
            self.assertEqual(len(controls), 1)
            page.click('#stopBot')
            page.locator('#content .confirmActions .primary').click()
            expect(page.locator('#condition')).to_have_text('已按指令停止')
            self.assertEqual(controls[-1], ('POST', {'action': 'stop'}))
            data.config.stop.unlink()
            page.click('#pet')
            expect(page.locator('#condition')).to_have_text('疑似异常退出')
            page.click('#contactsTab')
            page.click('[data-state=todo]')
            page.click('[data-lane=down]')
            expect(page.locator('.person')).to_have_count(2)
            page.fill('#query', '@real_buyer')
            expect(page.locator('.person')).to_have_count(1)
            page.locator('.person').first.click()
            expect(page.locator('.tag')).to_have_count(2)
            expect(page.locator('.other .choiceTrigger')).to_contain_text('下游')
            page.click('.other .choiceTrigger')
            page.locator('.other .choiceOption').first.click()
            expect(page.locator('.links a')).to_have_attribute('href','https://t.me/resgroup/1')
            page.click('#groupsTab')
            page.get_by_text('按来源找人',exact=True).click()
            page.locator('.group').filter(has_text='AI 资源交流群').click()
            expect(page.locator('.person')).to_have_count(8)
            page.click('#settingsTab')
            page.locator('.setting input').first.check()
            expect(page.locator('body')).to_have_class('night')
            self.assertEqual(page.evaluate("getComputedStyle(document.body,'::selection').backgroundColor"), 'rgb(103, 75, 135)')
            page.click('#dismiss')
            page.click('#settingsTab')
            page.locator('.setting input').last.check()
            page.click('#dismiss')
            expect(page.locator('.personMain strong').first).to_be_visible()
            expect(page.locator('.personSelect').first).to_be_visible()
            with data.pipeline.db as db:
                web.roster.set_contacts(db, {str(n):f'测试{n}' for n in range(1000,1102)}, 'restored')
            page.reload()
            # A database write from another process is picked up on the next coalesced refresh.
            expect(page.locator('.person')).to_have_count(120, timeout=45000)
            page.check('#selectVisible')
            expect(page.locator('.personSelect:checked')).to_have_count(100)
            expect(page.locator('.personSelect:disabled')).to_have_count(20)
            page.click('#bulkAction')
            expect(page.locator('.person')).to_have_count(20)
            page.click('#min')
            page.click('#restore')
            page.click('#max')
            page.click('#close')
            expect(page.locator('#login')).to_be_visible()
            expect(page.locator('.person')).to_have_count(0)
            self.assertEqual(errors, [])
            browser.close()

    def test_group_desk_filters_edits_and_latency(self):
        from playwright.sync_api import sync_playwright, expect
        assets = Path(__file__).parent / 'operator_web_static'
        saved, errors = [], []
        rows = [dict(peer='group'+str(i), name='技术交流 '+str(i) if i else '小星球 AI · CCmax 交流群',
                     folders=['常看' if i%2==0 else '合作'], readable=True, enabled=i<18,strict_prefilter=False,
                     listening='监听中' if i<18 else '未监听',scans=['下游'] if i<18 else [],
                     messages=4800, targets=27, up=13, down=14, completed=4600, inputs=250300, pending=2,
                     skippedUp=14, skippedDown=43, grade='A') for i in range(40)]
        def serve(route):
            path=route.request.url.removeprefix('http://panel.test/')
            if path in ('api/session', 'api/people'):
                return route.fulfill(json={'csrf':'test','user':{'role':'admin'},'people':[]})
            if path.startswith('api/groups?period='):
                return route.fulfill(json=dict(groups=rows,folders=['常看','合作'],inventoryAt=1797681111,
                    membershipKnown=True,inventoryCount=40,inventoryRefresh={},running=True,revision='abc',
                    followOptions=[dict(id=5,title='🤢',count=20)],
                    followFolder=dict(id=5,title='🤢') if saved and saved[-1].get('followFolder') else None,
                    configReload={'status':'applied'},_cache={'ready':True}))
            if path=='api/groups/config':
                saved.append(route.request.post_data_json)
                for row,update in zip(rows,saved[-1]['groups']):
                    row.update(update)
                return route.fulfill(json={})
            if path.startswith('api/'):
                return route.fulfill(status=503,json={})
            return route.fulfill(path=assets / (path or 'index.html'))
        with sync_playwright() as engine:
            browser = engine.chromium.launch(channel='msedge',headless=True)
            page=browser.new_page(viewport={'width':1240,'height':900})
            page.on('pageerror',lambda error:errors.append(str(error)))
            page.route('**/*',serve)
            page.goto('http://panel.test/')
            page.click('#groupsTab')
            expect(page.locator('.gdRow')).to_have_count(40)
            page.click('.gdFollow .choiceTrigger')
            page.locator('.gdFollow .choiceOption').last.click()
            expect(page.locator('.gdFoot .primary')).to_be_enabled()
            page.click('.gdFoot .model-pick')
            expect(page.locator('.gdFollow .choiceTrigger')).to_have_text('手动选择')
            page.click('.gdFollow .choiceTrigger')
            page.locator('.gdFollow .choiceOption').last.click()
            for width in [1240,390,320]:
                page.set_viewport_size({'width':width,'height':820})
                for dark in [False,True]:
                    page.evaluate("dark=>document.body.classList.toggle('night',dark)",dark)
                    expect(page.locator('.gdRow').first).to_be_visible()
                    self.assertTrue(page.locator('#content,.groupDesk,.gdList,.gdTop,.gdRow,.gdFoot').evaluate_all(
                        "els=>els.every(el=>el.scrollWidth<=el.clientWidth+1 && el.getBoundingClientRect().right<=innerWidth+1)"))
                    if os.getenv('GROUP_SCREEN_DIR') and (width,dark) in ((1240,False),(390,True)):
                        page.screenshot(animations='disabled',path=str(Path(os.environ['GROUP_SCREEN_DIR'])/f'desk-{width}.png'))
            page.locator('.gdTab').nth(1).click()
            expect(page.locator('.gdRow:visible')).to_have_count(20)
            page.locator('.gdRow:visible').first.get_by_text('严格',exact=True).click()
            page.click('.gdControls [data-period="30"]')
            expect(page.locator('.gdControls [data-period="30"]')).to_have_attribute('aria-pressed','true')
            page.fill('.gdControls input','技术交流 20')
            expect(page.locator('.gdRow:visible')).to_have_count(1)
            page.locator('.gdRow:visible').get_by_text('监听',exact=True).click()
            page.click('.gdFoot .primary')
            expect(page.locator('.gdFoot .primary')).to_be_disabled()
            page.wait_for_function("document.querySelector('.gdFoot .model-pick').hidden")
            self.assertEqual(len(saved[0]['groups']),40)
            self.assertEqual(saved[0]['followFolder'],5)
            expect(page.locator('.gdFollow small')).to_contain_text('15 分钟')
            self.assertTrue(saved[0]['groups'][0]['strict_prefilter'])
            self.assertTrue(saved[0]['groups'][20]['enabled'])
            self.assertTrue(saved[0]['groups'][1]['enabled'])
            timings=page.evaluate("""() => {
                const q=document.querySelector('.gdControls input'),t=[];
                for(let i=0;i<24;i++){
                  q.value=i%2?'技术交流':'';
                  const start=performance.now();
                  q.dispatchEvent(new Event('input'));
                  t.push(performance.now()-start);
                }
                return t.sort((a,b)=>a-b)[22];
            }""")
            print('40 rows search handler p95 ms',timings)
            self.assertFalse(errors)
            browser.close()
