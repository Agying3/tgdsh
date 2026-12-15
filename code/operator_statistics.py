"""Seven local calendar days of retained activity, using the same buyer gate as #list."""
import datetime as dt
import sqlite3
from collections import defaultdict
from contextlib import closing

from telegram_store import strip_credentials


def snapshot(directory):
    today = dt.date.today()
    days = {(today - dt.timedelta(days=i)).isoformat(): dict(messages=0, up=0, down=0) for i in range(6, -1, -1)}
    groups = defaultdict(set)
    names = {}
    discovered = {}

    def hit(lane, peer, group, name, when):
        try:
            date = dt.datetime.fromisoformat(when)
            if date.tzinfo is None:
                date = date.replace(tzinfo=dt.timezone.utc)
            day = date.astimezone().date().isoformat()
        except (ValueError, TypeError):
            return
        key = (lane, peer)
        discovered[key] = min(day, discovered.get(key, day))
        if day in days and group and group != '__operator__':
            groups[group].add(peer)
            if name:
                names[group] = strip_credentials(str(name))[:100]

    with directory.lock:
        all_people = list(directory.load().values())
        people = [directory.display_person(p) for p in all_people]
        people = [p for p in people if p is not None]
        hidden_upstream_peers = directory.hidden_upstream_peers
    for p in people:
        for row in p.get('down', []):
            hit('down', p['peer'], row['group_peer'], row.get('group_name'), row.get('reviewed_at'))
    with closing(sqlite3.connect(directory.config.database.resolve().as_uri() + '?mode=ro', uri=True)) as db:
        db.execute('BEGIN')
        for peer, group, name, when in db.execute('''SELECT r.sender_peer,r.group_peer,
                CASE WHEN json_valid(q.payload_json) THEN json_extract(q.payload_json,'$.group_name') END,r.reviewed_at
                FROM upstream_reviews r LEFT JOIN upstream_review_queue q USING(group_peer,message_id,sender_peer)
                WHERE r.decision IN ('supplier','pending')'''):
            if peer not in hidden_upstream_peers:
                hit('up', peer, group, name, when)
        start = next(iter(days))
        for day, count in db.execute("SELECT date(collected_at,'localtime'),count(*) FROM messages GROUP BY 1"):
            if day in days:
                days[day]['messages'] = count
        usage = db.execute('''SELECT count(*),sum(input_tokens),sum(output_tokens),sum(estimated_usd)
            FROM jev_usage_requests WHERE date(recorded_at,'localtime') BETWEEN ? AND ?''', (start, str(today))).fetchone()
        reviews = sum(db.execute(f"SELECT count(*) FROM {table} WHERE date(reviewed_at,'localtime') BETWEEN ? AND ?",
                                 (start, str(today))).fetchone()[0] for table in ('upstream_reviews','llm_reviews'))
    for (lane, _), day in discovered.items():
        if day in days:
            days[day][lane] += 1
    rank = sorted(groups, key=lambda g: (-len(groups[g]), names.get(g, '')))
    return dict(days=[dict(day=k, **v) for k, v in days.items()],
                groups=[dict(name=names.get(g,'未命名群'), count=len(groups[g])) for g in rank[:10]],
                total=len(people), contacted=sum(bool(p['contacted']) for p in people), reviews=reviews,
                jev=dict(requests=usage[0], inputs=usage[1], outputs=usage[2], usd=usage[3]) if usage[0] else None)
