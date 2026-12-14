"""Run with PANEL_BROWSER_TEST=1 and Playwright + Edge installed. Uses only temporary contacts."""
import os
import threading
import unittest
from pathlib import Path
from wsgiref.simple_server import make_server, WSGIRequestHandler, WSGIServer

import operator_web as web
import test_operator_list as fixtures


class BrowserServer(WSGIServer):
    request_queue_size = 32


class Quiet(WSGIRequestHandler):
    def log_message(self, *args):
        pass


@unittest.skipUnless(os.getenv('PANEL_BROWSER_TEST'), 'opt-in browser integration')
class BrowserTests(unittest.TestCase):
    def test_contact_workflow(self):
        from playwright.sync_api import sync_playwright, expect
        data = fixtures.OperatorListTests()
        self.addCleanup(data.doCleanups)
        data.setUp()
        data.vendors([55, 56, *range(100, 116)])
        data.buyers()
        with data.pipeline.db as db:
            for i, name in enumerate(['海风科技', '珊瑚', '小张 · 云服务', '林檎', '北岸工作室', '青柠', '山川']):
                db.execute('UPDATE upstream_profiles SET display_name=? WHERE sender_peer=?', (name, str(100+i)))
        server = make_server('127.0.0.1', 0, web.Panel(web.Directory(data.config), 'test-code'), handler_class=Quiet, server_class=BrowserServer)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        errors = []
        with sync_playwright() as engine:
            browser = engine.chromium.launch(channel='msedge', headless=True)
            page = browser.new_page(viewport={'width': 1320, 'height': 900}, reduced_motion='reduce')
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.set_default_timeout(6000)
            page.goto('http://127.0.0.1:%d/' % server.server_port)
            page.fill('#key', 'test-code')
            page.click('#sign button')
            expect(page.locator('#total')).to_have_text('19')
            expect(page.locator('.person')).to_have_count(15)
            expect(page.locator('.detail:visible')).to_have_count(0)
            page.click('#next')
            expect(page.locator('.person')).to_have_count(4)
            page.click('#prev')
            page.locator('.mark input').first.check()
            expect(page.locator('.contacted')).to_have_count(1)
            page.reload()
            expect(page.locator('#done')).to_have_text('1')
            for width in [1320, 768, 390, 320]:
                page.set_viewport_size({'width': width, 'height': 900})
                self.assertTrue(page.evaluate('document.documentElement.scrollWidth <= innerWidth'))
                if os.getenv('PANEL_PREVIEW') and width in [1320, 390]:
                    page.screenshot(path=Path(os.environ['PANEL_PREVIEW']) / f'panel-{width}.png')
            data.config.stop.touch()
            web.runtime.write_status(data.config, phase='stopping', watch_groups={'group':{'status':'watching'}},
                analysis_pipelines={'upstream':True,'downstream':True}, upstream={'pending':93,'failed':2},
                jev_backlog={'pending':12000}, review={'queue':{'pending':3}}, phase_since=1700000000)
            page.click('#statusTab')
            expect(page.locator('#condition')).to_have_text('已按指令停止')
            expect(page.locator('#scope')).to_have_text('最后一次运行记录')
            expect(page.locator('.metric')).to_have_count(4)
            expect(page.locator('#alerts')).to_contain_text('上游队列')
            for width in [1320, 768, 390, 320]:
                page.set_viewport_size({'width': width, 'height': 900})
                self.assertTrue(page.evaluate('document.documentElement.scrollWidth <= innerWidth'))
            data.config.stop.unlink()
            page.click('#refresh')
            expect(page.locator('#condition')).to_have_text('疑似异常退出')
            page.click('#contactsTab')
            page.select_option('#state', 'done')
            expect(page.locator('.person')).to_have_count(1)
            page.locator('.mark input').first.uncheck()
            expect(page.locator('.empty')).to_be_visible()
            page.click('#toast button')
            expect(page.locator('.contacted')).to_have_count(1)
            page.select_option('#state', 'all')
            page.click('[data-lane=down]')
            expect(page.locator('.person')).to_have_count(2)
            page.click('[data-lane=up]')
            expect(page.locator('#count')).to_contain_text('18 人')
            page.fill('#query', '@real_buyer')
            expect(page.locator('.person')).to_have_count(1)
            page.click('.toggle')
            expect(page.locator('.tag')).to_have_count(2)
            expect(page.locator('.quote a').first).to_be_visible()
            self.assertTrue(page.evaluate('document.documentElement.scrollWidth <= innerWidth'))
            page.select_option('#depth', '1')
            expect(page.locator('.quote')).to_have_count(0)
            page.get_by_text('展开详情与来源').click()
            expect(page.locator('.quote').first).to_be_visible()
            page.select_option('#depth', '2')
            page.fill('#query', '')
            expect(page.locator('.detail:visible h3')).to_have_count(15, timeout=15000)
            page.select_option('#depth', '0')
            expect(page.locator('.detail:visible')).to_have_count(0)
            page.click('#logout')
            expect(page.locator('#login')).to_be_visible()
            expect(page.locator('.person')).to_have_count(0)
            self.assertEqual(errors, [])
            browser.close()
