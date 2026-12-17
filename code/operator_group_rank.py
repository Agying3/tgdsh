"""Compare retained group messages with the contacts those messages produced."""
import datetime as dt
import sqlite3
from collections import defaultdict
from contextlib import closing

import operator_audit
from upstream_pipeline import ccmax_related_text
from telegram_store import strip_credentials


def grade(messages, completed, targets):
    # @ADR-0007 A sparse or unfinished sample is not evidence of low yield.
    if messages < 200 or completed * 5 < messages * 4:
        return '观察'
    rate = targets * 1000 / messages
    return 'A' if rate >= 5 else 'B' if rate >= 1 else 'C'


def _exists(db, name):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone())


def save(directory, payload, username):
    if not isinstance(payload, dict) or set(payload) != {'group', 'grade'}:
        raise ValueError
    group, choice = payload['group'], payload['grade']
    if not isinstance(group, str) or not 1 <= len(group) <= 128 or choice not in ('A', 'B', 'C', 'auto'):
        raise ValueError
    with closing(sqlite3.connect(directory.config.database.resolve().as_uri() + '?mode=ro', uri=True)) as db:
        if group == '__operator__' or not db.execute('SELECT 1 FROM messages WHERE group_peer=? LIMIT 1', (group,)).fetchone():
            raise ValueError
    with closing(sqlite3.connect(directory.config.outbox)) as db, db:
        db.execute('CREATE TABLE IF NOT EXISTS group_grades (peer TEXT PRIMARY KEY, grade TEXT NOT NULL)')
        if choice == 'auto':
            db.execute('DELETE FROM group_grades WHERE peer=?', (group,))
        else:
            db.execute('INSERT OR REPLACE INTO group_grades VALUES(?,?)', (group, choice))
        operator_audit.record(db, username, 'group.grade', f'{group} / {choice}')
    return {'grade': choice}


def snapshot(directory, period, admin):
    today = dt.date.today()
    start = '0001-01-01' if period == 'all' else (today - dt.timedelta(days=int(period)-1)).isoformat()
    dates = (start, today.isoformat())
    with directory.lock:
        people = list(directory.load().values())
        suppliers = {p['peer'] for p in people if 'up' in p and not p.get('relay_hidden')}
        buyers = {(r['group_peer'], str(r['message_id']), p['peer']) for p in people for r in p.get('down', ())}
    overrides = {}
    if directory.config.outbox.is_file():
        with closing(sqlite3.connect(directory.config.outbox.resolve().as_uri() + '?mode=ro', uri=True)) as db:
            if _exists(db, 'group_grades'):
                overrides = dict(db.execute('SELECT peer,grade FROM group_grades'))
    hits = defaultdict(lambda: defaultdict(set))
    usage = {}
    with closing(sqlite3.connect(directory.config.database.resolve().as_uri() + '?mode=ro', uri=True)) as db:
        db.execute('BEGIN')
        # @ADR-0007 Historical switches are not recorded per message. Measure each lane
        # with activity in this group, including missing queue rows in its denominator.
        review_join, reviewed = '', '1'
        if _exists(db, 'review_queue'):
            review_join = 'LEFT JOIN review_queue r USING(group_peer,message_id,sender_peer)'
            reviewed = "(r.status IS NULL OR (r.status='completed' AND coalesce(r.last_error,'')<>'expired_7d'))"
        screen = 'm.local_screen' if any(col[1] == 'local_screen' for col in db.execute('PRAGMA table_info(messages)')) else '0'
        counts = db.execute(f"""SELECT m.group_peer, g.group_name, count(*),
            sum(m.processed=1 AND {screen}<>4 AND {reviewed}),
            sum(CASE WHEN q.status IN ('screened','reviewed') AND q.last_error<>'expired_7d' THEN 1 ELSE 0 END),
            max(m.processed=1 OR {screen}<>0 OR m.dead_letter=1), count(q.message_id),
            sum({screen}=2),sum(coalesce(q.local_screen,0)=2)
            FROM messages m LEFT JOIN groups g USING(group_peer)
            LEFT JOIN upstream_review_queue q USING(group_peer,message_id,sender_peer)
            {review_join}
            WHERE date(m.collected_at,'localtime') BETWEEN ? AND ? AND m.group_peer<>'__operator__'
            GROUP BY m.group_peer""", dates).fetchall()
        for table, lane in [('upstream_reviews','up'), ('llm_reviews','down')]:
            if not _exists(db, table):
                continue
            for group, mid, peer, decision, text, evidence in db.execute(f"""SELECT m.group_peer,m.message_id,
                m.sender_peer,r.decision,m.text,r.evidence FROM {table} r JOIN messages m USING(group_peer,message_id,sender_peer)
                WHERE r.decision IN ('supplier','pending','lead','uncertain')
                AND date(m.collected_at,'localtime') BETWEEN ? AND ?""", dates):
                if not peer or (lane == 'up' and (peer not in suppliers or not
                        (ccmax_related_text(text) or ccmax_related_text(evidence)))):
                    continue
                if decision in ('pending','uncertain'):
                    hits[group]['pending'].add(peer)
                elif (lane == 'up' and decision == 'supplier') or (lane == 'down' and (group, str(mid), peer) in buyers):
                    hits[group][lane].add(peer)
        if _exists(db, 'jev_usage_sources'):
            usage = dict(db.execute('''SELECT group_peer, sum(input_tokens) FROM jev_usage_sources
                JOIN jev_usage_requests USING(cache_key) WHERE date(recorded_at,'localtime') BETWEEN ? AND ?
                GROUP BY group_peer''', dates))
        total = db.execute("SELECT sum(input_tokens) FROM jev_usage_requests WHERE date(recorded_at,'localtime') BETWEEN ? AND ?", dates).fetchone()[0] or 0
    rows = []
    for group, name, count, down, up, down_seen, up_seen, down_skip, up_skip in counts:
        active = [n for n, seen in ((down, down_seen), (up, up_seen)) if seen]
        done = min(active, default=0)
        people = hits[group]
        confirmed = people['up'] | people['down']
        auto = grade(count, done, len(confirmed))
        result = dict(name=strip_credentials(name or group)[:100] if admin else '群名已隐藏',
                      messages=count, completed=done, doneUp=up if up_seen else None,
                      doneDown=down if down_seen else None, targets=len(confirmed), up=len(people['up']), down=len(people['down']),
                      pending=len(people['pending'] - confirmed), inputs=usage.get(group), skippedUp=up_skip,
                      skippedDown=down_skip, auto=auto, manual=overrides.get(group), grade=overrides.get(group, auto))
        if admin:
            result['group'] = group
        rows.append(result)
    rows.sort(key=lambda r: (('A','B','C','观察').index(r['grade']), -r['targets']/r['messages'], -r['messages']))
    return dict(groups=rows, unassigned=total-sum(usage.values()),
                outside=sum(usage.values()) - sum(row['inputs'] or 0 for row in rows), start=start, end=dates[1])
