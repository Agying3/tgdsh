"""Read-only, bounded projection of the bot's last checkpoint for the operator panel."""
import json
import time
import sqlite3
from contextlib import closing

import jev_prefilter
import web_runtime as runtime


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
                upstreamBusy=flag(s.get('upstream_busy')), upPending=number(up.get('pending')),
                upFailed=number(up.get('failed')), upReviewed=number(up.get('reviewed_24h')),
                queues=dict(upstream=lane_queue(up), downstream=lane_queue(backlog)),
                jevPending=number(backlog.get('ready', backlog.get('pending'))), reviewPending=number(mapping(review.get('queue')).get('pending')),
                batch=number(scan.get('batch_size')), leads=number(scan.get('leads_queued')))
