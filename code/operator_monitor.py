"""Read-only, bounded projection of the bot's last checkpoint for the operator panel."""
import json
import time
import sqlite3
from contextlib import closing

import gotd_collector
import jev_prefilter
import queue_prefilter
import web_runtime as runtime


_QUEUE_CACHE = {}
_QUEUE_CACHE_SECONDS = 10


PHASES = {
    'starting': '正在准备采集和筛选', 'operator': '正在处理运营私聊和通知',
    'history': '正在补读群消息', 'watch': '正在连接群监听',
    'screen': '正在初筛和复核下游消息', 'review': '正在检查下游复核队列',
    'learning': '正在学习筛选规则', 'replay': '正在回放筛选规则',
    'idle': '等待下一次消息或任务', 'stopping': '正在结束后台任务',
}


def number(value):
    return value if type(value) is int and 0 <= value <= 2**53 - 1 else None


def flag(value):
    return value if type(value) is bool else None


def mapping(value):
    return value if isinstance(value, dict) else {}


def recent_jev_expiry(config):
    # 只返回近期的故障类别。历史重试仍在队列中，恢复初筛后不能继续报密钥过期。
    try:
        with closing(sqlite3.connect(config.database.resolve().as_uri() + '?mode=ro', uri=True, timeout=.1)) as db:
            failed, success = db.execute("""SELECT
                MAX(CASE WHEN status='pending' AND score IS NULL AND updated_at>=datetime('now','-30 minutes')
                    AND last_error LIKE '%401%key%expired%' THEN updated_at END), MAX(screened_at)
                FROM upstream_review_queue""").fetchone()
            return bool(failed and (not success or failed > success))
    except (sqlite3.Error, OSError):
        return False


def lane_queue(source):
    return {key: number(source.get(key)) for key in (
        'local_pending', 'local_skipped', 'jev_reused', 'ready', 'review_pending',
        'eta_minutes', 'seconds', 'exhausted', 'replayed')}


def _configured_groups(config, lane):
    path = config.data / 'analysis-pipelines.json'
    try:
        settings = json.loads(path.read_text(encoding='utf8'))
    except FileNotFoundError:
        settings = {}
    if not isinstance(settings, dict):
        raise ValueError('invalid pipeline group settings')
    values = settings.get(lane)
    if values is None and lane == 'upstream' and config.groups.is_file():
        return {str(group.peer).lstrip('@').casefold()
                for group in gotd_collector.load_groups(config.groups)}
    if values is None:
        return None
    if not isinstance(values, list) or any(not isinstance(value, (str, int)) for value in values):
        raise ValueError('invalid pipeline group list')
    return {str(value).lstrip('@').casefold() for value in values}


def _live_queue_snapshot(config):
    """Read exact queue counts from SQLite without touching queue state or calling providers."""
    cache_key = str(config.database.resolve())
    now = time.monotonic()
    cached = _QUEUE_CACHE.get(cache_key)
    if cached and now - cached[0] < _QUEUE_CACHE_SECONDS:
        return cached[1]
    if not config.database.is_file():
        return None
    try:
        down_groups = _configured_groups(config, 'downstream')
        up_groups = _configured_groups(config, 'upstream')
        down_scope, down_params = queue_prefilter.downstream_scope(down_groups)
        if up_groups is None:
            up_scope, up_params = '', ()
        elif not up_groups:
            up_scope, up_params = ' AND 0', ()
        else:
            values = sorted(up_groups)
            marks = ','.join('?' for _ in values)
            up_scope = (f" AND (lower(ltrim(q.group_peer,'@')) IN ({marks}) OR "
                        f"lower(ltrim(g.handle,'@')) IN ({marks}))")
            up_params = tuple(values + values)
        uri = config.database.resolve().as_uri() + '?mode=ro'
        with closing(sqlite3.connect(uri, uri=True, timeout=.25)) as db:
            db.execute('PRAGMA query_only=ON')
            down = db.execute("""SELECT
                count(*) FILTER (WHERE dead_letter=0),
                count(*) FILTER (WHERE retry_count>0 AND dead_letter=0),
                count(*) FILTER (WHERE dead_letter=1),
                max((julianday('now')-julianday(collected_at))*86400.0) FILTER (WHERE dead_letter=0),
                count(*) FILTER (WHERE dead_letter=0 AND local_screen=0),
                count(*) FILTER (WHERE dead_letter=0 AND local_screen=1)
                FROM messages WHERE processed=0""" + down_scope, down_params).fetchone()
            skipped, reused = db.execute("""SELECT
                count(*) FILTER (WHERE local_screen=2),
                count(*) FILTER (WHERE local_screen=3)
                FROM messages WHERE local_screen IN (2,3)""" + down_scope, down_params).fetchone()
            table_names = {row[0] for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('review_queue','prefilter_replay')")}
            review_pending = None
            if 'review_queue' in table_names:
                review_scope, review_params = queue_prefilter.downstream_scope(down_groups)
                review_pending = db.execute(
                    "SELECT count(*) FROM review_queue WHERE status IN ('pending','running')" + review_scope,
                    review_params).fetchone()[0]
            replayed = (db.execute('SELECT count(*) FROM prefilter_replay WHERE replayed=1' + down_scope,
                                   down_params).fetchone()[0] if 'prefilter_replay' in table_names else 0)
            up = db.execute("""SELECT
                count(*) FILTER (WHERE q.status='pending'),
                count(*) FILTER (WHERE q.status='pending' AND q.last_error<>''),
                count(*) FILTER (WHERE q.status='pending' AND q.score IS NULL AND q.local_screen=0),
                count(*) FILTER (WHERE q.status='pending' AND q.score IS NULL AND q.local_screen=1),
                count(*) FILTER (WHERE q.status='pending' AND q.score IS NOT NULL),
                count(*) FILTER (WHERE q.local_screen=2),
                count(*) FILTER (WHERE q.local_screen=3),
                count(*) FILTER (WHERE q.last_error='expired_7d')
                FROM upstream_review_queue q LEFT JOIN groups g USING(group_peer) WHERE 1""" + up_scope,
                up_params).fetchone()
        result = {
            'downstream': {'pending': down[0], 'retrying': down[1], 'exhausted': down[2],
                           'oldest_seconds': down[3], 'local_pending': down[4], 'ready': down[5],
                           'local_skipped': skipped, 'jev_reused': reused, 'replayed': replayed,
                           'review_pending': review_pending},
            'upstream': {'pending': up[0], 'failed': up[1], 'local_pending': up[2], 'ready': up[3],
                         'review_pending': up[4], 'local_skipped': up[5], 'jev_reused': up[6],
                         'exhausted': up[7]},
        }
        _QUEUE_CACHE[cache_key] = (now, result)
        return result
    except (OSError, sqlite3.Error, ValueError, TypeError, AttributeError):
        return None


def snapshot(config):
    # @ADR-0007 停机后仍有状态文件。锁判断进程是否在，心跳只判断记录是否新鲜。
    lock = runtime.InstanceLock(config.lock)
    running = not lock.acquire()
    lock.release()
    stop = config.stop.exists()
    try:
        s = mapping(json.loads(config.status_file.read_text(encoding='utf8')))
    except (OSError, ValueError, RecursionError):
        s = {}
    now = time.time()

    def timestamp(key):
        val = s.get(key)
        if type(val) in (float, int) and 0 < val <= now + 60:
            return int(val)

    beat = timestamp('heartbeat_at')
    up, lanes = mapping(s.get('upstream')), mapping(s.get('analysis_pipelines'))
    scan, review = mapping(s.get('scan')), mapping(s.get('review'))
    backlog, recovery = mapping(s.get('jev_backlog')), mapping(s.get('recovery'))
    live_queues = _live_queue_snapshot(config)
    if live_queues is not None:
        down_live, up_live = live_queues['downstream'], live_queues['upstream']
        backlog = {**down_live, 'stalled': bool(running and (down_live.get('oldest_seconds') or 0) >
                                                  2 * config.interval)}
        up = {**up_live, 'reviewed_24h': mapping(s.get('upstream')).get('reviewed_24h')}
        review = {**mapping(s.get('review')), 'queue': {'pending': down_live.get('review_pending')}}
    watch = mapping(s.get('watch_groups'))
    failed = sum(bool(mapping(g).get('failed')) or mapping(g).get('status') in
                 ('disconnected', 'unavailable', 'event_rejected') for g in watch.values())
    issues = []
    queue_issues = []
    # Never return raw status, exception messages, peer IDs or free-form diagnostic text.
    def issue(condition, label, *, queue=False):
        if condition:
            issues.append(label)
            if queue:
                queue_issues.append(label)
    issue(s.get('watch_started') is False or s.get('watch_worker_alive') is False, '群监听未启动或已中断')
    issue(failed, f'{failed} 个群监听异常')
    issue(recovery.get('collector_error') or recovery.get('failed_groups'), '群历史消息补读不完整')
    issue(s.get('poll_error') or (s.get('operator_enabled') and s.get('operator_identity_ok') is False), '运营私聊收发异常')
    issue(s.get('health_monitor_error'), '运行检查失败，部分数据可能过时')
    issue(s.get('scan_error'), '群消息筛选出现错误')
    if lanes.get('downstream') is not False:
        issue(backlog.get('stalled'), '部分群消息已积压超过两个处理周期', queue=True)
        issue(backlog.get('retrying') or backlog.get('exhausted') or (not backlog and scan.get('jev_errors')), 'JEV 初筛有失败记录', queue=True)
        issue(review.get('review_error') or s.get('review_adapter') not in (None, 'available', 'disabled'), '下游模型复核未就绪或返回异常')
    if lanes.get('upstream') is not False:
        issue(s.get('upstream_loaded') is False or up.get('error'), '上游工作线程停止或处理异常')
        if running and number(up.get('failed')) and recent_jev_expiry(config):
            issues.append('JEV 初筛密钥已过期（401），请更新密钥并重启机器人。待处理消息已保留。')
        else:
            issue(up.get('failed'), '上游队列有处理失败的消息', queue=True)
    health = mapping(s.get('health')).get('state')
    if health in ('degraded', 'unhealthy') and not issues:
        issues.append('上次运行检查发现异常，筛选结果可能不完整')
    if not running:
        state = 'stopped' if stop else ('unexpected' if beat else 'offline')
    elif not beat:
        state = 'unknown'
    elif now - beat > runtime.HEALTH_STALE_SECONDS:
        state = 'stale'
    elif stop:
        state = 'stopping'
    elif s.get('scans_paused'):
        state = 'paused'
    elif issues:
        state = 'degraded'
    elif health == 'healthy':
        state = 'healthy'
    else:
        state = 'starting'
    phase = PHASES.get(str(s.get('phase')), '等待运行记录更新')
    if live_queues is not None:
        down_live, up_live = live_queues['downstream'], live_queues['upstream']
        down_live.update(eta_minutes=(number(backlog.get('eta_minutes')) if running and beat and
                                      now - beat <= runtime.HEALTH_STALE_SECONDS else None),
                         seconds=(number(backlog.get('seconds')) if running and beat and
                                  now - beat <= runtime.HEALTH_STALE_SECONDS else None))
        up_live.update(eta_minutes=(number(up.get('eta_minutes')) if running and beat and
                                    now - beat <= runtime.HEALTH_STALE_SECONDS else None),
                       seconds=(number(up.get('seconds')) if running and beat and
                                now - beat <= runtime.HEALTH_STALE_SECONDS else None))
        queues = dict(upstream=lane_queue(up_live), downstream=lane_queue(down_live))
        jev_pending = down_live['ready']
        review_pending = number(down_live['review_pending'])
        up_pending, up_failed = number(up_live['pending']), number(up_live['failed'])
        queue_source = 'database'
    else:
        # Once stopped, a checkpoint can be arbitrarily old; never label it as current backlog.
        if not running:
            backlog, up, review = {}, {}, {}
        queues = dict(upstream=lane_queue(up), downstream=lane_queue(backlog))
        jev_pending = number(backlog.get('ready', backlog.get('pending')))
        review_pending = number(mapping(review.get('queue')).get('pending'))
        up_pending, up_failed = number(up.get('pending')), number(up.get('failed'))
        queue_source = 'checkpoint'
    return dict(state=state, running=running, checked=int(now), heartbeat=beat, started=timestamp('started_at'),
                prefilter=dict(high=jev_prefilter.HIGH_WATER, low=jev_prefilter.LOW_WATER,
                               window=jev_prefilter.WINDOW, percent=jev_prefilter.PRIORITY_PERCENT,
                               pressure=jev_prefilter.PRESSURE_HIGH_WATER,
                               minLength=jev_prefilter.MIN_REPEAT_LENGTH,
                               upstream=flag(up.get('priority_mode')), downstream=flag(scan.get('priority_mode'))),
                policyVersion=runtime.POLICY_VERSION if s.get('policy_version') == runtime.POLICY_VERSION else None,
                reportedMode={'upstream': flag(lanes.get('upstream')), 'downstream': flag(lanes.get('downstream'))},
                phase=phase, phaseSince=timestamp('phase_since'), issues=issues,
                queueOnly=bool(issues) and issues == queue_issues,
                lastGroup=timestamp('last_group_at'), lastBatch=timestamp('last_batch_at'),
                lastUpstream=timestamp('last_upstream_at'), lastHistory=timestamp('last_history_at'),
                groups=len(watch) if watch else number(recovery.get('groups')),
                watchStarted=flag(s.get('watch_started')), watchAlive=flag(s.get('watch_worker_alive')),
                batchErrors=number(scan.get('jev_errors')),
                failedGroups=failed if watch else None, stored=number(recovery.get('stored')),
                operator=flag(s.get('operator_enabled')), chatPending=number(mapping(s.get('operator_chat')).get('pending')),
                upstream=flag(lanes.get('upstream')), downstream=flag(lanes.get('downstream')),
                upstreamBusy=flag(s.get('upstream_busy')), upPending=up_pending,
                upFailed=up_failed, upReviewed=number(up.get('reviewed_24h')),
                queueSource=queue_source, queues=queues,
                jevPending=jev_pending, reviewPending=review_pending,
                batch=number(scan.get('batch_size')), leads=number(scan.get('leads_queued')))
