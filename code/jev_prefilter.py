"""Local rules before JEV. No network calls, no synthetic model scores."""
import hashlib
import json
import os
import re
import unicodedata

HIGH_WATER = 500
LOW_WATER = 200
WINDOW = 300
MIN_REPEAT_LENGTH = 30
PRIORITY_PERCENT = 70
SCHEMA = """CREATE TABLE IF NOT EXISTS prefilter_mode (
    lane TEXT PRIMARY KEY, priority INTEGER NOT NULL
);"""

_ACK = re.compile(r"(?:哈{2,}|呵{2,}|嘿{2,}|嘻{2,}|笑死(?:我了|了)?|晚安|早安|收到|谢谢(?:了)?|好的|好嘞|ok(?:ay)?|6{3,})[!。~.]*", re.I)
_SIGNAL = re.compile(
    r"cc|claude|max|api|中转|渠道|现签|签名|注入|号池|求购|采购|谁有|有没有|还有吗|有吗|有无|怎么卖|多少钱|怎么收|报价|价格|"
    r"供货|找个|收个|来个|收量|对接|上游|下游|稳定|并发|rpm|付费|计费|额度|试用|包月|倍率|成本|折扣|有货|有量|拿货|合作|"
    r"限流|不限|自营|直连|直供|转售|批发|(?:\d+\.)?\d+\s*(?:元|块|刀|/|折|u\b)|[$¥￥]", re.I)
_MASK = re.compile(r"\[(?:telegram-[\w-]+|email|phone|credential|redacted)\]", re.I)


def noise(text):
    value = unicodedata.normalize('NFKC', text or '').strip()
    if _ACK.fullmatch(value):
        return True
    # Keep questions, currency, numbers and symbols that might be order replies.
    return all(ch in ' !。.~、,，…\n\t\r\u200d\ufe0f' or 0x1F300 <= ord(ch) <= 0x1FAFF
               for ch in value)


def repeat_key(item, lane, model, day):
    """Only share a successful first pass. Every source retains its own review."""
    text = str(item.get('text') or '').strip()
    peer = str(item.get('sender_peer') or '')
    # Masked handles can turn two distinct offers into identical text.
    if (not day or not peer.isdecimal() or not item.get('group_peer') or len(text) < MIN_REPEAT_LENGTH
            or _MASK.search(text) or item.get('mentions')):
        return None
    payload = ['v1', lane, model, os.getenv('TYPESAFE_CACHE_EPOCH', '1'),
               item.get('target_profile') or os.getenv('JEV_TARGET_PROFILE', 'default'),
               day, item['group_peer'], peer, item.get('sender'), text,
               item.get('context'), item.get('context_before'), item.get('context_after')]
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def enabled(db, lane):
    row = db.execute('SELECT priority FROM prefilter_mode WHERE lane=?', (lane,)).fetchone()
    return bool(row and row[0])


def priority_mode(db, lane, depth):
    # @ADR-0006 Keep each lane's hysteresis across batches and restarts.
    before = enabled(db, lane)
    after = depth >= HIGH_WATER or (before and depth > LOW_WATER)
    if after != before:
        with db:
            db.execute('INSERT OR REPLACE INTO prefilter_mode VALUES(?,?)', (lane, int(after)))
    return after


def prioritize(oldest, recent, limit, text):
    """Give recent signals at most 70% of available slots. Always advance FIFO."""
    quota = limit * PRIORITY_PERCENT // 100
    if not quota:
        return oldest[:limit]
    fast = []
    for row in recent:
        if _SIGNAL.search(unicodedata.normalize('NFKC', text(row))):
            fast.append(row)
            if len(fast) == quota:
                break
    def key(row):
        return row['group_peer'], row['message_id'], row['sender_peer']
    picked = {key(row) for row in fast}
    return (fast + [row for row in oldest if key(row) not in picked])[:limit]
