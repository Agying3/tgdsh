"""Group directory, operator selection and applied monitoring policy."""
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import tempfile
import time
from contextlib import closing

import gotd_collector
import operator_audit
from telegram_store import strip_credentials


def inventory_path(config):
    return config.data / 'telegram-inventory.json'


def alias(peer):
    return str(peer or '').strip().lstrip('@').casefold()


def _safe(value):
    return strip_credentials(' '.join(str(value or '').split()))[:120]


def _atomic(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile('w', encoding='utf8', dir=path.parent, delete=False) as tmp:
        name = tmp.name
    try:
        with open(name, 'w', encoding='utf8') as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2)
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def document(config):
    try:
        data = config.groups.read_bytes()
    except FileNotFoundError:
        data = b'{"groups":[]}'
    raw = json.loads(data)
    if isinstance(raw, list):
        raw = {'groups': raw}
    if not isinstance(raw, dict) or not isinstance(raw.get('groups'), list):
        raise ValueError('群配置缺少列表')
    seen = set()
    for row in raw['groups']:
        if (not isinstance(row, dict) or not isinstance(row.get('peer'), str)
                or not alias(row['peer']) or alias(row['peer']) in seen
                or type(row.get('enabled', True)) is not bool
                or type(row.get('strict_prefilter', False)) is not bool):
            raise ValueError('群配置无效或重复')
        seen.add(alias(row['peer']))
    return raw, hashlib.sha256(data).hexdigest()[:20]


def selection(config):
    doc, version = document(config)
    rows = [r for r in doc['groups'] if r.get('enabled', True)]
    groups = tuple(gotd_collector.group_spec(r) for r in rows)
    return version, groups, frozenset(alias(r['peer']) for r in rows if r.get('strict_prefilter'))


def remember(config, candidate, mapping):
    version, _, strict = candidate
    rows = [dict(peer=g.peer, name=g.name, type=k[0], id=k[1], strict_prefilter=alias(g.peer) in strict)
            for k,g in mapping.items()]
    _atomic(config.data / 'groups-applied.json', dict(version=version, groups=rows))
    return version, tuple(gotd_collector.group_spec(row) for row in rows), strict


def previous(config):
    try:
        doc = json.loads((config.data / 'groups-applied.json').read_text(encoding='utf8'))
        return (doc['version'], tuple(gotd_collector.group_spec(r) for r in doc['groups']),
                frozenset(alias(r['peer']) for r in doc['groups'] if r['strict_prefilter']))
    except (OSError, KeyError, TypeError, ValueError):
        return None


def lane_scope(config, lane, peers):
    try:
        settings = json.loads((config.data / 'analysis-pipelines.json').read_text(encoding='utf8'))
    except FileNotFoundError:
        settings = {}
    if not isinstance(settings, dict):
        raise ValueError('invalid pipeline group settings')
    values = settings.get(lane)
    permitted = None if peers is None else {alias(p) for p in peers}
    if values is None:
        return permitted
    if not isinstance(values, list) or any(not isinstance(v, (str, int)) for v in values):
        raise ValueError('invalid pipeline group list')
    requested = {alias(v) for v in values}
    if permitted is None:
        return requested
    for row in read_inventory(config)['groups']:
        keys = {alias(row['peer']), 'id:' + row['id']}
        if requested & keys:
            requested.update(keys)
    return requested & permitted


def read_inventory(config):
    try:
        result = json.loads(inventory_path(config).read_text(encoding='utf8'))
        if isinstance(result, dict) and isinstance(result.get('groups'), list):
            return result
    except (OSError, ValueError):
        pass
    return {'groups': [], 'folders': [], 'updated_at': None}


def write_inventory(config, raw, *, follow=None):
    # @ADR-0007 只缓存目录所需字段，排除私聊、消息正文以及不完整的响应。
    if (not isinstance(raw, dict) or raw.get('folder_error') or
            any(not isinstance(raw.get(k), list) for k in ('chats', 'folders'))):
        raise ValueError('目录不完整')
    labels = {}
    folders = set()
    explicit = {}
    for folder in raw['folders']:
        if not isinstance(folder, dict) or not (folder.get('title') or folder.get('name')):
            raise ValueError('文件夹响应无效')
        title = _safe(folder.get('title') or folder.get('name'))
        folders.add(title)
        members = folder.get('members', folder.get('chats', []))
        if type(members) is int:
            members = []
        if not isinstance(members, list):
            raise ValueError('文件夹成员无效')
        keys = set()
        for member in members:
            peer = member.get('peer', member) if isinstance(member, dict) else None
            if not isinstance(peer, dict) or not peer.get('id'):
                raise ValueError('文件夹成员无效')
            if peer.get('type') in ('chat','channel'):
                key = (peer['type'], str(peer['id']))
                keys.add(key)
                labels.setdefault(key, set()).add(title)
        if folder.get('explicit') is True:
            number = folder.get('id')
            if type(number) is not int or number <= 0 or number in explicit:
                raise ValueError('文件夹编号无效')
            explicit[number] = (title, keys)
    rows, seen = [], set()
    for chat in raw['chats']:
        peer = chat.get('peer') if isinstance(chat, dict) else None
        if not isinstance(peer, dict) or not peer.get('type') or not peer.get('id'):
            raise ValueError('群目录响应无效')
        if peer['type'] not in ('chat','channel'):
            continue
        key = gotd_collector.peer_key(peer)
        if not key or chat.get('forbidden') or peer.get('forbidden') or chat.get('left') or peer.get('left'):
            continue
        kind, ident = key
        username = alias(peer.get('username'))
        if not re.fullmatch('[a-z0-9_]{1,64}', username):
            username = ''
        handle = username or 'id:' + ident
        if handle in seen:
            raise ValueError('群标识冲突')
        seen.add(handle)
        rows.append(dict(peer=handle, id=ident, type=kind, username=username,
                         name=_safe(chat.get('title') or chat.get('name') or peer.get('title')
                                    or peer.get('name') or chat.get('display_name') or handle),
                         folders=sorted(labels.get(key, set()))))
    if not rows and (not raw['chats'] or read_inventory(config)['groups']):
        raise ValueError('未收到有效群目录')
    readable = {(r['type'],r['id']) for r in rows}
    choices = [dict(id=i, title=name, members=sorted(ids)) for i,(name,ids) in explicit.items()
               if ids and ids <= readable]
    if follow and not any(f['id']==follow['id'] and f['title']==follow['title'] for f in choices):
        raise ValueError('跟随的文件夹为空、已更名或群目录不完整')
    payload = dict(groups=rows, folders=sorted(folders), followFolders=choices, updated_at=int(time.time()),
                   membershipKnown=bool(raw.get('membershipKnown') or labels or not folders))
    _atomic(inventory_path(config), payload)
    return payload


def refresh_status(config, update=None):
    config.data.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(config.audit, timeout=3)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS runtime_control(key TEXT PRIMARY KEY,value TEXT NOT NULL,updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)")
        if update:
            db.execute("INSERT OR REPLACE INTO runtime_control(key,value,updated_at) VALUES('groups_inventory_refresh',?,CURRENT_TIMESTAMP)",
                       (json.dumps(update),))
        row = db.execute("SELECT value FROM runtime_control WHERE key='groups_inventory_refresh'").fetchone()
        return json.loads(row[0]) if row else {}


def request_inventory_refresh(config, username):
    current = refresh_status(config)
    if current.get('status') in ('queued','running') and time.time()-current.get('updated_at',0) < 120:
        return current
    request = refresh_status(config, {'status':'queued','updated_at':int(time.time())})
    with closing(sqlite3.connect(config.outbox)) as db, db:
        operator_audit.record(db, username, 'groups.inventory.refresh', 'queued')
    return request


def refresh(config, discover, web_folders):
    refresh_status(config, {'status':'running', 'updated_at':int(time.time())})
    try:
        doc, version = document(config)
        follow = doc.get('follow_folder')
        raw = discover()
        if not follow and not raw.get('membershipKnown') and not any(f.get('members') or f.get('chats') for f in raw['folders']):
            try:
                extra = web_folders(config)
            except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
                extra = None
            if extra is not None:
                raw = dict(raw, folders=raw['folders'] + extra, membershipKnown=True)
            elif read_inventory(config).get('membershipKnown') and read_inventory(config)['folders']:
                raise ValueError('文件夹来源暂时不可用')
        inventory = write_inventory(config, raw, follow=follow)
        result = {'status':'done'}
        if follow:
            result.update(sync_follow(config, follow, version, inventory))
    except Exception as exc:
        result = {'status':'failed', 'error':type(exc).__name__}
    return refresh_status(config, dict(result, updated_at=int(time.time())))


def saved_folders(config):
    # @ADR-0007 私聊 #群 的历史快照只补充带日期的归属，不能据此新增可监听对象。
    if not config.audit.exists():
        return {}
    try:
        with closing(sqlite3.connect(config.audit.as_uri()+'?mode=ro', uri=True, timeout=.3)) as db:
            row = db.execute("SELECT value, date(updated_at,'localtime') FROM runtime_control "
                             "WHERE key='folder_choices'").fetchone()
        if not row or not row[1]:
            return {}
        labels = {}
        for folder in json.loads(row[0]):
            title = _safe(folder['title']) + ' · ' + row[1]
            for member in folder['members']:
                key = (member['type'], str(member['id']))
                labels.setdefault(key,set()).add(title)
        return labels
    except (sqlite3.Error, TypeError, ValueError, KeyError, RecursionError):
        return {}


def catalog(config, inventory=None):
    if inventory is None:
        inventory = read_inventory(config)
    historical = {} if inventory.get('membershipKnown') else saved_folders(config)
    raw, version = document(config)
    by_key = {alias(r['peer']): r for r in raw['groups']}
    identities = {(g.get('type'),str(g['id'])):key for key,g in by_key.items() if g.get('id')}
    prior = previous(config)
    if prior:
        identities.update({g.identity:alias(g.peer) for g in prior[1] if g.identity and alias(g.peer) in by_key})
    pinned = set(identities.values())
    rows = []
    for item in inventory['groups']:
        # 保留旧的游标键。公开用户名后来出现时，不能把 id:123 变成第二个群。
        numeric = 'id:' + item['id']
        handle = alias(item['peer'])
        binding = identities.get((item['type'],item['id']))
        if binding is None:
            binding = next((key for key in (numeric,handle) if key in by_key and key not in pinned), None)
        original = by_key.pop(binding, None)
        if not original and handle in pinned:
            item = dict(item, peer=numeric)
        old = original or {}
        labels = item['folders'] or sorted(historical.get((item['type'], item['id']), ()))
        folder = old.get('folder',raw.get('folder'))
        if not labels and not inventory.get('membershipKnown') and old and folder:
            labels = [_safe(folder) + ' · 原配置']
        rows.append(dict(item, peer=old.get('peer',item['peer']), folders=labels, readable=True,
                         enabled=bool(original and old.get('enabled',True)),
                         strict_prefilter=old.get('strict_prefilter',False)))
    for old in by_key.values():
        folder = old.get('folder',raw.get('folder'))
        rows.append(dict(peer=old['peer'], name=_safe(old.get('name') or old['peer']),
                         folders=[_safe(folder)+' · 原配置'] if folder else [], readable=False,
                         enabled=old.get('enabled', True), strict_prefilter=old.get('strict_prefilter',False)))
    revision = hashlib.sha256((version + json.dumps(inventory, sort_keys=True)).encode()).hexdigest()[:20]
    return raw, version, revision, inventory, rows


def sync_follow(config, follow, version, inventory):
    # @ADR-0007 只有本次在线查全的群 ID 可以改变监听。手动停用和自动移出分开记录。
    doc, current, _, _, rows = catalog(config, inventory)
    if current != version:
        raise Conflict('同步期间配置已更改')
    folder = next(f for f in inventory['followFolders'] if f['id'] == follow['id'])
    members = set(map(tuple, folder['members']))
    old = {g['peer']:g for g in doc['groups']}
    added = removed = 0
    for item in rows:
        key = item['peer']
        entry = old.get(key)
        if (item.get('type'), item.get('id')) in members:
            if entry is None:
                entry = {'peer':key, 'enabled':True, 'strict_prefilter':False}
                doc['groups'].append(entry)
                added += 1
            elif entry.pop('follow_removed', False):
                entry['enabled'] = True
                added += 1
            entry.update({k:item[k] for k in ('id','type','name')})
            entry['follow_managed'] = True
        elif entry and entry.get('follow_managed') and entry.get('enabled', True):
            entry.update(enabled=False, follow_removed=True)
            removed += 1
    if document(config)[0] != doc:
        publish(config, doc, expected=version)
    return dict(folderId=follow['id'], added=added, removed=removed, total=len(members))


def snapshot(directory, period, ranking, running):
    config = directory.config
    doc, version, revision, inventory, rows = catalog(config)
    try:
        status = json.loads(config.status_file.read_text(encoding='utf8')) if running else {}
    except (OSError, ValueError):
        status = {}
    fresh = bool(running and 0 <= time.time()-float(status.get('heartbeat_at') or 0) < 900)
    active = fresh and not status.get('scans_paused') and not config.stop.exists()
    watch = status.get('watch_groups', {})
    applied = status.get('groups_config_reload', {})
    lanes = status.get('group_lanes', {})
    by_peer = {alias(r['group']):r for r in ranking.get('groups', [])}
    folders = set(inventory['folders'])
    for row in rows:
        key = alias(row['peer'])
        folders.update(row['folders'])
        metric = by_peer.get(key) or by_peer.get('id:'+row.get('id','')) or {}
        for field in ('messages','targets','completed','up','down','pending','skippedUp','skippedDown'):
            row[field] = metric.get(field,0)
        row.update(grade=metric.get('grade','观察'), inputs=metric.get('inputs'))
        stat = watch.get(row['peer'], {})
        if not running:
            state = '已停机'
        elif not fresh:
            state = '心跳过期'
        elif not active:
            state = '停止中' if config.stop.exists() else '已暂停'
        elif stat and status.get('watch_started'):
            state = {'watching':'监听中','connecting':'等待来信','disconnected':'已断线',
                     'unavailable':'无法连接','event_rejected':'消息异常'}.get(stat.get('status'),'待核实')
            if status.get('watch_worker_alive') is False:
                state = '监听异常'
        else:
            state = '等待连接' if row['enabled'] else '未监听'
        row['listening'] = state
        row['scans'] = [name for lane,name in [('upstream','上游'), ('downstream','下游')]
                        if active and status.get('analysis_pipelines',{}).get(lane) and key in lanes.get(lane,[])]
        row['lastScan'] = status.get('group_history',{}).get(row['peer']) if fresh else None
    rows.sort(key=lambda r: (('A','B','C','观察').index(r['grade']), -r['targets']/max(r['messages'],1),
                             -r['messages'], not r['enabled'], r['name'].casefold()))
    return dict(period=period, groups=rows, folders=sorted(folders), inventoryAt=inventory['updated_at'],
                followFolder=doc.get('follow_folder'),
                followOptions=[dict(id=f['id'],title=f['title'],count=len(f['members']))
                               for f in inventory.get('followFolders',[])],
                membershipKnown=inventory.get('membershipKnown',False), inventoryCount=len(inventory['groups']),
                revision=revision, running=running, inventoryRefresh=refresh_status(config),
                configReload=applied if applied.get('version') == version else {}, _cache=ranking.get('_cache'))


class Conflict(ValueError):
    pass


def save(directory, payload, username):
    if (not isinstance(payload,dict) or set(payload)-{'followFolder'} != {'revision','groups'}
            or not isinstance(payload['groups'], list)):
        raise ValueError('群配置格式无效')
    config = directory.config
    doc, version, revision, inventory, rows = catalog(config)
    if revision != payload['revision']:
        raise Conflict('目录或配置已变化，请重新打开群聊后再保存')
    known = {r['peer']:r for r in rows}
    old = {r['peer']:r for r in doc['groups']}
    if 'followFolder' in payload:
        selected = payload['followFolder']
        if selected is None:
            doc.pop('follow_folder', None)
        elif type(selected) is not int:
            raise ValueError('文件夹编号无效')
        elif selected != doc.get('follow_folder',{}).get('id'):
            option = next((f for f in inventory.get('followFolders',[]) if f['id']==selected), None)
            if not option:
                raise ValueError('请刷新目录并选择完整的文件夹')
            doc['follow_folder'] = dict(id=selected,title=option['title'])
    seen, saved = set(), []
    for row in payload['groups']:
        if (not isinstance(row,dict) or set(row) != {'peer','enabled','strict_prefilter'}
                or not isinstance(row['peer'],str) or row['peer'] not in known or row['peer'] in seen
                or type(row['enabled']) is not bool or type(row['strict_prefilter']) is not bool):
            raise ValueError('群不在当前目录内、重复或开关值无效')
        key = row['peer']
        seen.add(key)
        item = known[key]
        if row['enabled'] and not (item['readable'] or item['enabled']):
            raise ValueError('请先刷新群目录并确认该群可读')
        if key in old or row['enabled'] or row['strict_prefilter']:
            entry = {**old.get(key,{'folder':''}), **{k:item[k] for k in ('name','id','type') if k in item}, **row}
            if item['enabled'] != row['enabled']:
                entry.pop('follow_removed', None)
                if row['enabled']:
                    entry.pop('follow_managed', None)
            saved.append(entry)
    if seen != set(known):
        raise ValueError('群列表不完整，请重新加载')
    doc['groups'] = saved
    publish(config, doc, expected=version)
    with closing(sqlite3.connect(config.outbox)) as db, db:
        operator_audit.record(db, username, 'groups.config.update', f'{len(saved)} groups')
    return dict(enabled=sum(r['enabled'] for r in saved), strict=sum(r['enabled'] and r['strict_prefilter'] for r in saved))


def publish(config, doc, *, expected):
    from web_runtime import InstanceLock
    lock = InstanceLock(config.data / 'edit-groups.lock')
    if not lock.acquire():
        raise Conflict('另一个操作正在修改群配置，请稍后重试')
    try:
        if document(config)[1] != expected:
            raise Conflict('配置已变化，请重新打开群聊')
        _atomic(config.groups, doc)
    finally:
        lock.release()
