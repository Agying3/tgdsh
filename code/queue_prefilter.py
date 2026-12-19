"""Durable local screening for the two independently scheduled JEV queues."""
import json
import math

import jev_prefilter


# @ADR-0006 Record each lane separately: processing a group in one direction
# must never advance the other direction or erase the source used for review.
UNCHECKED, READY, SKIPPED, REUSED, EXPIRED = range(5)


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


def sweep(db, *, upstream=False, scope='', params=(), recheck_ready=False, include_dead_letter=False, strict_peers=()):
    """Screen eligible backlog locally. Opt-in replay can reevaluate READY rows.

    Completed rows are never revisited. Dead-letter rows are included only for an
    explicit replay; their error/retry state remains intact even when locally skipped.
    """
    if include_dead_letter and (upstream or not recheck_ready):
        raise ValueError('dead-letter replay requires downstream recheck_ready')
    strict_peers = {str(peer).lstrip('@').casefold() for peer in strict_peers if str(peer)}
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
        eligible = ('processed=0' if include_dead_letter else 'processed=0 AND dead_letter=0')
        finish = "processed=1,last_error='',retry_count=0"
    depth_sql = ("SELECT count(*) FROM upstream_review_queue q LEFT JOIN groups g USING(group_peer) "
                 "WHERE q.status='pending' AND q.score IS NULL AND q.local_screen IN (0,1)" + scope
                 if upstream else "SELECT count(*) FROM messages WHERE processed=0 AND dead_letter=0 "
                 "AND next_attempt_at<=CURRENT_TIMESTAMP AND local_screen IN (0,1)" + scope)
    pressure = db.execute(depth_sql, params).fetchone()[0] >= jev_prefilter.PRESSURE_HIGH_WATER
    top = db.execute(f'SELECT max(rowid) FROM {table}').fetchone()[0] or 0
    select = eligible.replace('status=', 'q.status=') if upstream else eligible
    screen_filter = 'local_screen IN (0,1)' if recheck_ready else 'local_screen=0'
    cursor = skipped = 0
    while cursor < top:
        if upstream:
            rows = db.execute(f'SELECT {rid},{field},q.group_peer FROM {source} WHERE {screen_filter} AND {select} '
                              f'AND {rid}>? AND {rid}<=? {scope} ORDER BY {rid} LIMIT 500',
                              (cursor, top, *params)).fetchall()
        else:
            rows = db.execute(f'SELECT {rid},{field},context_json,dead_letter,group_peer FROM {source} WHERE {screen_filter} AND {select} '
                              f'AND {rid}>? AND {rid}<=? {scope} ORDER BY {rid} LIMIT 500',
                              (cursor, top, *params)).fetchall()
        if not rows:
            break
        keep, drop = [], []
        dead_letter_drop = []
        for row in rows:
            rid_value, raw = row[0], row[1]
            if upstream:
                try:
                    item = json.loads(raw)
                except (TypeError, ValueError):
                    item = {}
                text = item.get('text', '') if isinstance(item, dict) else ''
                context = [] if not isinstance(item, dict) else sum(
                    [v if isinstance(v, list) else [v] for k in ('context', 'context_before', 'context_after')
                     if (v := item.get(k))], [])
            else:
                text = raw
                try:
                    context = json.loads(row[2] or '[]')
                except (TypeError, ValueError):
                    context = []
            group_peer = row[2] if upstream else row[4]
            strict = str(group_peer or '').lstrip('@').casefold() in strict_peers
            drop_row = jev_prefilter.skip_reason(text, context, pressure=(pressure or strict)) is not None
            if drop_row and not upstream and include_dead_letter and row[3]:
                dead_letter_drop.append(rid_value)
            else:
                (drop if drop_row else keep).append(rid_value)
        with db:
            for ids, assignment in [(keep, f'local_screen={READY}'), (drop, f'local_screen={SKIPPED},{finish}')]:
                if ids:
                    marks = ','.join('?' for _ in ids)
                    changed = db.execute(f'UPDATE {table} SET {assignment} WHERE rowid IN ({marks}) '
                                         f'AND {screen_filter} AND {eligible}', ids).rowcount
                    if ids is drop:
                        skipped += changed
            if dead_letter_drop:
                marks = ','.join('?' for _ in dead_letter_drop)
                skipped += db.execute(f'UPDATE messages SET local_screen={SKIPPED} WHERE rowid IN ({marks}) '
                                      f'AND {screen_filter} AND processed=0 AND dead_letter=1',
                                      dead_letter_drop).rowcount
        cursor = rows[-1][0]
    return skipped


def expire_backlog(db, *, upstream=False, scope='', params=(), reviews_only=False, now='now'):
    # @ADR-0006 用原始发送时间，补读和重试不能给旧消息续期。各方向只清理自己的待办，
    # 保留消息、已有分数和队列唯一键，避免补读或再次导出候选时重新入队。
    cutoff = db.execute("SELECT datetime(?, '-7 days')", (now,)).fetchone()[0]
    sent = "CASE WHEN json_valid(q.payload_json) THEN json_extract(q.payload_json,'$.time') END"
    queued_time = f"COALESCE(datetime({sent},'unixepoch'),datetime({sent}),datetime(q.created_at))"
    if upstream:
        queues = [('upstream_review_queue', ' LEFT JOIN groups g USING(group_peer)',
                   "q.status='pending' AND q.last_error NOT LIKE 'report enqueue:%'", queued_time,
                   "status='screened',updated_at=CURRENT_TIMESTAMP")]
    else:
        queues = [('messages', '', 'q.processed=0 AND q.dead_letter=0 AND q.local_screen=1',
                   "COALESCE(datetime(q.message_time,'unixepoch'),datetime(q.message_time),datetime(q.collected_at))",
                   f'processed=1,local_screen={EXPIRED}')]
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='review_queue'").fetchone():
            queues.append(('review_queue', '', "q.status='pending'", queued_time,
                           "status='completed',updated_at=CURRENT_TIMESTAMP"))
    remaining = jev_prefilter.HIGH_WATER
    for table, join, where, _, _ in queues:
        remaining -= db.execute(f'SELECT count(*) FROM (SELECT 1 FROM {table} q{join} '
                                f'WHERE {where}{scope} LIMIT ?)', (*params, remaining)).fetchone()[0]
        if not remaining:
            break
    if remaining:
        return 0
    expired = 0
    for table, join, where, stamp, finish in queues:
        if reviews_only and table == 'messages':
            continue
        cursor = 0
        while True:
            ids = [row[0] for row in db.execute(
                f'SELECT q.rowid FROM {table} q{join} WHERE {where}{scope} AND q.rowid>? '
                f'AND {stamp}<? ORDER BY q.rowid LIMIT 500', (*params, cursor, cutoff))]
            if not ids:
                break
            # Avoid holding a writer lock while looking for old records. Recheck state on update.
            marks = ','.join('?' for _ in ids)
            with db:
                expired += db.execute(f"UPDATE {table} AS q SET {finish},last_error='expired_7d' "
                                      f"WHERE {where} AND q.rowid IN ({marks})", ids).rowcount
            cursor = ids[-1]
    return expired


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
