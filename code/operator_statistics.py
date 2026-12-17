"""Local calendar periods of retained activity, using the same buyer gate as #list."""
import datetime as dt
import sqlite3
from collections import defaultdict
from contextlib import closing

from telegram_store import strip_credentials


def snapshot(directory, period="7"):
    today = dt.date.today()
    end = today.isoformat()
    start = '0001-01-01' if period == 'all' else (today - dt.timedelta(days=int(period)-1)).isoformat()
    days = defaultdict(lambda: dict(messages=0, up=0, down=0))
    earliest = end
    lanes = defaultdict(lambda: defaultdict(set))
    groups = defaultdict(set)
    names = {}
    discovered = {}

    def hit(lane, peer, group, name, when):
        try:
            date = dt.datetime.fromisoformat(when)
            if date.tzinfo is None:
                date = date.replace(tzinfo=dt.timezone.utc)
            day = date.astimezone().date().isoformat()
        except (ValueError, TypeError, OverflowError, OSError):
            return
        key = (lane, peer)
        discovered[key] = min(day, discovered.get(key, day))
        if start <= day <= end and group and group != '__operator__':
            groups[group].add(peer)
            lanes[group][lane].add(peer)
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
        for day, count in db.execute("SELECT date(collected_at,'localtime'),count(*) FROM messages GROUP BY 1"):
            if day and start <= day <= end:
                days[day]['messages'] = count
        usage = db.execute('''SELECT count(*),sum(input_tokens),sum(output_tokens),sum(estimated_usd),min(date(recorded_at,'localtime')),
            count(*) FILTER(WHERE input_tokens>0 AND estimated_usd=0)
            FROM jev_usage_requests WHERE date(recorded_at,'localtime') BETWEEN ? AND ?''', (start, end)).fetchone()
        earliest = min(earliest, usage[4] or end)
        review_counts = {}
        for lane, table in [('up', 'upstream_reviews'), ('down', 'llm_reviews')]:
            count, first = db.execute(f"SELECT count(*),min(date(reviewed_at,'localtime')) FROM {table} "
                                      "WHERE date(reviewed_at,'localtime') BETWEEN ? AND ?", (start, end)).fetchone()
            review_counts[lane] = count
            earliest = min(earliest, first or end)
    first_hit = {}
    for (lane, peer), day in discovered.items():
        first_hit[peer] = min(day, first_hit.get(peer, day))
        if start <= day <= end:
            days[day][lane] += 1
    if period == 'all':
        start = min(earliest, min(days, default=end))
    first_day = dt.date.fromisoformat(start)
    monthly = (today - first_day).days >= 60
    if monthly:
        months = defaultdict(lambda: dict(messages=0, up=0, down=0))
        for day, figures in days.items():
            for key, value in figures.items():
                months[day[:7]][key] += value
        days = months
        for i in range(first_day.year * 12 + first_day.month - 1, today.year * 12 + today.month):
            days.setdefault(f'{i//12:04d}-{i%12+1:02d}', dict(messages=0, up=0, down=0))
    else:
        for i in range((today - first_day).days + 1):
            days.setdefault((first_day + dt.timedelta(days=i)).isoformat(), dict(messages=0, up=0, down=0))
    rank = sorted(groups, key=lambda g: (-len(groups[g]), names.get(g, '')))
    new_people = [p for p in people if start <= first_hit.get(p['peer'], '') <= end]
    return dict(days=[dict(day=k, **days[k]) for k in sorted(days)], start=start, end=end, monthly=monthly,
                groups=[dict(name=names.get(g,'未命名群'), count=len(groups[g]), up=len(lanes[g]['up']),
                             down=len(lanes[g]['down'])) for g in rank[:10]], groupCount=len(rank),
                newPeople=len(new_people), newContacted=sum(bool(p['contacted']) for p in new_people),
                newWithUsername=sum(bool(p.get('username')) for p in new_people),
                total=len(people), contacted=sum(bool(p['contacted']) for p in people),
                reviews=sum(review_counts.values()), reviewCounts=review_counts,
                jev=dict(requests=usage[0], inputs=usage[1] or 0, outputs=usage[2] or 0, usd=usage[3] or 0, missingCost=usage[5]) if usage[0] else None)
