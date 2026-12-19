"""One inbox event per report. Only the bot can queue Telegram deliveries."""
import datetime as dt
import re
import json
import time
from contextlib import closing

from review_notify import NotificationOutbox
import operator_audit

MODES = ('instant', 'priority', 'hourly', 'daily', 'web')
DIGEST = '__operator_digest__'
READ_MANY = re.compile(r'read:([1-9][0-9]{0,17}(?:,[1-9][0-9]{0,17}){1,99})\Z')
READ_ONE = re.compile(r'read:[1-9][0-9]{0,17}\Z')
THROUGH = re.compile(r'through:[1-9][0-9]{0,17}\Z')


def valid_action(action):
    if action in MODES or READ_ONE.fullmatch(action or '') or THROUGH.fullmatch(action or ''):
        return True
    match = READ_MANY.fullmatch(action or '')
    if not match:
        return False
    ids = match[1].split(',')
    return len(ids) == len(set(ids))


def prepare(db):
    db.execute('''CREATE TABLE IF NOT EXISTS panel_delivery (
        id INTEGER PRIMARY KEY CHECK(id=1), mode TEXT NOT NULL)''')
    db.execute('''CREATE TABLE IF NOT EXISTS panel_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT, report TEXT UNIQUE NOT NULL, peer TEXT NOT NULL,
        lane TEXT NOT NULL, important INTEGER NOT NULL, created INTEGER NOT NULL,
        due INTEGER, seen INTEGER NOT NULL DEFAULT 0)''')
    db.execute("CREATE UNIQUE INDEX IF NOT EXISTS panel_buyer ON panel_events(peer) WHERE lane='down' AND peer<>''")
    db.execute('CREATE INDEX IF NOT EXISTS panel_due ON panel_events(due) WHERE due IS NOT NULL')
    operator_audit.prepare(db)


def mode(db):
    row = db.execute('SELECT mode FROM panel_delivery WHERE id=1').fetchone()
    return row[0] if row else 'instant'


def deadline(policy, now):
    local = dt.datetime.fromtimestamp(now)
    if policy == 'hourly':
        return int((local.replace(minute=0, second=0, microsecond=0) + dt.timedelta(hours=1)).timestamp())
    if policy == 'daily':
        morning = local.replace(hour=9, minute=0, second=0, microsecond=0)
        return int((morning + dt.timedelta(days=int(morning <= local))).timestamp())
    return None


def record(box, destination, scope, key, peer, lane, important, parts):
    db = box.db
    prepare(db)
    with db:
        db.execute('BEGIN IMMEDIATE')
        policy, now = mode(db), int(time.time())
        saved = db.execute('''INSERT OR IGNORE INTO panel_events(report,peer,lane,important,created,due)
            VALUES(?,?,?,?,?,?)''', (key, str(peer), lane, int(important), now, deadline(policy, now)))
        if not saved.rowcount or not (policy == 'instant' or policy == 'priority' and important):
            return 0
        return sum(int(box.enqueue(destination, scope, mid, text)) for mid, text in parts)


def schedule(box, destination):
    db = box.db
    prepare(db)
    now = int(time.time())
    if not db.execute('SELECT 1 FROM panel_events WHERE due<=? LIMIT 1', (now,)).fetchone():
        return
    with db:
        db.execute('BEGIN IMMEDIATE')
        rows = db.execute('''SELECT lane,count(DISTINCT peer),max(id) FROM panel_events
                             WHERE due<=? GROUP BY lane''', (now,)).fetchall()
        if not rows:
            return
        counts = {lane: n for lane, n, _ in rows}
        text = (f"线索汇总 · 上游 {counts.get('up', 0)} 人， 下游 {counts.get('down', 0)} 人。"
                "\n打开网页通知中心查看，或发 #list 查看未联系名单。")
        box.enqueue(destination, DIGEST, 'digest:' + str(max(r[2] for r in rows)), text)
        db.execute('UPDATE panel_events SET due=NULL WHERE due<=?', (now,))


def inbox(directory, action='', username='operator', role='admin', admin_users=()):
    if action and not valid_action(action):
        raise ValueError('invalid action')
    with closing(NotificationOutbox(directory.config.outbox)) as box:
        db = box.db
        prepare(db)
        people = directory.load().values()
        numbers = {p['peer']: p['number'] for p in people}
        hidden = json.dumps([p['peer'] for p in people if p.get('relay_hidden') and 'up' in p])
        # Filter upstream relay events before LIMIT and unread counts. Downstream events for the same account stay visible.
        visible = "(lane<>'up' OR peer NOT IN (SELECT value FROM json_each(?)))"
        if action:
            with db:
                db.execute('BEGIN IMMEDIATE')
                if action in MODES:
                    if role != 'admin':
                        raise PermissionError('admin role required')
                    if mode(db) != action:
                        db.execute('UPDATE panel_events SET due=NULL WHERE due IS NOT NULL')
                        db.execute('INSERT OR REPLACE INTO panel_delivery VALUES(1,?)', (action,))
                    operator_audit.record(db, username, 'notification.mode', action)
                elif action.startswith('read:'):
                    event_ids = [int(part) for part in action[5:].split(',')]
                    marks = ','.join('?' for _ in event_ids)
                    db.execute('INSERT OR IGNORE INTO panel_user_receipts(event_id,username,seen_at) '
                               f'SELECT id,?,? FROM panel_events WHERE id IN ({marks}) AND {visible}',
                               (username, int(time.time()), *event_ids, hidden))
                    for event_id in event_ids:
                        operator_audit.record(db, username, 'notification.read', str(event_id))
                elif action.startswith('through:') and action[8:].isdecimal():
                    event_id = int(action[8:])
                    db.execute('INSERT OR IGNORE INTO panel_user_receipts(event_id,username,seen_at) '
                               f'SELECT id,?,? FROM panel_events WHERE id<=? AND {visible}',
                               (username, int(time.time()), event_id, hidden))
                    operator_audit.record(db, username, 'notification.read_through', str(event_id))
                else:
                    raise ValueError('invalid action')
        db.execute('BEGIN')
        rows = db.execute(f'SELECT * FROM panel_events WHERE {visible} ORDER BY id DESC LIMIT 100', (hidden,)).fetchall()
        events = [dict(id=r['id'], number=numbers.get(r['peer']), lane=r['lane'], time=r['created'],
                       important=bool(r['important']),
                       seen=bool(r['seen']) or db.execute(
                           'SELECT 1 FROM panel_user_receipts WHERE event_id=? AND username=?',
                           (r['id'], username)).fetchone() is not None) for r in rows]
        if role == 'admin' and admin_users:
            ids = [event['id'] for event in events]
            marks = ','.join('?' for _ in ids) or 'NULL'
            read_by = {}
            for event_id, reader in db.execute(
                    f'SELECT event_id,username FROM panel_user_receipts WHERE event_id IN ({marks})', ids):
                if reader in admin_users:
                    read_by.setdefault(event_id, []).append(reader)
            for event in events:
                event['readBy'] = sorted(read_by.get(event['id'], []))
        unread = db.execute(f"SELECT count(*) FROM panel_events p WHERE {visible} AND p.seen=0 AND NOT EXISTS "
                            "(SELECT 1 FROM panel_user_receipts r WHERE r.event_id=p.id AND r.username=?)",
                            (hidden, username)).fetchone()[0]
        return dict(mode=mode(db), unread=unread, events=events)
