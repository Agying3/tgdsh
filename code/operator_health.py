"""Panel service indicators. No bot writes, Telegram clients or automatic model calls."""
import json
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import jev_classify
import operator_monitor
import operator_runtime_control
import web_runtime
from model_review_adapter import ModelReviewAdapter, ModelReviewConfig, ReviewValidationError, provider_host
from review_notify import purchase_score

SERVICES = ('telegram', 'jev', 'llm')
SAMPLE = '今天阳光很好。'


def failure_reason(error):
    # Only fixed categories cross the panel boundary. Provider errors may echo credentials.
    text = str(error)
    match = re.search(r'HTTP(?: failure| Error)?[ :]+(\d{3})\b', text, re.I)
    if match:
        code = int(match[1])
        hint = {401: '请核对密钥', 402: '请检查余额', 403: '请检查权限', 404: '请核对地址和模型',
                429: '请求受限，请稍后重试'}.get(code, '服务暂不可用' if code >= 500 else '请求未通过')
        return f'HTTP {code} · {hint}'
    if re.search('timeout|timed out', text, re.I) or isinstance(error, TimeoutError):
        return '请求超时，请稍后再试'
    if isinstance(error, OSError) or re.search('transport failure|network via|connectionerror|urlerror', text, re.I):
        return '连接失败，请检查网络和代理'
    if isinstance(error, (ReviewValidationError, json.JSONDecodeError)) or 'invalid review response' in text:
        return '模型返回格式异常'
    return None


def observations(config):
    data = {'jev': {}, 'llm': {}}
    try:
        with closing(sqlite3.connect(config.database.resolve().as_uri() + '?mode=ro', uri=True, timeout=.2)) as db:
            for service, table, column, direction in (
                    ('jev', 'upstream_review_queue', 'screened_at', 'up'), ('jev', 'jev_results', 'classified_at', 'down'),
                    ('llm', 'upstream_reviews', 'reviewed_at', 'up'), ('llm', 'llm_reviews', 'reviewed_at', 'down')):
                where = " WHERE group_peer!='__operator__'" if table == 'upstream_reviews' else ''
                try:
                    data[service][direction] = db.execute(
                        f"SELECT CAST(strftime('%s',MAX({column})) AS INTEGER) FROM {table}{where}").fetchone()[0]
                except sqlite3.Error:
                    continue
            # @ADR-0007 昨天的积压、证据不够和通知失败都不能作为今天模型断线的依据。
            for table, screened in [('upstream_review_queue', 'score IS NOT NULL'), ('review_queue', '1')]:
                try:
                    rows = db.execute(f"""SELECT {screened}, CAST(strftime('%s',updated_at) AS INTEGER),last_error
                        FROM {table} WHERE status='pending' AND last_error!='' AND datetime(updated_at)>=datetime('now','-30 minutes')
                        AND last_error NOT LIKE 'report enqueue:%' ORDER BY updated_at DESC""")
                    for reviewed, at, error in rows:
                        record = data['llm' if reviewed else 'jev']
                        reason = failure_reason(error)
                        if reason and at > record.get('failed', 0):
                            record.update(failed=at, error=reason)
                except sqlite3.Error:
                    continue
    except (OSError, sqlite3.Error):
        pass
    return data


def telegram_state(s):
    if not s['running'] or s['state'] == 'stopping':
        return 'idle', '未监听'
    if s['state'] in ('stale', 'unknown'):
        return 'warn', '心跳待确认'
    if s['watchAlive'] is False or s['watchStarted'] is False:
        return 'bad', '监听中断'
    if s['failedGroups']:
        return 'warn', f"{s['failedGroups']} 个群异常"
    if s['watchAlive'] and s['watchStarted'] and s['groups']:
        if s['lastGroup'] and s['checked'] - s['lastGroup'] <= 1800 and s['lastGroup'] >= (s['started'] or 0):
            return 'ok', '收信正常'
        return 'warn', '监听中，待收信'
    return 'idle', '等待监听'


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def check_model(target, settings, env):
    prefix = {'jev': 'jev', 'primary': 'model_review', 'fallback': 'model_review_fallback'}[target]
    key_name = {'jev': 'TYPESAFE_API_KEY', 'primary': settings.get('model_review_api_key_env') or 'MODEL_REVIEW_API_KEY',
                'fallback': 'MODEL_REVIEW_FALLBACK_API_KEY'}[target]
    key = env.get(key_name, '').strip()
    url, model = settings.get(prefix + '_endpoint'), settings.get(prefix + '_model')
    if not (key and url and model):
        return 'bad', '地址、模型或密钥未配置完整'
    provider_host(url)
    if target == 'jev':
        payload = {'model': model, 'state': {'message': SAMPLE}, 'questions': {'purchase_intent_score': {
            'type': 'noul', 'instructions': 'Score 0 to 1 for evidence that the author wants to buy CCmax.'}}}
        req = urllib.request.Request(url, data=json.dumps(payload).encode(), headers={
            'Authorization': 'Bearer ' + key, 'Content-Type': 'application/json'})
        proxy = next(iter(jev_classify.PROXIES), settings.get('jev_proxy'))
        opener = urllib.request.build_opener(NoRedirect, urllib.request.ProxyHandler(
            {'http': proxy, 'https': proxy} if proxy else {}))
        with opener.open(req, timeout=10) as response:
            result = json.loads(response.read(65536))
        if not isinstance(result, dict) or purchase_score(result.get('answers')) is None:
            return 'bad', '未返回有效的初筛分数'
    else:
        adapter = ModelReviewAdapter(ModelReviewConfig(url, model, '需要购买 CCmax 的客户',
                                                      timeout_seconds=10, retries=0), api_key=key)
        adapter.review({'text': SAMPLE})
    return 'ok', '通过'


def probe(target, config, settings, env):
    start = time.monotonic()
    try:
        if target == 'telegram':
            state, label = telegram_state(operator_monitor.snapshot(config))
        else:
            state, label = check_model(target, settings, env)
    except Exception as exc:
        state, label = 'bad', failure_reason(exc) or '检查失败，请核对配置'
    return dict(target=target, state=state, label=label, at=int(time.time()), ms=round((time.monotonic()-start)*1000))


def model_state(s, record, tests):
    success = max(record.get('up') or 0, record.get('down') or 0)
    failed = record.get('failed', 0)
    recent = max(success, failed)
    if tests and tests[0]['at'] >= recent and s['checked'] - tests[0]['at'] <= 1800:
        if tests[0]['state'] == 'bad':
            return ('warn', '仅备用通过') if any(t['state'] == 'ok' for t in tests) else ('bad', '检查失败')
        if any(t['state'] == 'bad' for t in tests):
            return 'warn', '备用异常'
        return 'ok', '检查通过'
    if not s['running'] or s['state'] in ('stopping', 'unknown', 'stale', 'paused'):
        return 'idle', '等待运行'
    if not recent or recent < max(s['checked'] - 1800, s['started'] or 0):
        return 'idle', '暂无近期记录'
    if failed >= success:
        return ('warn', '部分失败') if failed == success else ('bad', '最近调用失败')
    return 'ok', '处理正常'


class ServiceHealth:
    def __init__(self, config, label):
        self.config, self.label = config, label
        self.lock = threading.Lock()
        self.cache_lock = threading.Lock()
        self.expires = 0
        self.tests = {}
        self.history = {}
        self.busy = set()
        self.until = {}
        self.generation = 0

    def reset(self):
        with self.lock:
            self.generation += 1
            self.tests.clear()
            self.history.clear()

    def view(self, s):
        with self.cache_lock:
            if time.monotonic() >= self.expires:
                self.cache = observations(self.config)
                self.expires = time.monotonic() + 20
            rows = {key: dict(value) for key, value in self.cache.items()}
        if s['batch'] and s['batchErrors'] and s['lastBatch'] and s['lastBatch'] > rows['jev'].get('failed', 0):
            rows['jev'].update(failed=s['lastBatch'], error=f"下游最近一批有 {s['batchErrors']} 条初筛失败")
        rows['telegram'] = {'received': s['lastGroup'], 'beat': s['heartbeat'], 'groups': s['groups']}
        with self.lock:
            for name, row in rows.items():
                row['tests'] = self.tests.get(name, [])
                state, label = telegram_state(s) if name == 'telegram' else model_state(s, row, row['tests'])
                row.update(state=state, label=label)
        return rows

    def check(self, service):
        names = SERVICES if service == 'all' else (service,)
        with self.lock:
            if any(name in self.busy or self.until.get(name, 0) > time.monotonic() for name in names):
                return 429, {'error': '正在检查或刚刚检查过，请间隔 15 秒再试。'}
            self.busy.update(names)
            generation = self.generation
        try:
            settings = web_runtime.load_runtime_settings(self.config.data, self.config.groups)
            env = operator_runtime_control._runtime_environment(settings, self.config.data.parent)
            targets = [name if name != 'llm' else 'primary' for name in names]
            if 'llm' in names and settings.get('model_review_fallback_model'):
                targets.append('fallback')
            with ThreadPoolExecutor(max_workers=4) as pool:
                results = list(pool.map(lambda target: probe(target, self.config, settings, env), targets))
            with self.lock:
                if generation != self.generation:
                    return 409, {'error': '配置已变更，请重新检查。'}
                tests = {name: [] for name in names}
                for test in results:
                    target = test['target']
                    prefix = {'primary': 'model_review', 'fallback': 'model_review_fallback', 'jev': 'jev'}.get(target)
                    if prefix:
                        test['model'] = self.label(settings.get(prefix + '_model'))
                    history = self.history.setdefault(target, deque(maxlen=10))
                    history.append(test['state'] == 'ok')
                    test.update(passed=sum(history), total=len(history))
                    tests['llm' if target in ('primary', 'fallback') else target].append(test)
                self.tests.update(tests)
            with self.cache_lock:
                self.expires = 0
            return 200, self.view(operator_monitor.snapshot(self.config))
        finally:
            with self.lock:
                self.busy.difference_update(names)
                self.until.update({name: time.monotonic() + 15 for name in names})
