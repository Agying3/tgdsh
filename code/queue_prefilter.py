"""Durable local screening for the two independently scheduled JEV queues."""
import json
import math

import jev_prefilter


# @ADR-0006 Record each lane separately: processing a group in one direction
# must never advance the other direction or erase the source used for review.
UNCHECKED, READY, SKIPPED, REUSED = range(4)


def install(db, table):
    assert table in ('messages', 'upstream_review_queue')
    def missing():
        return not any(r[1] == 'local_screen' for r in db.execute(f'PRAGMA table_info({table})'))
    if missing():
        with db:
            db.execute('BEGIN IMMEDIATE')
            if missing():
                db.execute(f'ALTER TABLE {table} ADD COLUMN local_screen INTEGER NOT NULL DEFAULT 0')
    if table == 'messages':
        db.execute("""CREATE TABLE IF NOT EXISTS prefilter_replay (
            group_peer TEXT, message_id TEXT, sender_peer TEXT, replayed INTEGER DEFAULT 0,
            PRIMARY KEY(group_peer,message_id,sender_peer))""")
        with db:
            if db.execute("INSERT OR IGNORE INTO store_migrations VALUES('jev_replay_snapshot_v1')").rowcount:
                db.execute("""INSERT INTO prefilter_replay(group_peer,message_id,sender_peer)
                    SELECT group_peer,message_id,sender_peer FROM messages WHERE processed=0
                    AND dead_letter=1 AND last_error='RuntimeError'""")
    condition = 'processed=0 AND dead_letter=0' if table == 'messages' else "status='pending' AND score IS NULL"
    db.execute(f'CREATE INDEX IF NOT EXISTS idx_{table}_unscreened ON {table}(local_screen) '
               f'WHERE local_screen=0 AND {condition}')


def downstream_scope(peers):
    if peers is None:
        return '', ()
    peers = tuple(str(p).lstrip('@').casefold() for p in peers if str(p))
    if not peers:
        return ' AND 0', ()
    return " AND lower(ltrim(group_peer,'@')) IN (" + ','.join('?' for _ in peers) + ')', peers


def sweep(db, *, upstream=False, scope='', params=()):
    # Bound this pass at entry. Read and classify outside the short write
    # transactions so live collection can continue while draining old records.
    if upstream:
        table = 'upstream_review_queue'
        source = table + ' q LEFT JOIN groups g USING(group_peer)'
        field, rid = 'q.payload_json', 'q.rowid'
        eligible = "status='pending' AND score IS NULL"
        finish = "status='screened',last_error='',updated_at=CURRENT_TIMESTAMP"
    else:
        table = source = 'messages'
        field, rid = 'text', 'rowid'
        eligible = 'processed=0 AND dead_letter=0'
        finish = "processed=1,last_error='',retry_count=0"
    top = db.execute(f'SELECT max(rowid) FROM {table}').fetchone()[0] or 0
    select = eligible.replace('status=', 'q.status=') if upstream else eligible
    cursor = skipped = 0
    while cursor < top:
        rows = db.execute(f'SELECT {rid},{field} FROM {source} WHERE local_screen=0 AND {select} '
                          f'AND {rid}>? AND {rid}<=? {scope} ORDER BY {rid} LIMIT 500',
                          (cursor, top, *params)).fetchall()
        if not rows:
            break
        keep, drop = [], []
        for rid_value, raw in rows:
            text = json.loads(raw)['text'] if upstream else raw
            (drop if jev_prefilter.noise(text) else keep).append(rid_value)
        with db:
            for ids, assignment in [(keep, f'local_screen={READY}'), (drop, f'local_screen={SKIPPED},{finish}')]:
                if ids:
                    marks = ','.join('?' for _ in ids)
                    changed = db.execute(f'UPDATE {table} SET {assignment} WHERE rowid IN ({marks}) '
                                         f'AND local_screen=0 AND {eligible}', ids).rowcount
                    if ids is drop:
                        skipped += changed
        cursor = rows[-1][0]
    return skipped


def recover_once(db):
    # Only the pre-upgrade RuntimeError cohort gets a fresh retry budget.
    # The marker and reset commit together, including when there are no rows.
    with db:
        if not db.execute("INSERT OR IGNORE INTO store_migrations VALUES('jev_runtime_error_replay_v1')").rowcount:
            return 0
        db.execute("""UPDATE prefilter_replay AS r SET replayed=1 WHERE EXISTS (
            SELECT 1 FROM messages m WHERE (m.group_peer,m.message_id,m.sender_peer)=
            (r.group_peer,r.message_id,r.sender_peer) AND processed=0 AND dead_letter=1
            AND last_error='RuntimeError') AND NOT EXISTS (SELECT 1 FROM jev_results j WHERE
            (j.group_peer,j.message_id,j.sender_peer)=(r.group_peer,r.message_id,r.sender_peer))""")
        return db.execute("""UPDATE messages SET dead_letter=0,retry_count=0,local_screen=0,
            next_attempt_at=CURRENT_TIMESTAMP,last_error='' WHERE (group_peer,message_id,sender_peer)
            IN (SELECT group_peer,message_id,sender_peer FROM prefilter_replay WHERE replayed=1)""").rowcount


class DrainEstimate:
    """Net change includes new arrivals. A flat or growing queue has no ETA."""
    def __init__(self):
        self.samples = []

    def update(self, now, depth, scope):
        if self.samples and (self.samples[-1][2] != scope or now - self.samples[-1][0] > 180 or now <= self.samples[-1][0]):
            self.samples.clear()
        self.samples.append((now, depth, scope))
        while len(self.samples) > 1 and self.samples[1][0] <= now - 600:
            self.samples.pop(0)
        start, initial, _ = self.samples[0]
        elapsed = now - start
        if not depth:
            self.samples.clear()
            return {'eta_minutes': 0}
        if elapsed < 120:
            return {}
        net = initial - depth
        return {'eta_minutes': math.ceil(depth * elapsed / (60 * net)) if net > 0 else None,
                'net': net, 'seconds': int(elapsed)}
