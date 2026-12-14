"""One inbox event per report. Only the bot can queue Telegram deliveries."""
import datetime as dt
import time
from contextlib import closing

from review_notify import NotificationOutbox

MODES = ('instant', 'priority', 'hourly', 'daily', 'web')
DIGEST = '__operator_digest__'


def prepare(db):
    db.execute('''CREATE TABLE IF NOT EXISTS panel_delivery (
        id INTEGER PRIMARY KEY CHECK(id=1), mode TEXT NOT NULL)''')
    db.execute('''CREATE TABLE IF NOT EXISTS panel_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT, report TEXT UNIQUE NOT NULL, peer TEXT NOT NULL,
        lane TEXT NOT NULL, important INTEGER NOT NULL, created INTEGER NOT NULL,
        due INTEGER, seen INTEGER NOT NULL DEFAULT 0)''')
    db.execute("CREATE UNIQUE INDEX IF NOT EXISTS panel_buyer ON panel_events(peer) WHERE lane='down' AND peer<>''")
    db.execute('CREATE INDEX IF NOT EXISTS panel_due ON panel_events(due) WHERE due IS NOT NULL')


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


def inbox(directory, action=''):
    with closing(NotificationOutbox(directory.config.outbox)) as box:
        db = box.db
        prepare(db)
        if action:
            with db:
                db.execute('BEGIN IMMEDIATE')
                if action in MODES:
                    if mode(db) != action:
                        db.execute('UPDATE panel_events SET due=NULL WHERE due IS NOT NULL')
                        db.execute('INSERT OR REPLACE INTO panel_delivery VALUES(1,?)', (action,))
                elif action.startswith('read:') and action[5:].isdecimal():
                    db.execute('UPDATE panel_events SET seen=1 WHERE id=?', (int(action[5:]),))
                elif action.startswith('through:') and action[8:].isdecimal():
                    db.execute('UPDATE panel_events SET seen=1 WHERE id<=?', (int(action[8:]),))
                else:
                    raise ValueError('invalid action')
        with directory.lock:
            numbers = {p['peer']: p['number'] for p in directory.load().values()}
        db.execute('BEGIN')
        rows = db.execute('SELECT * FROM panel_events ORDER BY id DESC LIMIT 100')
        events = [dict(id=r['id'], number=numbers.get(r['peer']), lane=r['lane'], time=r['created'],
                       important=bool(r['important']), seen=bool(r['seen'])) for r in rows]
        unread = db.execute('SELECT count(*) FROM panel_events WHERE seen=0').fetchone()[0]
        return dict(mode=mode(db), unread=unread, events=events)
