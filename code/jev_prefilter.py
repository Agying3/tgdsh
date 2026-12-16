"""Local rules before JEV. No network calls, no synthetic model scores."""
import hashlib
import json
import os
import re
import unicodedata

HIGH_WATER = 500
LOW_WATER = 200
WINDOW = 300
# Only apply the conservative long-message rule once a lane reaches this backlog.
PRESSURE_HIGH_WATER = 5000
PRESSURE_MAX_LENGTH = 50
MIN_REPEAT_LENGTH = 30
MIN_OFFER_LENGTH = 12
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


_CHAT = re.compile(
    r'(?:[哈嘿嘻呵]{2,}|[嗯哦噢啊额唉哎]{1,6}|[好行对]的呀|早上好|晚上好|大家好|晚安啦|'
    r'好耶|确实|原来如此|知道了|明白了|了解了|不客气|谢谢(?:大佬|老板|分享)|感谢(?:分享|大佬|老板)?|'
    r'牛[啊逼批]|厉害了?|笑死我了|绷不住了?|路过|打卡|签到(?:成功)?|冒泡|吃瓜|围观|'
    r'good night|thanks?|thx|lol+|lmao|/start|/help|/签到)(?:[!。~. ]|[\U0001F300-\U0001FAFF])*', re.I)
_UNRELATED = re.compile(r'赌场|博彩|百家乐|真人棋牌|体育下注|色情直播|成人福利视频|同城约炮|免费看片|六合彩|棋牌娱乐|老虎机|真人视讯')
_PROMO = re.compile(r'注册送|首充|送彩金|充值返|返水|下注|开户|进群|加群|点击进入|免费领取|https?://|t\.me/', re.I)
_PROTECT = re.compile(r'cc|claude|max|api|中转|模型|号池|现签|签名|注入|渠道|供货|求购|采购|收量|询价|转售|上游|下游|并发|rpm|[?？]', re.I)
_PRODUCT = re.compile(r'cc\s*max|claude|中转|号池|现签|api\b|kiro|gemini|gpt|awsb?|tokens?\b|credits?\b|quota\b|词元|deepseek|kimi|qwen|doubao|moonshot|minimax|混元|通义|千问', re.I)
_TRADE = re.compile(r'供货|供应|直供|自营|转售|批发|出售|求购|采购|收量|报价|提供|对接|有货|量大|合作|出租|接入|招代理')
_OFFER = re.compile(_TRADE.pattern + r'|现签|中转')


def noise(text):
    value = unicodedata.normalize('NFKC', text or '').strip()
    if _ACK.fullmatch(value) or _CHAT.fullmatch(value):
        return True
    if _UNRELATED.search(value) and _PROMO.search(value) and not _PROTECT.search(value):
        return True
    # Keep questions, currency, numbers and symbols that might be order replies.
    return all(ch in ' !。.~、,，…\n\t\r\u200d\ufe0f' or 0x1F300 <= ord(ch) <= 0x1FAFF
               for ch in value)


def repeat_key(item, lane, model, day):
    """Only share a successful first pass. Every source retains its own review."""
    text = str(item.get('text') or '').strip()
    peer = str(item.get('sender_peer') or '')
    # Masked handles can turn two distinct offers into identical text.
    if (not day or not peer.isdecimal() or not item.get('group_peer') or len(text) < MIN_OFFER_LENGTH
            or _MASK.search(text) or item.get('mentions')):
        return None
    group = item['group_peer']
    standalone = not any(item.get(k) for k in ('context', 'context_before', 'context_after'))
    offer = _OFFER.search(text) and standalone
    if offer:
        # Ignore decoration only at the edges. Amounts, negation, URLs and contacts stay significant.
        clean = text.strip('✨🔥⭐🚀📣📢💎🌟★☆ \t\r\n')
        clean = re.sub(r'\s+', ' ', clean)
        if len(clean) >= MIN_REPEAT_LENGTH or (len(clean) >= MIN_OFFER_LENGTH and _PRODUCT.search(clean)
                                                and _TRADE.search(clean)):
            text, group = clean, None
    if group is not None and len(text) < MIN_REPEAT_LENGTH:
        return None
    payload = ['v2', lane, model, os.getenv('TYPESAFE_CACHE_EPOCH', '1'),
               item.get('target_profile') or os.getenv('JEV_TARGET_PROFILE', 'default'),
               day, group, peer, item.get('sender'), text,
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



def pressure_skip(text, context=()):
    """Skip only long, signal-free text during backlog pressure.

    Existing context is included so a long reply is retained when nearby messages
    carry the actual product or trading signal. This pure check never mutates data.
    """
    value = unicodedata.normalize('NFKC', str(text or '')).strip()
    if len(value) <= PRESSURE_MAX_LENGTH:
        return False
    values = [value]
    if isinstance(context, str):
        values.append(context)
    else:
        try:
            for item in context:
                values.append(str(item.get('text') or '') if isinstance(item, dict) else str(item or ''))
        except TypeError:
            pass
    joined = '\n'.join(values)
    # Obfuscated group spam may insert zero-width/variation characters inside signal words.
    signal_text = ''.join(ch for ch in unicodedata.normalize('NFKC', joined)
                          if unicodedata.category(ch) != 'Cf'
                          and not 0xFE00 <= ord(ch) <= 0xFE0F
                          and not 0xE0100 <= ord(ch) <= 0xE01EF)
    return not (_PRODUCT.search(signal_text) or _TRADE.search(signal_text) or _SIGNAL.search(signal_text))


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
