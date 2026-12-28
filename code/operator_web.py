"""Standalone operator address book. No collectors, inference or message dispatch."""
import argparse
import datetime as dt
import hashlib
import hmac
import json
import math
import re
import secrets
import sqlite3
import subprocess
import threading
import time
import urllib.error
import urllib.request
import http.client
from collections import deque
from contextlib import closing
from http.cookies import SimpleCookie, CookieError
from http import HTTPStatus
from urllib.parse import parse_qs, urlsplit
from pathlib import Path

from model_review_adapter import provider_host
import operator_list as roster
import operator_audit
import operator_auth
import operator_monitor
import operator_health
import operator_group_rank
import operator_groups
import operator_statistics
import operator_snapshot_cache
import operator_notifications
import operator_runtime_control
import operator_telegram_login
import upstream_pipeline as upstream
from review_notify import NotificationOutbox
import web_runtime as runtime
from telegram_store import strip_credentials

STATIC = Path(__file__).with_name('operator_web_static')
ASSETS = {'/': 'index.html', '/app.js': 'app.js', '/style.css': 'style.css',
          '/tools.js': 'tools.js', '/tools.css': 'tools.css'}
TYPES = {'.html': 'text/html', '.css': 'text/css', '.js': 'text/javascript', '.svg': 'image/svg+xml'}


def redact(value):
    text = re.sub(r'(?i)(?:sk-|apikey_|api_key_)[a-z0-9_-]{8,}', '[已隐藏]', str(value or ''))
    return strip_credentials(text)


def clean(value, limit=500):
    return ' '.join(redact(value).split())[:limit]


def model_label(value):
    if isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:/-]{0,95}', value) and redact(value) == value:
        return value
    return '未提供'


def body(value, limit=16384):
    text = redact(value)
    return text if len(text) <= limit else text[:limit] + '\n…（仅展示前 %d 字）' % limit


_MODEL_CONFIG_FIELDS = {
    'jev_endpoint': 'JEV 地址', 'jev_model': 'JEV 模型',
    'model_review_endpoint': '复核模型地址', 'model_review_model': '复核模型',
    'model_review_fallback_endpoint': '兜底模型地址', 'model_review_fallback_model': '兜底模型',
}
_JEV_LIMIT_FIELDS = {'jev_workers': 'JEV 并发数', 'jev_rate_per_minute': 'JEV 请求速率'}
_SECRET_FIELDS = {'jev_api_key': 'TYPESAFE_API_KEY', 'model_review_api_key': 'MODEL_REVIEW_API_KEY', 'model_review_fallback_api_key': 'MODEL_REVIEW_FALLBACK_API_KEY'}


def _valid_endpoint(value, label):
    if not isinstance(value, str) or not value.strip() or len(value) > 300:
        raise ValueError(label + '不能为空')
    parsed = urlsplit(value.strip())
    local = parsed.scheme == 'http' and parsed.hostname in {'localhost', '127.0.0.1', '::1'}
    if (parsed.scheme != 'https' and not local) or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError(label + '必须使用 HTTPS（本机调试可用回环 HTTP）')
    if parsed.query or parsed.fragment or '\\' in value or any(c.isspace() for c in value.strip()):
        raise ValueError(label + '不能包含查询参数、片段或空白字符')
    return value.strip().rstrip('/')


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def available_models(directory, payload):
    if not isinstance(payload, dict) or set(payload) - {'endpoint', 'api_key', 'provider'}:
        raise ValueError('模型列表请求格式无效')
    provider = payload.get('provider', 'primary')
    if provider not in ('primary', 'fallback'):
        raise ValueError('模型服务类型无效')
    endpoint = _valid_endpoint(payload.get('endpoint'), '复核模型地址')
    key = payload.get('api_key', '')
    if not isinstance(key, str) or len(key) > 1000:
        raise ValueError('密钥格式无效')
    key = key.strip()
    if not key:
        config = directory.config
        with directory.lock:
            settings = runtime.load_runtime_settings(config.data, config.groups)
            env = operator_runtime_control._runtime_environment(settings, config.data.parent)
        endpoint_field = 'model_review_endpoint' if provider == 'primary' else 'model_review_fallback_endpoint'
        secret_name = str(settings.get('model_review_api_key_env') or 'MODEL_REVIEW_API_KEY') if provider == 'primary' else 'MODEL_REVIEW_FALLBACK_API_KEY'
        # 只允许复用相同供应商已保存的密钥，绝不跨地址借用。
        if endpoint != str(settings.get(endpoint_field) or '').rstrip('/'):
            raise ValueError('使用新地址拉取时，请填写该供应商对应的 API Key')
        key = env.get(secret_name, '').strip()
    if not key or not key.isascii() or not key.isprintable():
        raise ValueError('请填写有效的复核模型 API Key')
    url = endpoint.removesuffix('/chat/completions').rstrip('/') + '/models'
    try:
        request = urllib.request.Request(url, headers={'Authorization': 'Bearer ' + key, 'Accept': 'application/json'})
        with urllib.request.build_opener(_NoRedirect).open(request, timeout=10) as response:
            raw = response.read(2097153)
        if len(raw) > 2097152:
            raise ValueError()
        data = json.loads(raw)
    except urllib.error.HTTPError as exc:
        raise ValueError(f'拉取失败（HTTP {exc.code}），请检查地址、密钥和模型列表权限') from None
    except (OSError, http.client.HTTPException, ValueError, RecursionError):
        raise ValueError('模型列表不可用，请检查地址或手动填写模型名') from None
    rows = data.get('data') if isinstance(data, dict) else data
    ids = {item.get('id') for item in rows if isinstance(item, dict) and isinstance(item.get('id'), str)} if isinstance(rows, list) else set()
    names = sorted((name for name in ids if 0 < len(name) <= 300 and name.isprintable()
                    and name == name.strip() and key not in name and redact(name) == name), key=str.casefold)
    if not names:
        raise ValueError('服务未返回可用模型，请手动填写模型名')
    return {'models': names}


def _config_secret_view(value):
    if not value:
        return {'configured': False, 'tail': ''}
    return {'configured': True, 'tail': value[-4:] if len(value) > 4 else ''}


def runtime_config_view(directory):
    settings = runtime.load_runtime_settings(directory.config.data, directory.config.groups)
    secrets = runtime.load_runtime_secrets(directory.config.data.parent)
    legacy = bool(settings.get('model_review_fallback_model') and not settings.get('model_review_fallback_endpoint'))
    if legacy:
        settings = settings | {'model_review_fallback_model': ''}
    limits = runtime.jev_limits(settings)
    visible_settings = {key: settings.get(key, '') for key in _MODEL_CONFIG_FIELDS}
    visible_settings.update(jev_workers=limits['workers'], jev_rate_per_minute=limits['rate_per_minute'])
    return {
        'legacyFallbackDisabled': legacy,
        'settings': visible_settings,
        'secrets': {key: _config_secret_view(secrets.get(env_name, '')) for key, env_name in _SECRET_FIELDS.items()},
        'restartRequired': False,
    }


def save_runtime_config(directory, payload):
    if not isinstance(payload, dict):
        raise ValueError('配置格式无效')
    allowed = set(_MODEL_CONFIG_FIELDS) | set(_JEV_LIMIT_FIELDS) | set(_SECRET_FIELDS) | {'clear_jev_key', 'clear_model_review_key', 'clear_model_review_fallback_key'}
    if any(key not in allowed for key in payload):
        raise ValueError('包含不支持的配置字段')
    settings = {}
    for key, label in _MODEL_CONFIG_FIELDS.items():
        if key in payload:
            value = payload[key]
            if key.startswith('model_review_fallback_') and isinstance(value, str) and not value.strip():
                settings[key] = ''
                continue
            if not isinstance(value, str) or not value.strip() or len(value.strip()) > 300:
                raise ValueError(label + '不能为空')
            settings[key] = _valid_endpoint(value, label) if key.endswith('endpoint') else value.strip()
            if not key.endswith('endpoint') and ('\n' in settings[key] or '\r' in settings[key]):
                raise ValueError(label + '不能包含换行')
    for key, label in _JEV_LIMIT_FIELDS.items():
        if key not in payload:
            continue
        value = payload[key]
        if key == 'jev_workers':
            if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= runtime.JEV_MAX_WORKERS:
                raise ValueError(f'{label}必须是 1 到 {runtime.JEV_MAX_WORKERS} 的整数')
            settings[key] = value
        else:
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)) or not 1 <= float(value) <= runtime.JEV_MAX_RATE_PER_MINUTE:
                raise ValueError(f'{label}必须在 1 到 {runtime.JEV_MAX_RATE_PER_MINUTE:g} RPM 之间')
            settings[key] = float(value)
    current = runtime.load_runtime_settings(directory.config.data, directory.config.groups)
    if current.get('model_review_fallback_model') and not current.get('model_review_fallback_endpoint'):
        settings.setdefault('model_review_fallback_model', '')
    secrets = {}
    for field, env_name in _SECRET_FIELDS.items():
        value = payload.get(field)
        if value is not None:
            if not isinstance(value, str) or len(value) > 1000 or '\n' in value or '\r' in value:
                raise ValueError('密钥格式无效')
            if value.strip():
                secrets[env_name] = value.strip()
    if payload.get('clear_jev_key'):
        secrets['TYPESAFE_API_KEY'] = ''
    if payload.get('clear_model_review_key'):
        secrets['MODEL_REVIEW_API_KEY'] = ''
    if payload.get('clear_model_review_fallback_key'):
        secrets['MODEL_REVIEW_FALLBACK_API_KEY'] = ''
        settings.update(model_review_fallback_model='', model_review_fallback_endpoint='')
    previous_limits = runtime.jev_limits(current)
    merged = current | settings
    next_limits = runtime.jev_limits(merged)
    jev_limits_changed = (previous_limits['workers'] != next_limits['workers']
                          or not math.isclose(previous_limits['rate_per_minute'], next_limits['rate_per_minute']))
    model_settings_changed = any(current.get(key) != settings.get(key)
                                 for key in _MODEL_CONFIG_FIELDS if key in settings)
    fallback_url = merged.get('model_review_fallback_endpoint', '')
    fallback_name = merged.get('model_review_fallback_model', '')
    if bool(fallback_url) != bool(fallback_name):
        raise ValueError('请同时填写兜底地址和模型，或同时留空关闭兜底')
    if fallback_url:
        provider_host(merged.get('model_review_endpoint', ''))
        provider_host(fallback_url)
        env = operator_runtime_control._runtime_environment(current, directory.config.data.parent)
        backup = secrets.get('MODEL_REVIEW_FALLBACK_API_KEY', env.get('MODEL_REVIEW_FALLBACK_API_KEY', '')).strip()
        primary = secrets.get('MODEL_REVIEW_API_KEY', env.get(current.get('model_review_api_key_env') or 'MODEL_REVIEW_API_KEY', '')).strip()
        if not primary or not backup:
            raise ValueError('启用兜底时请分别配置主模型和兜底模型的 API Key')
        if primary == backup:
            raise ValueError('主模型和兜底模型的 API Key 不能相同')
    elif secrets.get('MODEL_REVIEW_FALLBACK_API_KEY'):
        raise ValueError('请同时填写兜底地址和模型')
    elif current.get('model_review_fallback_endpoint'):
        secrets['MODEL_REVIEW_FALLBACK_API_KEY'] = ''
    if 'MODEL_REVIEW_API_KEY' in secrets and current.get('model_review_api_key_env'):
        settings['model_review_api_key_env'] = 'MODEL_REVIEW_API_KEY'
    if settings:
        for field, name in _SECRET_FIELDS.items():
            address = field.removesuffix('_api_key') + '_endpoint'
            if settings.get(address) and settings[address] != str(current.get(address) or '').rstrip('/') and not secrets.get(name):
                raise ValueError('更换 API 地址时请同时填写该服务的密钥')
        runtime.save_runtime_settings(directory.config.data, directory.config.groups, settings)
    if secrets:
        runtime.save_runtime_secrets(directory.config.data.parent, secrets)
    return runtime_config_view(directory) | {
        'restartRequired': bool(model_settings_changed or secrets),
        'jevLimitsChanged': jev_limits_changed,
    }


def attribution(kind):
    return {'user_verified': '用户已验证', 'operator_provided_unverified': '用户提供 · 未核实'}.get(kind, '群内自述')


def sent(row):
    stamp = str(row.get('time') or row.get('message_time') or '')
    try:
        if stamp.isdecimal():
            return dt.datetime.fromtimestamp(int(stamp), dt.timezone.utc).isoformat()
        date = dt.datetime.fromisoformat(stamp.replace(' (+08:00)', '+08:00'))
        return (date if date.tzinfo else date.replace(tzinfo=dt.timezone.utc)).astimezone(dt.timezone.utc).isoformat()
    except (OverflowError, OSError, ValueError):
        return ''


def index_groups(db, people):
    by_peer = {p['peer']: p for p in people.values()}
    for p in people.values():
        p['groups'] = set()
        p['time'] = ''

    def add(p, row):
        if name := clean(row.get('group_name'), 100):
            p['groups'].add(name)
        p['time'] = max(p['time'], sent(row))

    for peer, payload in db.execute("""SELECT r.sender_peer,q.payload_json FROM upstream_reviews r
            JOIN upstream_review_queue q USING(group_peer,message_id,sender_peer)
            WHERE r.decision!='not_supplier'"""):
        if peer in by_peer and 'up' in by_peer[peer]:
            add(by_peer[peer], roster.parse_object(payload))
    for p in people.values():
        for row in p.get('down', []):
            add(p, row)


def source(row, lane):
    group, mid = row.get('group_peer'), str(row.get('message_id') or '')
    ref = hashlib.sha256(f'{group}:{mid}'.encode()).hexdigest()[:24] if group and mid.isdecimal() else ''
    original = {k: body(row.get(k)) for k in ('evidence', 'text')}
    quote = upstream._quote(original)
    return dict(lane=lane, group=clean(row.get('group_name'), 100), time=sent(row), ref=ref,
                quote='' if '[已隐藏]' in quote else quote,
                full=original['text'] or original['evidence'], kind=attribution(row.get('source_kind')),
                reason=clean(row.get('reason')), link=upstream._source_link(dict(row, group_handle=row.get('group_handle') or row.get('handle'))))


def readonly_view(value, hidden_terms=()):
    """Remove identity and Telegram navigation data before it reaches readonly clients."""
    terms = sorted((str(term) for term in hidden_terms if term), key=len, reverse=True)
    pattern = re.compile(r"https?://t\.me/[^\s<>\"']+", re.IGNORECASE)
    def scrub(text):
        text = pattern.sub('[Telegram 链接已隐藏]', text)
        for term in terms:
            text = re.sub(re.escape(term), '[已隐藏]', text, flags=re.IGNORECASE)
        return text
    def walk(item):
        if isinstance(item, dict):
            result = {}
            for key, child in item.items():
                if key in ('username', 'link', 'group', 'group_name'):
                    result[key] = ''
                elif key == 'groups':
                    result[key] = []
                else:
                    result[key] = walk(child)
            return result
        if isinstance(item, list):
            return [walk(child) for child in item]
        if isinstance(item, str):
            return scrub(item)
        return item
    return walk(value)


def readonly_groups(value):
    """Keep aggregate group counts while withholding group names from readonly users."""
    if not isinstance(value, dict):
        return value
    result = dict(value)
    if isinstance(result.get('groups'), list):
        result['groups'] = [dict(item, name='群名已隐藏') if isinstance(item, dict) else item
                            for item in result['groups']]
    return result


def surrounding(db, group, mid):
    def nearby(comparator, order):
        rows = db.execute(f"""SELECT sender,text,message_time FROM messages WHERE group_peer=?
                AND CAST(message_id AS INTEGER) {comparator} ? AND trim(text)<>''
                ORDER BY CAST(message_id AS INTEGER) {order} LIMIT 20""", (group, int(mid)))
        return [dict(sender=clean(r['sender'], 96), text=body(r['text'], 500), time=sent(dict(r))) for r in rows]
    return dict(before=nearby('<', 'DESC')[::-1], after=nearby('>', 'ASC'))


def detail(db, person, context=None):
    fields, notes, sources, proof = [], [], [], {}
    origins = {}

    if person.get('relay_hidden'):
        notes.append(['上游复核', '疑似代发上游已隐藏 · ' + clean(person.get('relay_reason'), 140)])

    def append(row, lane):
        item = source(row, lane)
        sources.append(item)
        if item['ref']:
            origins[item['ref']] = row['group_peer'], row['message_id']

    if 'up' in person and not person.get('relay_hidden'):
        up = person['up']
        notes.append(['明确供货' if up['decision'] == 'supplier' else '潜在上游', clean(up['summary']) or '供货关系待核实'])
        for key, label in upstream.FIELD_LABELS.items():
            entry = up['details'].get(key)
            if isinstance(entry, dict) and entry.get('value'):
                fields.append([label, clean(entry['value']), attribution(entry.get('source_kind')), clean(entry.get('time'), 45)])
                proof[label] = dict(quote=clean(entry.get('evidence'), 700),
                                    group='' if entry.get('group_peer') == '__operator__' else clean(entry.get('group_name'), 100))
        # Start with reviews for this contact, then look up matching source payloads by key.
        rows = db.execute('''SELECT r.group_peer,r.message_id,r.reason,r.evidence,q.payload_json FROM upstream_reviews r
            CROSS JOIN upstream_review_queue q USING(group_peer,message_id,sender_peer)
            WHERE r.sender_peer=? AND r.decision!='not_supplier' ORDER BY (r.decision='supplier') DESC, r.reviewed_at DESC, r.rowid DESC LIMIT 30''', (person['peer'],))
        for row in rows:
            payload = roster.parse_object(row['payload_json'])
            item = dict(payload, evidence=row['evidence'], reason=row['reason'], source_kind='group')
            if payload:
                item.update(group_peer=row['group_peer'], message_id=row['message_id'])
            append(item, '上游')
        # 与 Telegram 卡片一致，优先展示包含关键供货条件的单条原话。
        signals = ('现签', '注入', 'RPM', '不复用', '先用后付')
        sources.sort(key=lambda item: (sum(word in item['quote'] for word in signals), item['time']), reverse=True)
        for row in db.execute('''SELECT r.reason,r.evidence,n.content AS text,n.source_kind,n.created_at AS time FROM upstream_reviews r
            JOIN upstream_operator_note_queue n ON n.incoming_message_id=r.message_id AND n.sender_peer=r.sender_peer
            WHERE r.group_peer='__operator__' AND r.sender_peer=? AND r.decision!='not_supplier'
            ORDER BY r.reviewed_at DESC LIMIT 30''', (person['peer'],)):
            append(dict(row), '上游')
    if 'down' in person:
        down = person['down']
        notes.append(['下游客户', clean(down[0]['reason'] or down[0]['evidence'])])
        for row in down[:30]:
            append(row, '下游')
    if context is not None:
        # @ADR-0007 只允许查看当前联系人的已展示来源，不能由浏览器指定任意群和消息号。
        return surrounding(db, *origins[context]) if context in origins else None
    return dict(username=person['username'], notes=notes, fields=fields, sources=sources, proof=proof)


class Directory:
    def __init__(self, config):
        self.config = config
        self.state_path = config.data / 'lead-states.sqlite3'
        if not config.database.is_file():
            raise FileNotFoundError('未找到已有机器人名单库，请核对 --data')
        # Cache publication, roster rebuilds, and contact writes use separate locks.
        # A slow snapshot rebuild must never hold up a click on 'contacted'.
        self.lock = threading.Lock()
        self.load_lock = threading.Lock()
        self.contact_lock = threading.Lock()
        self.people = None
        self.version = None
        self.contact_revision = 0
        self.polled_stamp = None
        self.poll_after = 0.0

    def _file_stamp(self, databases):
        def modified(path):
            try:
                return path.stat().st_mtime_ns
            except FileNotFoundError:
                return None
        return tuple(modified(path) for db in databases
                     for path in (db, Path(str(db) + '-wal')))

    def stamp(self):
        # Roster changes only: used by the lightweight browser revision poll.
        return self._file_stamp((self.config.database, self.state_path))

    def metrics_stamp(self):
        # Statistics and group ranking also depend on the outbox (manual group grades
        # and notification attribution). Keep this separate so a grade change does not
        # reload the roster in every open browser tab.
        return self._file_stamp((self.config.database, self.state_path, self.config.outbox))

    def change_token(self):
        # Opaque, cheap revision for browser invalidation; it never loads the roster.
        with self.lock:
            # {意图：合并高频入库写入，短时间内不为每次 WAL 变化刷新完整名单。}
            if time.monotonic() >= self.poll_after:
                self.polled_stamp = self.stamp()
                self.poll_after = time.monotonic() + 30
            revision = (self.polled_stamp, self.contact_revision)
        return hashlib.sha256(repr(revision).encode('ascii')).hexdigest()[:20]

    def metrics_token(self):
        return hashlib.sha256(repr(self.metrics_stamp()).encode('ascii')).hexdigest()[:20]

    def load(self, *, wait_for_fresh=False):
        # @ADR-0007：只复用 #list 的身份与历史联系规则，网页不创建 WebRuntime 或投递通知。
        stamp = self.stamp()
        with self.lock:
            if self.version == stamp and self.people is not None:
                return self.people
        # Only one expensive rebuild per directory. Keep the prior complete snapshot
        # readable while this runs so contact actions can resolve stable person numbers.
        with self.load_lock:
            stamp = self.stamp()
            with self.lock:
                generation = self.contact_revision
                if self.version == stamp and self.people is not None:
                    return self.people
            with closing(upstream.UpstreamPipeline(self.config.database, self.config.outbox, threshold=self.config.threshold)) as pipeline, \
                    closing(roster.commands.LeadStates(str(self.state_path))) as states:
                people = roster._load(pipeline, states)
                hidden_upstream_peers = {p['peer'] for p in people.values()
                                         if 'up' in p and p.get('relay_hidden')}
                index_groups(pipeline.db, people)
            with self.lock:
                self.people = people
                self.hidden_upstream_peers = hidden_upstream_peers
                self.hidden_peers = hidden_upstream_peers
                if generation == self.contact_revision:
                    self.version = stamp
                return self.people

    def _cached_people(self):
        with self.lock:
            people = self.people
        # A cold start has no stable number-to-peer map yet; the first read builds it.
        return people if people is not None else self.load()

    def invalidate(self):
        with self.lock:
            self.version = None
            self.contact_revision += 1

    def listing(self, role="admin", *, wait_for_fresh=False):
        all_people = list(self.load(wait_for_fresh=wait_for_fresh).values())
        hidden_count = len(getattr(self, 'hidden_upstream_peers', ()))
        people = [self.display_person(p) for p in all_people]
        people = [p for p in people if p is not None]
        people.sort(key=roster._rank, reverse=True)
        lock = runtime.InstanceLock(self.config.lock)
        running = not lock.acquire()
        lock.release()
        listed = []
        for p in people:
            item = dict(number=p['number'], name=clean(p['name'], 96) or '未命名联系人',
                        groups=sorted(p['groups']), time=p['time'],
                        facts={k: clean(v.get('value'), 300) for k, v in p.get('up', {}).get('details', {}).items()
                               if k in upstream.FIELDS and isinstance(v, dict)},
                        upSummary=clean(p.get('up', {}).get('summary'), 100),
                        downSummary=clean(p['down'][0]['reason'] or p['down'][0]['evidence'], 100) if 'down' in p else '',
                        username=p['username'], up='up' in p, down='down' in p, contacted=p['contacted'])
            item['relayHidden'] = bool(p.get('relay_hidden'))
            item['relayReason'] = clean(p.get('relay_reason'), 140) if p.get('relay_hidden') else ''
            if item['relayHidden']:
                item['upSummary'] = '疑似代发上游已隐藏 · ' + (item['relayReason'] or '命中已知标识')
            if role == 'readonly':
                item = readonly_view(item, [p.get('username'), *p.get('groups', ())])
            listed.append(item)
        return dict(running=running, relayHiddenCount=hidden_count, people=listed)

    def display_person(self, person):
        visible = dict(person)
        if visible.get('relay_hidden'):
            visible.pop('up', None)
        # Pure contact-history rows remain addressable after restoring them; only a hidden
        # upstream row without a downstream lane stays out of the normal directory.
        if not visible.get('up') and not visible.get('down') and visible.get('relay_hidden'):
            return None
        return visible

    def person(self, number, action, context=None, role='admin'):
        raw = self._cached_people().get(number)
        if not raw:
            return None
        p = self.display_person(raw)
        if p is None:
            return None
        if not action:
            with closing(sqlite3.connect(self.config.database, timeout=5)) as db:
                db.row_factory = sqlite3.Row
                result = detail(db, p, context)
            if role == 'readonly':
                terms = [p.get('username'), *(p.get('groups') or ())]
                result = readonly_view(result, terms)
            return result
        with self.contact_lock, closing(sqlite3.connect(self.config.database, timeout=5)) as db:
            with db:
                roster.set_contacts(db, {p['peer']: p['name']},
                                    'contacted' if action == 'contact' else 'restored')
        self.invalidate()
        return {'contacted': action == 'contact'}

    def bulk_contact(self, numbers, action):
        people = self._cached_people()
        selected = [self.display_person(people[number]) if number in people else None for number in numbers]
        if not selected or any(p is None for p in selected):
            return None
        contacted = action == 'contact'
        peers = {p['peer']: p['name'] for p in selected}
        with self.contact_lock, closing(sqlite3.connect(self.config.database, timeout=5)) as db:
            with db:
                roster.set_contacts(db, peers, 'contacted' if contacted else 'restored')
        self.invalidate()
        return {'contacted': contacted, 'numbers': numbers}



class Panel:
    def __init__(self, directory, credentials, cloudflare_host=None):
        self.cloudflare_host = cloudflare_host
        self.directory = directory
        self.telegram = operator_telegram_login.TelegramLogin(directory.config)
        self.health = operator_health.ServiceHealth(directory.config, model_label)
        self.user_store = credentials if isinstance(credentials, operator_auth.UserStore) else None
        self.digest = None if self.user_store else hashlib.sha256(str(credentials).encode()).digest()
        self.sessions = {}
        self.attempts = deque()
        self.lock = threading.Lock()
        self.snapshots = operator_snapshot_cache.SnapshotCache()
        self.group_lock = threading.Lock()
        self.discovery = None

    def _invalidate_people_snapshots(self):
        for role in ('admin', 'readonly'):
            self.snapshots.invalidate(('people', role))

    def _running(self):
        lock = runtime.InstanceLock(self.directory.config.lock)
        try:
            return not lock.acquire()
        finally:
            lock.release()

    def _discover(self):
        # @ADR-0007 停机时串行使用登录客户端。若运行器已启动，交由它消费刷新请求。
        config = self.directory.config
        with self.telegram.lock:
            gate = runtime.InstanceLock(config.data / 'directory.lock')
            if not gate.acquire():
                return
            try:
                if self._running() or operator_groups.refresh_status(config).get('status') != 'queued':
                    return
                def discover():
                    self.telegram._available()
                    argv = operator_telegram_login.command(config)
                    return runtime.gotd_collector.GotdCollector(argv[0], prefix=argv[1:]).discover(directory=True)
                operator_groups.refresh(config, discover, runtime.read_telegram_folders)
            finally:
                gate.release()

    def __call__(self, env, start):
        public = self.cloudflare_host and env.get('HTTP_HOST', '').split(':')[0].lower() not in ('localhost', '127.0.0.1')

        def send(status, data=None, mime='application/json', cookie=None):
            body = data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=False).encode()
            headers = [('Content-Type', mime + '; charset=utf-8'), ('Cache-Control', 'no-store'),
                       ('Referrer-Policy', 'no-referrer'), ('X-Content-Type-Options', 'nosniff'),
                       ('Content-Security-Policy', "default-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")]
            if status == 308:
                headers.append(('Location', 'https://' + self.cloudflare_host + '/'))
            elif public and status != 403:
                headers.append(('Strict-Transport-Security', 'max-age=86400'))
            if cookie is not None:
                local = env.get('HTTP_HOST', '').split(':')[0] in ('localhost', '127.0.0.1')
                flags = '; Path=/; HttpOnly; SameSite=Strict' + ('' if local else '; Secure')
                headers.append(('Set-Cookie', 'panel=' + cookie + flags + ('; Max-Age=43200' if cookie else '; Max-Age=0')))
            start(f'{status} {HTTPStatus(status).phrase}', headers)
            return [body]

        path, method = env['PATH_INFO'], env['REQUEST_METHOD']
        if public:
            # @ADR-0007 Tunnel 在回环地址用 HTTP 回源，浏览器侧协议由 Cloudflare 提供。
            if env.get('HTTP_HOST', '').lower().split(':')[0] != self.cloudflare_host:
                return send(403)
            try:
                visitor = json.loads(env.get('HTTP_CF_VISITOR', '{}'))
            except (ValueError, RecursionError):
                return send(403)
            scheme = visitor.get('scheme') if isinstance(visitor, dict) else None
            if scheme != 'https':
                return send(308 if scheme == 'http' and method == 'GET' else 403)
        if method == 'GET' and path in ASSETS:
            asset = STATIC / ASSETS[path]
            return send(200, asset.read_bytes(), TYPES[asset.suffix])
        if method not in ('GET', 'POST'):
            return send(405)
        if method == 'POST' and env.get('HTTP_X_PANEL') != '1':
            return send(403)
        cookies = SimpleCookie()
        try:
            cookies.load(env.get('HTTP_COOKIE', ''))
        except CookieError:
            return send(401)
        token = cookies['panel'].value if 'panel' in cookies else ''
        now = time.monotonic()
        with self.lock:
            self.sessions = {k: v for k, v in self.sessions.items() if v[0] > now}
            if path == '/api/login' and method == 'POST':
                while self.attempts and self.attempts[0] < now - 60:
                    self.attempts.popleft()
                if len(self.attempts) >= 15:
                    return send(429)
                try:
                    size = int(env.get('CONTENT_LENGTH') or 0)
                except (TypeError, ValueError):
                    return send(400)
                if not 0 < size <= 8192:
                    return send(400)
                raw = env['wsgi.input'].read(size)
                if self.user_store:
                    try:
                        payload = json.loads(raw.decode('utf-8'))
                        valid_shape = isinstance(payload, dict) and set(payload) == {'username', 'password'}
                        user = self.user_store.verify(payload.get('username'), payload.get('password')) if valid_shape else None
                    except (ValueError, TypeError, UnicodeDecodeError, RecursionError):
                        user = None
                else:
                    ok = hmac.compare_digest(hashlib.sha256(raw).digest(), self.digest)
                    user = {'username': 'operator', 'role': 'admin'} if ok else None
                if not user:
                    self.attempts.append(now)
                    return send(401)
                token = secrets.token_urlsafe(32)
                if len(self.sessions) >= 32:
                    self.sessions.pop(next(iter(self.sessions)))
                self.sessions[token] = (now + 43200, secrets.token_urlsafe(32), user)
                return send(200, {'user': user, 'csrf': self.sessions[token][1]}, cookie=token)
            if token not in self.sessions:
                return send(401)
            session = self.sessions[token]
            csrf, user = session[1], session[2]
            if method == 'POST' and env.get('HTTP_X_CSRF') != csrf:
                return send(403)
            if path == '/api/logout' and method == 'POST':
                del self.sessions[token]
                self.telegram.cancel(token)
                return send(200, {}, cookie='')
        try:
            if path in ('/api/telegram/begin', '/api/telegram/status', '/api/telegram/cancel'):
                if method != 'POST' or user['role'] != 'admin':
                    return send(403)
                operation = path.rsplit('/', 1)[-1]
                try:
                    result = {'begin': self.telegram.begin, 'status': self.telegram.status,
                              'cancel': self.telegram.cancel}[operation](token)
                except RuntimeError as exc:
                    return send(409, {'error': str(exc)})
                except (OSError, subprocess.SubprocessError):
                    return send(503, {'error': '本机登录服务暂不可用。'})
                if operation != 'status':
                    with closing(NotificationOutbox(self.directory.config.outbox)) as box:
                        operator_audit.record(box.db, user['username'], 'telegram.' + operation, result['state'])
                return send(200, result)
            if path == '/api/notifications':
                action = ''
                if method == 'POST':
                    try:
                        size = int(env.get('CONTENT_LENGTH') or 0)
                        if not 0 < size <= 2048:
                            return send(400)
                        action = env['wsgi.input'].read(size).decode('ascii')
                    except (ValueError, TypeError, UnicodeDecodeError):
                        return send(400)
                    if not operator_notifications.valid_action(action):
                        return send(400)
                    if user['role'] != 'admin' and not action.startswith(('read:', 'through:')):
                        return send(403)
                admins = tuple(sorted(name for name, item in self.user_store.users.items()
                                      if item['role'] == 'admin')) if self.user_store else ()
                result = operator_notifications.inbox(self.directory, action, user['username'], user['role'], admins)
                if method == 'GET':
                    with closing(NotificationOutbox(self.directory.config.outbox)) as box:
                        operator_audit.record(box.db, user['username'], 'notification.view')
                return send(200, result)
            if path == '/api/audit' and method == 'GET':
                if user['role'] != 'admin':
                    return send(403)
                with closing(NotificationOutbox(self.directory.config.outbox)) as box:
                    return send(200, {'events': operator_audit.recent(box.db)})
            if path == '/api/revision' and method == 'GET':
                return send(200, {'revision': self.directory.change_token()})
            if path in ('/api/groups', '/api/groups/config', '/api/groups/refresh'):
                if user['role'] != 'admin':
                    return send(403)
                if method != ('GET' if path == '/api/groups' else 'POST'):
                    return send(405)
                try:
                    if path == '/api/groups':
                        period = parse_qs(env.get('QUERY_STRING',''), keep_blank_values=True).get('period',['7'])[0]
                        if period not in ('7','30','all'):
                            return send(400, {'error':'统计周期无效'})
                        ranking = self.snapshots.get(('group-rank',period,'admin'), self.directory.metrics_token(),
                            lambda: operator_group_rank.snapshot(self.directory, period, True))
                        return send(200, operator_groups.snapshot(self.directory, period, ranking, self._running()))
                    with self.group_lock:
                        if path == '/api/groups/refresh':
                            result = operator_groups.request_inventory_refresh(self.directory.config, user['username'])
                            if not self._running() and not (self.discovery and self.discovery.is_alive()):
                                self.discovery = threading.Thread(target=self._discover, daemon=True)
                                self.discovery.start()
                            return send(202, result)
                        size = int(env.get('CONTENT_LENGTH') or 0)
                        if not 0 < size <= 128 * 1024:
                            return send(400)
                        payload = json.loads(env['wsgi.input'].read(size))
                        return send(200, operator_groups.save(self.directory, payload, user['username']))
                except operator_groups.Conflict as exc:
                    return send(409, {'error':str(exc)})
                except (TypeError, ValueError, RecursionError):
                    return send(400, {'error':'群配置无效或不完整，请重新打开群聊'})
                except (OSError, sqlite3.Error):
                    return send(503, {'error':'群目录暂时不可用，请稍后重试'})
            if path == '/api/people/bulk' and method == 'POST':
                if user['role'] != 'admin':
                    return send(403)
                try:
                    size = int(env.get('CONTENT_LENGTH') or 0)
                    if not 0 < size <= 8192:
                        return send(400)
                    payload = json.loads(env['wsgi.input'].read(size).decode('utf-8'))
                except (ValueError, TypeError, UnicodeDecodeError, RecursionError):
                    return send(400)
                if (not isinstance(payload, dict) or set(payload) != {'numbers', 'action'}
                        or payload['action'] not in ('contact', 'restore')
                        or not isinstance(payload['numbers'], list)
                        or not 1 <= len(payload['numbers']) <= 100
                        or any(type(number) is not int or not 1 <= number <= 10**18 - 1 for number in payload['numbers'])):
                    return send(400)
                numbers = list(dict.fromkeys(payload['numbers']))
                result = self.directory.bulk_contact(numbers, payload['action'])
                if result is not None:
                    self._invalidate_people_snapshots()
                return send(404 if result is None else 200, result)
            if path in ('/api/group-rank/7', '/api/group-rank/30', '/api/group-rank/all') and method == 'GET':
                period = path.rsplit('/', 1)[-1]
                key = ('group-rank', period, user['role'])
                result = self.snapshots.get(key, self.directory.metrics_token(),
                    lambda: operator_group_rank.snapshot(self.directory, period, user['role'] == 'admin'))
                return send(200, result)
            if path == '/api/group-grade' and method == 'POST':
                if user['role'] != 'admin':
                    return send(403)
                try:
                    size = int(env.get('CONTENT_LENGTH') or 0)
                    if not 0 < size <= 1024:
                        return send(400)
                    payload = json.loads(env['wsgi.input'].read(size))
                    result = operator_group_rank.save(self.directory, payload, user['username'])
                    for period in ('7', '30', 'all'):
                        self.snapshots.invalidate(('group-rank', period, user['role']))
                    return send(200, result)
                except (ValueError, TypeError, RecursionError):
                    return send(400, {'error': '群聊或等级无效'})
            if path in ('/api/statistics', '/api/statistics/30', '/api/statistics/all') and method == 'GET':
                period = {'/api/statistics': '7', '/api/statistics/30': '30', '/api/statistics/all': 'all'}[path]
                key = ('statistics', period, user['role'])
                result = self.snapshots.get(key, self.directory.metrics_token(),
                    lambda: operator_statistics.snapshot(self.directory, period))
                if user['role'] == 'readonly':
                    result = readonly_groups(result)
                return send(200, result)
            if path in ('/api/runtime/config', '/api/runtime/models'):
                if path.endswith('/models') and method != 'POST':
                    return send(405)
                if user['role'] != 'admin':
                    return send(403)
                if method == 'GET':
                    return send(200, runtime_config_view(self.directory))
                try:
                    size = int(env.get('CONTENT_LENGTH') or 0)
                    if not 0 < size <= 8192:
                        return send(400)
                    payload = json.loads(env['wsgi.input'].read(size).decode('utf-8'))
                    if path.endswith('/models'):
                        return send(200, available_models(self.directory, payload))
                    with self.directory.lock:
                        result = save_runtime_config(self.directory, payload)
                        self.health.reset()
                except (ValueError, TypeError, UnicodeDecodeError, RecursionError) as exc:
                    return send(400, {'error': clean(str(exc), 200) or '配置格式无效'})
                with closing(NotificationOutbox(self.directory.config.outbox)) as box:
                    operator_audit.record(box.db, user['username'], 'runtime.config.update', 'secrets redacted')
                return send(200, result)
            if path == '/api/runtime/check' and method == 'POST':
                if user['role'] != 'admin':
                    return send(403)
                try:
                    size = int(env.get('CONTENT_LENGTH') or 0)
                    if not 0 < size <= 128:
                        return send(400)
                    payload = json.loads(env['wsgi.input'].read(size))
                    if (not isinstance(payload, dict) or set(payload) != {'service'}
                            or payload['service'] not in (*operator_health.SERVICES, 'all')):
                        return send(400)
                except (ValueError, TypeError, RecursionError):
                    return send(400)
                code, result = self.health.check(payload['service'])
                return send(code, result)
            if path == '/api/runtime/policy' and method == 'GET':
                settings = runtime.load_runtime_settings(self.directory.config.data, self.directory.config.groups)
                threshold = self.directory.config.threshold
                try:
                    threshold = float(settings.get('threshold', threshold))
                except (TypeError, ValueError):
                    threshold = self.directory.config.threshold
                try:
                    context_messages = max(0, int(settings.get('context', self.directory.config.context)))
                except (TypeError, ValueError):
                    context_messages = self.directory.config.context
                mode = operator_runtime_control.current_mode(self.directory.config, {'upstream': True, 'downstream': True})
                return send(200, {
                    'version': runtime.POLICY_VERSION,
                    'effective': {'upstream': bool(mode.get('upstream')), 'downstream': bool(mode.get('downstream'))},
                    'upstream': {
                        'threshold': threshold, 'contextMessages': 20,
                        'include': ['原文同时出现 CCmax/Claude/兼容 Claude API 产品信号', '同时出现中转、号池、供货、现签、转售或代理等服务信号', '明确供货关系或关系不清但证据足够'],
                        'exclude': ['仅 AWS/AWSB、AZ、GPT/Gemini、普通官 Key、成品账号或泛称 API', '缺少可核对原话证据', '疑似代发账号（管理员可核查恢复）'],
                        'rubric': runtime.jev_classify.SUPPLIER_RUBRIC,
                        'review': f'JEV upstream_intent_score > {threshold} 后由模型复核，明确供货须有候选原话佐证。'
                    },
                    'downstream': {
                        'threshold': threshold, 'contextMessages': min(20, context_messages),
                        'include': ['采购 CCmax/兼容 Claude API 的明确或隐含意向', '保留可核对原话和群上下文'],
                        'exclude': ['卖家广告、无关模型或明确不接受中转'],
                        'rubric': runtime.jev_classify.BUYER_RUBRIC,
                        'review': f'JEV purchase_intent_score > {threshold} 后由模型复核。'
                    },
                    'relay': '综合长文案、对接方、渠道和昵称变体；证据不足标为疑似代发并从正常上游名单隐藏',
                    'models': {'jev': model_label(settings.get('jev_model')),
                               'review': model_label(settings.get('model_review_model'))}
                })
            if path == '/api/status' and method == 'GET':
                # @ADR-0007 名单读写锁不阻塞独立心跳。保存的方向和机器人回报分别展示。
                result = operator_monitor.snapshot(self.directory.config)
                result['services'] = self.health.view(result)
                try:
                    desired = operator_runtime_control.current_mode(self.directory.config, {
                        key: result[key] if result[key] is not None else True for key in ('upstream', 'downstream')})
                    result.update(desired, analysis_pipelines=desired)
                except (OSError, sqlite3.Error):
                    pass
                return send(200, result)
            if path == '/api/runtime/start' and method == 'POST':
                if user['role'] != 'admin':
                    return send(403)
                try:
                    code, result = self.telegram.start(operator_runtime_control.start)
                except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
                    return send(503, {'error': clean(str(exc), 700) or '启动失败，请检查本机运行配置和日志。'})
                with closing(NotificationOutbox(self.directory.config.outbox)) as box:
                    operator_audit.record(box.db, user['username'], 'runtime.start',
                                          'login_required' if result.get('loginRequired') else 'started' if result.get('started') else 'already_running')
                return send(code, result)
            if path == '/api/runtime/control' and method == 'POST':
                if user['role'] != 'admin':
                    return send(403)
                try:
                    size = int(env.get('CONTENT_LENGTH') or 0)
                    if not 0 < size <= 1024:
                        return send(400)
                    payload = json.loads(env['wsgi.input'].read(size).decode('utf-8'))
                except (ValueError, TypeError, UnicodeDecodeError, RecursionError):
                    return send(400)
                if not isinstance(payload, dict) or set(payload) - {'action', 'mode'}:
                    return send(400)
                action, mode = payload.get('action'), payload.get('mode')
                if (action not in {'start', 'stop', 'mode'}
                        or (action in {'start', 'mode'} and mode is not None and mode not in {'upstream', 'downstream', 'both'})
                        or (action == 'mode' and mode is None)
                        or (action == 'stop' and mode is not None)):
                    return send(400)
                try:
                    if action == 'stop':
                        code, result = operator_runtime_control.stop(self.directory.config)
                    elif action == 'mode':
                        lanes = operator_runtime_control.set_mode(self.directory.config, mode)
                        code, result = 200, {'mode': mode, 'analysis_pipelines': lanes, 'message': '筛选方向已保存。'}
                    else:
                        code, result = self.telegram.start(operator_runtime_control.start, mode=mode or 'both')
                except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
                    return send(503, {'error': clean(str(exc), 700) or '无法更新机器人状态。'})
                with closing(NotificationOutbox(self.directory.config.outbox)) as box:
                    operator_audit.record(box.db, user['username'], 'runtime.' + action,
                                          'login_required' if result.get('loginRequired') else str(mode or result.get('stopping') or result.get('started') or 'updated'))
                return send(code, result)
            if path == '/api/session' and method == 'GET':
                return send(200, {'csrf': csrf, 'user': user})
            if path == '/api/people' and method == 'GET':
                role = user['role']
                if env.get('HTTP_X_ROSTER_SNAPSHOT') == '1':
                    listing = self.snapshots.get(('people', role), self.directory.change_token(),
                                                 lambda: self.directory.listing(role, wait_for_fresh=True))
                else:
                    listing = self.directory.listing(role)
                return send(200, dict(listing, csrf=csrf, user=user))
            context = re.fullmatch(r'/api/people/([1-9][0-9]{0,17})/context/([a-f0-9]{24})', path)
            if context and method == 'GET':
                data = self.directory.person(int(context[1]), None, context[2], user['role'])
                if data is not None:
                    with closing(NotificationOutbox(self.directory.config.outbox)) as box:
                        operator_audit.record(box.db, user['username'], 'lead.context.view', f"{context[1]}:{context[2]}")
                return send(404 if data is None else 200, data)
            match = re.fullmatch(r'/api/people/([1-9][0-9]{0,17})(?:/(contact|restore|preview))?', path)
            if match and (match[2] in ('contact', 'restore')) == (method == 'POST'):
                if match[2] and user['role'] != 'admin':
                    return send(403)
                data = self.directory.person(int(match[1]), match[2] if method == 'POST' else None, role=user['role'])
                if data is not None and method == 'POST':
                    self._invalidate_people_snapshots()
                if data is not None and method == 'GET':
                    with closing(NotificationOutbox(self.directory.config.outbox)) as box:
                        # 预取也留痕，不能把用户还没打开的下一位记为已查看。
                        action = 'lead.detail.preview' if match[2] == 'preview' else 'lead.detail.view'
                        operator_audit.record(box.db, user['username'], action, match[1])
                return send(404 if data is None else 200, data)
            return send(404)
        except (sqlite3.Error, OSError, ValueError):
            return send(503)


def main():
    from waitress import serve
    root = runtime.product_data_dir()
    parser = argparse.ArgumentParser()
    parser.add_argument('--data', type=Path, default=root / 'web-runtime')
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--cloudflare-host', type=str.lower)
    args = parser.parse_args()
    if args.cloudflare_host is not None and not re.fullmatch(r'[a-z0-9.-]+', args.cloudflare_host):
        parser.error('expected a Cloudflare hostname without scheme or port')
    groups = runtime.default_groups_file(args.data.parent)
    settings = runtime.load_runtime_settings(args.data, groups)
    config = runtime.Config(args.data, groups, threshold=settings.get('threshold', .50))
    directory = Directory(config)
    private = args.data.parent / 'web-panel'
    private.mkdir(mode=0o700, exist_ok=True)
    users_file = private / 'users.json'
    if not users_file.exists():
        raise RuntimeError(f'请先初始化面板账号: python operator_auth.py --init "{users_file}"')
    users = operator_auth.UserStore.load(users_file)
    serve(Panel(directory, users, args.cloudflare_host), host='127.0.0.1', port=args.port, max_request_body_size=128 * 1024,
          max_request_header_size=16384, expose_tracebacks=False, channel_timeout=30)


if __name__ == '__main__':
    main()
