"""Standalone operator address book. No collectors, inference or message dispatch."""
import argparse
import hashlib
import hmac
import json
import re
import secrets
import sqlite3
import threading
import time
from collections import deque
from contextlib import closing
from http.cookies import SimpleCookie, CookieError
from http import HTTPStatus
from pathlib import Path

import operator_list as roster
import operator_monitor
import upstream_pipeline as upstream
import web_runtime as runtime
from telegram_store import strip_credentials

STATIC = Path(__file__).with_name('operator_web_static')
ASSETS = {'/': 'index.html', '/app.js': 'app.js', '/style.css': 'style.css', '/sky.svg': 'sky.svg'}
TYPES = {'.html': 'text/html', '.css': 'text/css', '.js': 'text/javascript', '.svg': 'image/svg+xml'}


def clean(value, limit=500):
    text = re.sub(r'(?i)(?:sk-|apikey_|api_key_)[a-z0-9_-]{8,}', '[已隐藏]', str(value or ''))
    return ' '.join(strip_credentials(text).split())[:limit]


def attribution(kind):
    return {'user_verified': '用户已验证', 'operator_provided_unverified': '用户提供 · 未核实'}.get(kind, '群内自述')


def source(row, lane):
    return dict(lane=lane, group=clean(row.get('group_name'), 100),
                time=clean(row.get('message_time') or row.get('time'), 45),
                quote=clean(row.get('evidence')), kind=attribution(row.get('source_kind')),
                link=upstream._source_link(dict(row, group_handle=row.get('group_handle') or row.get('handle'))))


def detail(db, person):
    fields, notes, sources = [], [], []
    if 'up' in person:
        up = person['up']
        notes.append(['明确供货' if up['decision'] == 'supplier' else '潜在上游', clean(up['summary']) or '供货关系待核实'])
        for key, label in upstream.FIELD_LABELS.items():
            entry = up['details'].get(key)
            if isinstance(entry, dict) and entry.get('value'):
                fields.append([label, clean(entry['value']), attribution(entry.get('source_kind')), clean(entry.get('time'), 45)])
        rows = db.execute('''SELECT r.evidence,q.payload_json FROM upstream_reviews r
            JOIN upstream_review_queue q USING(group_peer,message_id,sender_peer)
            WHERE r.sender_peer=? AND r.decision!='not_supplier' ORDER BY r.reviewed_at DESC, r.rowid DESC LIMIT 30''', (person['peer'],))
        for row in rows:
            sources.append(source(dict(roster.parse_object(row['payload_json']), evidence=row['evidence'], source_kind='group'), '上游'))
        for row in db.execute('''SELECT r.evidence,n.source_kind,n.created_at AS time FROM upstream_reviews r
            JOIN upstream_operator_note_queue n ON n.incoming_message_id=r.message_id AND n.sender_peer=r.sender_peer
            WHERE r.group_peer='__operator__' AND r.sender_peer=? AND r.decision!='not_supplier'
            ORDER BY r.reviewed_at DESC LIMIT 30''', (person['peer'],)):
            sources.append(source(dict(row), '上游'))
    if 'down' in person:
        down = person['down']
        notes.append(['下游客户', clean(down[0]['reason'] or down[0]['evidence'])])
        sources.extend(source(row, '下游') for row in down[:30])
    return dict(username=person['username'], notes=notes, fields=fields, sources=sources)


class Directory:
    def __init__(self, config):
        self.config = config
        self.state_path = config.data / 'lead-states.sqlite3'
        if not config.database.is_file():
            raise FileNotFoundError('未找到已有机器人名单库，请核对 --data')
        self.lock = threading.Lock()
        self.version = None

    def stamp(self):
        def modified(path):
            try:
                return path.stat().st_mtime_ns
            except FileNotFoundError:
                return None
        return tuple(modified(p) for db in (self.config.database, self.state_path)
                     for p in (db, Path(str(db) + '-wal')))

    def load(self):
        # @ADR-0007：只复用 #list 的身份与历史联系规则，网页不创建 WebRuntime 或投递通知。
        stamp = self.stamp()
        if self.version != stamp:
            with closing(upstream.UpstreamPipeline(self.config.database, self.config.outbox, threshold=self.config.threshold)) as pipeline, \
                    closing(roster.commands.LeadStates(str(self.state_path))) as states:
                self.people = roster._load(pipeline, states)
            self.version = stamp
        return self.people

    def listing(self):
        with self.lock:
            people = sorted(self.load().values(), key=roster._rank, reverse=True)
            lock = runtime.InstanceLock(self.config.lock)
            running = not lock.acquire()
            lock.release()
            return dict(running=running, people=[dict(number=p['number'], name=clean(p['name'], 96) or '未命名联系人',
                        username=p['username'], up='up' in p, down='down' in p, contacted=p['contacted']) for p in people])

    def person(self, number, action):
        with self.lock, closing(sqlite3.connect(self.config.database, timeout=5)) as db:
            db.row_factory = sqlite3.Row
            p = self.load().get(number)
            if not p:
                return None
            if not action:
                return detail(db, p)
            contacted = action == 'contact'
            with db:
                roster.set_contacts(db, {p['peer']: p['name']}, 'contacted' if contacted else 'restored')
            self.version = None
            return {'contacted': contacted}


class Panel:
    def __init__(self, directory, password):
        self.directory = directory
        self.digest = hashlib.sha256(password.encode()).digest()
        self.sessions = {}
        self.attempts = deque()
        self.lock = threading.Lock()

    def __call__(self, env, start):
        def send(status, data=None, mime='application/json', cookie=None):
            body = data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=False).encode()
            headers = [('Content-Type', mime + '; charset=utf-8'), ('Cache-Control', 'no-store'),
                       ('Referrer-Policy', 'no-referrer'), ('X-Content-Type-Options', 'nosniff'),
                       ('Content-Security-Policy', "default-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")]
            if cookie is not None:
                local = env.get('HTTP_HOST', '').split(':')[0] in ('localhost', '127.0.0.1')
                flags = '; Path=/; HttpOnly; SameSite=Strict' + ('' if local else '; Secure')
                headers.append(('Set-Cookie', 'panel=' + cookie + flags + ('; Max-Age=43200' if cookie else '; Max-Age=0')))
            start(f'{status} {HTTPStatus(status).phrase}', headers)
            return [body]

        path, method = env['PATH_INFO'], env['REQUEST_METHOD']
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
                if not 0 < size <= 256:
                    return send(400)
                if not hmac.compare_digest(hashlib.sha256(env['wsgi.input'].read(size)).digest(), self.digest):
                    self.attempts.append(now)
                    return send(401)
                token = secrets.token_urlsafe(32)
                if len(self.sessions) >= 32:
                    self.sessions.pop(next(iter(self.sessions)))
                self.sessions[token] = (now + 43200, secrets.token_urlsafe(32))
                return send(200, {}, cookie=token)
            if token not in self.sessions:
                return send(401)
            csrf = self.sessions[token][1]
            if method == 'POST' and env.get('HTTP_X_CSRF') != csrf:
                return send(403)
            if path == '/api/logout' and method == 'POST':
                del self.sessions[token]
                return send(200, {}, cookie='')
        try:
            if path == '/api/status' and method == 'GET':
                with self.directory.lock:
                    return send(200, operator_monitor.snapshot(self.directory.config))
            if path == '/api/people' and method == 'GET':
                return send(200, dict(self.directory.listing(), csrf=csrf))
            match = re.fullmatch(r'/api/people/([1-9][0-9]{0,17})(?:/(contact|restore))?', path)
            if match and bool(match[2]) == (method == 'POST'):
                data = self.directory.person(int(match[1]), match[2])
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
    args = parser.parse_args()
    groups = runtime.default_groups_file(args.data.parent)
    settings = runtime.load_runtime_settings(args.data, groups)
    config = runtime.Config(args.data, groups, threshold=settings.get('threshold', .50))
    directory = Directory(config)
    directory.listing()
    private = args.data.parent / 'web-panel'
    private.mkdir(mode=0o700, exist_ok=True)
    secret = private / 'access.txt'
    if not secret.exists():
        with secret.open('x', encoding='ascii') as file:
            secret.chmod(0o600)
            file.write(secrets.token_urlsafe(24))
    password = secret.read_text(encoding='ascii').strip()
    if len(password) < 12:
        raise ValueError('面板访问码太短')
    serve(Panel(directory, password), host='127.0.0.1', port=args.port, max_request_body_size=1024,
          max_request_header_size=16384, expose_tracebacks=False, channel_timeout=30)


if __name__ == '__main__':
    main()
