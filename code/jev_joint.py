"""Share one JEV response across the independently scheduled Telegram lanes."""
import hashlib
import json
import os
import sqlite3
import threading
from contextlib import closing

import jev_classify
import observer
from telegram_store import sanitize_record


def joint_key(item, model, profile):
    # Both workers use the same UTC message day, including history imports.
    source = observer.cache_key(dict(item, target_profile=profile), model)
    key = json.dumps([jev_classify.URL, model, profile, source], ensure_ascii=False)
    return 'dual-v1:' + hashlib.sha256(key.encode()).hexdigest()


def _score(answers, name):
    value = answers.get(name)
    if isinstance(value, dict):
        value = value.get('noul')
    return value if type(value) in (float, int) and 0 <= value <= 1 else None


def _split(answers):
    buyer = {k: v for k, v in answers.items() if k not in ('upstream_intent_score', 'supplier_signal')}
    try:
        observer.validate_jev_answers(buyer)
    except (ValueError, TypeError, AttributeError):
        buyer = None
    if _score(answers, 'purchase_intent_score') is None:
        buyer = None
    return buyer, _score(answers, 'upstream_intent_score')


class JointScreen:
    def __init__(self, database, profile):
        self.database = database
        self.profile = profile
        self.locks = [threading.Lock() for _ in range(1024)]

    def classify(self, item, lane, other_groups):
        """Return None when the caller should use its usual single-lane request."""
        peer = str(item['group_peer'])
        sender = str(item.get('sender_peer') or '')
        if (not sender.isdecimal() or item.get('context') or item.get('context_before')
                or item.get('context_after') or observer.contains_credential(item['text'])
                or observer.contains_credential(item.get('sender'))):
            return None
        with closing(sqlite3.connect(self.database, timeout=10)) as db:
            db.row_factory = sqlite3.Row
            row = db.execute("""SELECT m.sender,m.text,m.mentions_json,m.context_json,m.processed,m.dead_letter,g.handle,
                COALESCE(date(m.message_time,'unixepoch'),date(m.message_time),date(m.collected_at)) AS screen_day,
                COALESCE(datetime(m.message_time,'unixepoch'),datetime(m.message_time),datetime(m.collected_at))
                    >=datetime('now','-7 days') AS recent
                FROM messages m LEFT JOIN groups g USING(group_peer)
                WHERE m.group_peer=? AND m.message_id=? AND m.sender_peer=?""",
                (peer, str(item['message_id']), sender)).fetchone()
            if not row or row['text'] != item['text'] or json.loads(row['context_json']):
                return None
            if other_groups is not None:
                names = {peer.lstrip('@').casefold()}
                if lane == 'downstream':
                    names.add(str(row['handle'] or '').lstrip('@').casefold())
                if not names.intersection(other_groups):
                    return None
            source = dict(item, sender=row['sender'], screen_day=row['screen_day'],
                          mentions=json.loads(row['mentions_json']), context=[])
            model = os.getenv('TYPESAFE_MODEL', 'jev-latest')
            key = joint_key(source, model, self.profile)
            # @ADR-0006 两个线程可能同时取到同一条消息。按键串行查缓存和请求，联网期间不持有数据库写锁。
            with self.locks[hash(key) % len(self.locks)]:
                cached = db.execute('SELECT * FROM jev_cache WHERE cache_key=?', (key,)).fetchone()
                if cached:
                    answers = json.loads(cached['answers_json'])
                    model = cached['model']
                    usage = json.loads(cached['usage_json'])
                else:
                    if lane == 'upstream':
                        if row['processed'] or row['dead_letter']:
                            return None
                    else:
                        q = None
                        if db.execute("SELECT 1 FROM sqlite_master WHERE name='upstream_review_queue'").fetchone():
                            q = db.execute('''SELECT status,score,payload_json FROM upstream_review_queue
                                WHERE group_peer=? AND message_id=? AND sender_peer=?''',
                                (peer, str(item['message_id']), sender)).fetchone()
                        if q is None and not row['recent']:
                            return None
                        if q is not None:
                            payload = json.loads(q['payload_json'])
                            if (q['status'] != 'pending' or q['score'] is not None or payload['text'] != item['text']
                                    or any(payload.get(k) for k in ('context','context_before','context_after'))):
                                return None
                    raw = jev_classify.classify_both(observer.redact_public_text(row['text']), self.profile)
                    if not isinstance(raw, dict):
                        return None
                    answers = sanitize_record(raw.get('answers') or {})
                    if not isinstance(answers, dict) or _split(answers) == (None, None):
                        return None
                    model = raw.get('model') or model
                    usage = raw.get('usage') or {}
                    with db:
                        db.execute('INSERT OR REPLACE INTO jev_cache(cache_key,model,answers_json,usage_json) VALUES(?,?,?,?)',
                                   (key, model, json.dumps(answers), json.dumps(usage)))
                        db.execute('''INSERT OR IGNORE INTO jev_usage_requests
                            (cache_key,model,input_tokens,output_tokens,estimated_usd) VALUES(?,?,?,?,0)''',
                            (key, model, int(usage.get('input_tokens') or 0), int(usage.get('output_tokens') or 0)))
                buyer, supplier = _split(answers)
                if lane == 'upstream':
                    if supplier is None:
                        return None
                    return {'answers': {'upstream_intent_score': supplier}, 'joint_cached': bool(cached)}
                if buyer is not None:
                    return {'answers': buyer, 'usage': usage, 'model': model,
                            'joint_cached': bool(cached), 'joint_key': key}
                return None
