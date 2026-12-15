"""Operator-only views over independent upstream and downstream evidence."""
import html
import json
import re
import sqlite3
from contextlib import closing

import command_entry as commands
import upstream_pipeline as upstream
import relay_review
from telegram_store import public_username, strip_credentials

SCHEMA = """
CREATE TABLE IF NOT EXISTS operator_people (
 number INTEGER PRIMARY KEY AUTOINCREMENT, sender_peer TEXT NOT NULL UNIQUE);
CREATE TABLE IF NOT EXISTS operator_list_cursor (
 operator TEXT PRIMARY KEY, mode TEXT NOT NULL, numbers TEXT NOT NULL, position INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS operator_list_replies (
 operator TEXT NOT NULL, message_id TEXT NOT NULL, reply TEXT NOT NULL, PRIMARY KEY(operator,message_id));
"""
PAGE = 10
HELP = "发 #list 查看未联系名单，可加 上游、下游、已联系 或 全部。发 详情 03、01 03 已联系 或 恢复 03。"
def is_relay_identity(name, username=""):
    """Compatibility wrapper for the shared exact-identity matcher."""
    return relay_review.identity_match(name, username) is not None


def parse(text):
    text = text.strip().rstrip('。.!！').rstrip()
    if re.fullmatch(r"#list(?:\s+.*)?", text, re.I | re.S):
        mode = text[5:].strip()
        return ("list", mode) if mode in ("", "上游", "下游", "已联系", "全部") else ("help", "")
    if text == "下一页":
        return "next", ""
    match = re.fullmatch(r"(详情|恢复)\s*([0-9]{1,18})", text)
    if match:
        return match[1], [int(match[2])]
    match = re.fullmatch(r"(?:编号\s*)?([0-9]{1,18}(?:\s+[0-9]{1,18})*)\s*已联系", text)
    if match:
        return "已联系", list(dict.fromkeys(map(int, match[1].split())))
    # 旧路由可能把未识别的编号解释成整批联系；含歧义时只提示用法。
    if re.search(r'\d', text) and '已联系' in text and not text.startswith('上游补充') and '@' not in text:
        return "help", ""


def legacy_peers(db, states, statuses):
    # @ADR-0006：旧库只有群和消息号。用原消息找回账号，不能按同名昵称合并不同的人。
    result = set()
    for row in states.all_states().values():
        if row['status'] in statuses:
            peers = db.execute("SELECT DISTINCT sender_peer FROM messages WHERE group_peer=? AND message_id=?",
                               (row['group_peer'], row['message_id'])).fetchall()
            if len(peers) == 1 and peers[0][0]:
                result.add(str(peers[0][0]))
    return result


def contacted(db, states, people):
    flags = dict(db.execute("SELECT sender_peer,status FROM contacts WHERE sender_peer<>''"))
    old = legacy_peers(db, states, {'contacted'})
    return {peer for peer in people if flags.get(peer, 'contacted' if peer in old else None) == 'contacted'}


def set_contacts(db, peers, status):
    for peer in peers:
        if peer.startswith('legacy-name:'):
            db.execute("""UPDATE contacts SET status=?, last_contacted_at=CASE WHEN ?='contacted'
                         THEN CURRENT_TIMESTAMP ELSE last_contacted_at END
                         WHERE identity_key=? AND coalesce(sender_peer,'')=''""",
                       (status, status, peer.removeprefix('legacy-name:')))
    db.executemany("""INSERT INTO contacts(identity_key,sender_peer,display_name,status,last_contacted_at)
        VALUES(?,?,?,?,CASE WHEN ?='contacted' THEN CURRENT_TIMESTAMP END)
        ON CONFLICT(identity_key) DO UPDATE SET status=excluded.status,
        last_contacted_at=COALESCE(excluded.last_contacted_at,contacts.last_contacted_at)""",
        ((peer, peer, name, status, status) for peer, name in peers.items() if not peer.startswith('legacy-name:')))


def _short(value, length):
    text = ' '.join(strip_credentials(value).split())
    return html.escape(text[:length], quote=False) + ('…' if len(text) > length else '')


def _rank(person):
    up = person.get('up', {})
    down = person.get('down', [])
    return (up.get('decision') == 'supplier' or bool(down), upstream._priority_rpm(up),
            upstream._contact_priority(up), down[0]['purchase_intent_score'] if down else 0,
            up.get('last_seen_at') or '', -person['number'])


def _line(person, mode):
    user = person['username']
    identity = f'<code>@{user}</code>' if user else _short(person['name'] or '未知用户', 18) + '（无用户名）'
    labels, notes = [], []
    if 'up' in person and mode != '下游':
        up = person['up']
        labels.append('明确供货' if up['decision'] == 'supplier' else '潜在上游')
        notes.append(up['summary'] or '供货关系待核实')
    if 'down' in person and mode != '上游':
        labels.append('下游客户')
        notes.append(person['down'][0]['evidence'])
    if person.get('relay_hidden') and 'down' in person:
        notes.append('疑似代发上游已隐藏')
    if not labels:
        labels.append('历史联系人')
        notes.append('暂无留存证据')
    status = ' · 已联系' if mode == '全部' and person['contacted'] else ''
    summary = ' / '.join(_short(note, 30 // len(notes)) for note in notes)
    return f"{person['number']:02d} {identity} · {'/'.join(labels)}{status} · {summary}"


def parse_object(raw):
    # 单条旧档案损坏时仍要保留账号和联系状态，避免整份名单不可用。
    try:
        value = json.loads(raw)
    except (TypeError, ValueError, RecursionError):
        return {}
    return value if isinstance(value, dict) else {}


def _load(pipeline, states):
    db = pipeline.db
    db.executescript(SCHEMA)
    relay_review.refresh_profiles(db)
    people = {}
    for row in db.execute("""SELECT p.*, (SELECT reason FROM upstream_reviews r WHERE r.sender_peer=p.sender_peer
            AND r.decision=p.decision ORDER BY r.rowid DESC LIMIT 1) AS summary
            FROM upstream_profiles p WHERE decision IN ('supplier','pending') ORDER BY p.rowid"""):
        up = dict(row)
        up['details'] = parse_object(up.pop('current_details_json'))
        relay = relay_review.review(db, row['sender_peer'], row['display_name'], pipeline._username(row['sender_peer']))
        people[row['sender_peer']] = {'up': up, 'name': row['display_name'], 'relay_hidden': relay['status'] in relay_review.ACTIVE_STATUSES,
                                      'relay_reason': relay['reason']}
    for row in commands.candidate_rows(pipeline.db_path, ('lead',), -1, confirmed_buyers=True,
                                      threshold=pipeline.threshold):
        peer = str(row['sender_peer'] or '')
        if peer.isdecimal():
            people.setdefault(peer, {'name': row['sender']}).setdefault('down', []).append(row)
    # Retain historical contacted identities even after their candidate/profile rows age out.
    historical = {str(peer): str(name or '') for peer, name in db.execute(
        "SELECT sender_peer,display_name FROM contacts WHERE status IN ('contacted','restored') AND sender_peer<>''")}
    for peer in legacy_peers(db, states, {'contacted'}):
        historical.setdefault(peer, '')
    for peer, name in historical.items():
        people.setdefault(peer, {'name': name or peer})
    for peer, person in people.items():
        if 'relay_hidden' in person:
            continue
        relay = relay_review.review(db, peer, person['name'], pipeline._username(peer))
        person['relay_hidden'] = relay['status'] in relay_review.ACTIVE_STATUSES
        person['relay_reason'] = relay['reason']
    db.commit()
    seen = contacted(db, states, {peer: p['name'] for peer, p in people.items()})
    # 仅昵称的历史记录有自己的编号，永远不绑定同名的 Telegram 账号。
    for key, name, status in db.execute("""SELECT identity_key,display_name,status FROM contacts
            WHERE coalesce(sender_peer,'')='' AND status IN ('contacted','restored')"""):
        peer = 'legacy-name:' + key
        people[peer] = {'name': name or key}
        if status == 'contacted':
            seen.add(peer)
    # Only allocate on first appearance. A sorted position or a message id cannot serve as a durable contact number.
    known = dict(db.execute('SELECT sender_peer,number FROM operator_people'))
    with db:
        for peer in people:
            if peer not in known:
                db.execute('INSERT OR IGNORE INTO operator_people(sender_peer) VALUES(?)', (peer,))
    indexed = {}
    for peer, number, username in db.execute('''SELECT sender_peer,number,username FROM operator_people
            LEFT JOIN telegram_sender_names USING(sender_peer)'''):
        if peer in people:
            indexed[number] = dict(people[peer], number=number, peer=peer, username=public_username(username),
                                   contacted=peer in seen)
    return indexed


def _matches(p, mode):
    if mode == '全部':
        return True
    if mode == '已联系':
        return p['contacted']
    return not p['contacted'] and (not mode or ('up' if mode == '上游' else 'down') in p)


def _for_mode(person, mode):
    result = dict(person)
    if result.get('relay_hidden') or mode == '下游':
        result.pop('up', None)
    if mode == '上游':
        result.pop('down', None)
    return result if 'up' in result or 'down' in result or not result.get('relay_hidden') else None


def _page(db, people, action, mode):
    if action == 'next':
        cursor = db.execute('SELECT * FROM operator_list_cursor WHERE operator=?', (commands.ALLOWED_PEER,)).fetchone()
        if not cursor:
            return '请先发 #list 查看名单。'
        mode, numbers, start = cursor['mode'], json.loads(cursor['numbers']), cursor['position']
        # Keep the original order across arrivals. Remove contacts only from the unread tail so no row is skipped.
        numbers[start:] = [n for n in numbers[start:] if n in people
                           and (person := _for_mode(people[n], mode)) is not None
                           and _matches(person, mode)]
        if start >= len(numbers):
            return '已经是最后一页。发 #list 可刷新名单。'
    else:
        start = 0
        visible = [person for raw in people.values()
                   if (person := _for_mode(raw, mode)) is not None and _matches(person, mode)]
        numbers = [p['number'] for p in sorted(visible, key=_rank, reverse=True)]
    db.execute('INSERT OR REPLACE INTO operator_list_cursor VALUES(?,?,?,?)',
               (commands.ALLOWED_PEER, mode, json.dumps(numbers), start + PAGE))
    title = {'上游': '未联系上游', '下游': '未联系下游', '': '未联系'}.get(mode, mode)
    # 网页和私聊可以在翻页间修改已读联系人。分页仍按原位置，人数只计仍匹配的记录。
    total = len(numbers)
    count = total - sum(n not in people or not _matches(people[n], mode) for n in numbers[:start])
    rows = [f'<b>{title} · 共 {count} 人 · 第 {start // PAGE + 1}/{max(1, (total+PAGE-1)//PAGE)} 页</b>']
    rows.extend(_line(people[n], mode) for n in numbers[start:start+PAGE])
    if start + PAGE < total:
        rows.append('回复「下一页」继续')
    if total:
        rows.append('详情 03 · 01 03 已联系 · 恢复 03')
    return '\n'.join(rows)


def _detail(pipeline, person):
    person = _for_mode(person, '全部') or person
    parts = [f"<b>编号 {person['number']:02d} · {'已联系' if person['contacted'] else '未联系'}</b>"]
    if person.get('relay_hidden'):
        parts.append('疑似代发上游已隐藏 · ' + _short(person.get('relay_reason') or '命中已知标识', 100))
    if 'up' in person:
        parts.append(pipeline.report(sender_peer=person['peer']) or '上游原始材料已不可用。')
    if 'down' in person:
        parts.append('<b>下游客户 · 全部来源</b>')
        for row in person['down']:
            source = upstream._source_line(dict(row, group_handle=row['handle'], message_time='', time=row['message_time']))
            parts.append('\n'.join([*upstream._identity({'display_name': row['sender'],
                         'username': person['username']}, [row]), _short(row['reason'], 95),
                         '💬「' + _short(row['evidence'], 80) + '」', source]))
    if len(parts) == 1:
        parts.append(_line(person, '全部') + '\n该账号只有联系历史；当前没有可查看的上游或下游证据。')
    return commands.REPORT_PART_SEPARATOR.join(upstream._split_report('\n\n'.join(parts)))


def _execute(pipeline, people, request):
    action, arg = request
    if action in ('list', 'next'):
        return _page(pipeline.db, people, action, arg)
    if any(n not in people for n in arg):
        return '有编号不存在，未修改任何记录。请发 #list 全部 核对编号。'
    if action == '详情':
        return _detail(pipeline, people[arg[0]])
    if action not in ('已联系', '恢复'):
        return HELP
    set_contacts(pipeline.db, {people[n]['peer']: people[n]['name'] for n in arg},
                 'contacted' if action == '已联系' else 'restored')
    numbers = ' '.join(f'{n:02d}' for n in arg)
    return (numbers if len(numbers) <= 500 else f'共 {len(arg)} 人') + (' 已标记为已联系。' if action == '已联系' else ' 已恢复为未联系。')


def handle(config, request, operator, message_id=None):
    if operator != commands.ALLOWED_PEER:
        raise PermissionError('operator only')
    action, arg = request
    if action == 'help':
        return HELP
    with closing(upstream.UpstreamPipeline(config.database, config.outbox, threshold=config.threshold)) as pipeline, \
            closing(commands.LeadStates(str(config.data / 'lead-states.sqlite3'))) as states:
        people = _load(pipeline, states)
        with pipeline.db:
            # 分页游标、联系状态与回执同事务落盘，跨库入队失败后只能补发，不能再执行。
            pipeline.db.execute('BEGIN IMMEDIATE')
            if message_id is not None:
                saved = pipeline.db.execute('SELECT reply FROM operator_list_replies WHERE operator=? AND message_id=?',
                                            (operator, message_id)).fetchone()
                if saved:
                    return saved[0]
            reply = _execute(pipeline, people, request)
            if message_id is not None:
                pipeline.db.execute('INSERT INTO operator_list_replies VALUES(?,?,?)', (operator, message_id, reply))
            return reply


def recover_replies(config):
    with closing(sqlite3.connect(config.database, timeout=10)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='operator_list_replies'").fetchone():
            return
        rows = db.execute("SELECT message_id,reply FROM operator_list_replies WHERE operator=? AND reply<>'' ORDER BY rowid",
                          (commands.ALLOWED_PEER,)).fetchall()
        for mid, reply in rows:
            commands.queue_reply(None, mid, reply, outbox=str(config.outbox))
            with db:
                db.execute("UPDATE operator_list_replies SET reply='' WHERE operator=? AND message_id=?",
                           (commands.ALLOWED_PEER, mid))


def suppress_pending(config, key):
    group, _, mid = str(key).removeprefix('lead:').rpartition(':')
    with closing(sqlite3.connect(config.database, timeout=10)) as db, \
            closing(commands.LeadStates(str(config.data / 'lead-states.sqlite3'))) as states:
        people = dict(db.execute('SELECT sender_peer,sender FROM messages WHERE group_peer=? AND message_id=?',
                                 (group, mid)))
        return bool(people and contacted(db, states, people))
