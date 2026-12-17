"""Local rules before JEV. No network calls, no synthetic model scores."""
import hashlib
import json
import os
import re
import unicodedata

HIGH_WATER = 500
LOW_WATER = 200
WINDOW = 300
# Only skip unrelated discussion under sustained queue pressure.
PRESSURE_HIGH_WATER = 5000
POLICY_VERSION = 'ccmax-evidence-v3'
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
    payload = [POLICY_VERSION, lane, model, os.getenv('TYPESAFE_CACHE_EPOCH', '1'),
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

# @ADR-0006 Keep short trade replies and disguised product names out of the noise rules.
_GAME = re.compile(r'侍妾|闭关|修炼|法宝|元婴|秘匣|心劫|天机|道务|梦寻图|斗法|出海猎妖|元神|双修|天渊|灵力|灵石|灵界|修为|神魂|主魂|宗门|渡劫|道友|道侣|炼丹|灵兽|飞升|功法|洞府|天道感应|天阶|慕兰|香火|仙盟|分宝|远航归来|灵气|炼虚|仙界|灵宠|道法|妖兽|神识|修仙|灵根|仙途|境界突破|储物袋|秘境|道心|仙石|'
    r'【(?:鱼篓|正魔大战|天道股市|玄骨遗府|万宝楼|猎妖船|辨报·|暴风山|阴冥 第)|抱拳表态【守信平分】|'
    r'本群还有.{1,10}进行中或等待播报|已记下\(\d+/\d+ 位表态\)|入议,现有 \d+ 位长老|今日已经问安过了|'
    r'已加入落云秘圃队伍|今日助人好礼已达上限|空间裂缝尚未稳定|显灵成功!|已提交第\d+轮【?(?:护|镇|侦|破)|【七派密议】|【炼神】|你投了【(?:外海|近海|暗礁)】|\.一键收取精华')
_GAME_CMD = re.compile(r'[.。](?:探寻裂缝|同往|正魔大战|入道|玄骨行动|航向|每日任务|小世界|帮一把|领日课|准|开密议|岛况|日课|搜集军报|鱼篓|入议|边境军功|领残钥|登船|签到|查看背包|背包|钓鱼|出海|收菜|排行榜|我的排名|开桌|加入)(?:\s.*)?')
# @ADR-0006 队伍进度“2/4”也长得像报价。只匹配可辨认的游戏模板，保留单独数字。
_GAME_RECEIPT = re.compile(
    r'的储物袋\s+法宝/丹药/杂物:|【深海航线】第\d+日,船头指向|'
    r'^(?:\[[^\]\n]{1,60}\]\s*)?登船\(\d+/\d+(?:,本周 \d+/\d+)?\)。(?:船长可发 \.起锚|$)|'
    r'^记下了(?:[:](?:城南道观|秦府夜宴|散修集市))?\(\d+/\d+ 人已(?:选|出招)\)。$|'
    r'^🧧 恭喜 .{1,64} 抢到 [\d.]+ LDC!\s*✅ 已自动分发到论坛账户')
_BOT = re.compile(r'(?:已处理第\d+次广告消息,已删除并永久禁言|本群本轮发起次数已满.{0,60}重置后再来[!。]?|/?(?:签到成功|签到失败)[!。]?|/(?:start|help|checkin|rank|sign|签到)(?:@\w+)?)',re.I)
_PHONE = re.compile(r'(?:水果机|水果機|苹果机|苹果手机|苹果1[5-9]|iphone1[5-9]|未拆封手机).{0,40}(?:代理|折起|现货|全新|货源|利润|利潤|一台|担保|擔保|供应|拿货|看我|简介)',re.I)
_PROSPECT = re.compile(r'cc|claud|max|api|key|官k|中转|转发站|号池|注入|签名|现签|并发|rpm|倍率|跑付|跑量|上游|下游|供货|对接|收量|自营|模型|渠道|token|额度|源头|批发|直供|分组|缓存|降智|opus|sonnet|kiro|gemini|gpt|aws|oai|azure|gcp|deepseek|kimi|glm|qwen|codex|实付|邀请码|轉發|中轉|簽名|克劳德|клод|\b(?:dm|pm|buy|sell|need|offer|looking for|price|credits?|quota|relay|resell)\b',re.I)
_DEAL = re.compile(r'求|买|卖|收|出[售租]|能接|接吗|接不接|能开|有没|给个|急需|想要|能试|来点|^(?:\?+|\+\d+)$|采购|找|谁有|有没有|有货|有量|要个|多少钱|怎么[卖收]|价格|报价|询价|试用|便宜|合作|拿货|包月|日结|计费|加我|私聊|联系我|有无|还[有能]|\d\s*(?:元|刀|折|块|[uU]\b)|[$¥￥]|^[+＋]?\d+(?:[.,]\d+)?[?？!。]?$|^(?:可以|能|能接吗|私我|出|私|来|要|有|还有吗|有吗|滴滴|蹲|同问|带我|看看|怎么弄|发我|多少|求个|什么价|能试吗|能用吗|稳吗|有的私)[?？!。]*$')


def skip_reason(text, context=(), *, pressure=False):
    """Return a local exclusion reason, never an inferred JEV score."""
    if noise(text):
        return 'noise'
    value = unicodedata.normalize('NFKC', str(text or '')).strip()
    if isinstance(context, (str, dict)):
        context = [context]
    nearby = [str(c.get('text') or '') if isinstance(c, dict) else str(c or '') for c in context or ()]
    joined = unicodedata.normalize('NFKC', '\n'.join([value, *nearby]))
    compact = re.sub(r'[\W_\ufe00-\ufe0f]+', '', joined)
    if (_PROSPECT.search(compact) or _PROSPECT.search(joined) or _PRODUCT.search(compact)
            or _PRODUCT.search(joined)):
        return None
    if _GAME_RECEIPT.search(value) or _GAME_CMD.fullmatch(value) or (_GAME.search(value) and (value.startswith(('.', '。', '/'))
            or re.search(r'【|】|你|今日|本群|位表态|长老|获得|成功|失败|已|正在|等级|剩余|[×!]', value))):
        if not re.search(r'求购|采购|收量|报价|供货|怎么卖|多少钱|买入|出售|长期收|大量收', joined):
            return 'game'
    if _BOT.fullmatch(value) or _PHONE.search(re.sub(r'[\W_]+', '', value)):
        return 'bot_or_spam'
    if pressure and not (_DEAL.search(value) or _DEAL.search(joined) or _SIGNAL.search(joined)
                         or _SIGNAL.search(compact) or _TRADE.search(compact)):
        return 'no_signal'
    return None
