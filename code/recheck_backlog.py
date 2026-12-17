"""Re-evaluate unfinished JEV work locally. Preview is the default."""
import argparse
import json
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

import queue_prefilter
import web_runtime


def screen(db):
    result = {}
    for lane, query in (
        ('downstream', 'SELECT count(*) FROM messages WHERE processed=0 AND dead_letter=0'),
        ('upstream', "SELECT count(*) FROM upstream_review_queue WHERE status='pending' AND score IS NULL"),
    ):
        before = db.execute(query).fetchone()[0]
        changed = queue_prefilter.sweep(db, upstream=lane == 'upstream', recheck_ready=True,
                                         include_dead_letter=lane == 'downstream')
        after = db.execute(query).fetchone()[0]
        result[lane] = dict(before=before, skipped=before-after, after=after)
        if lane == 'downstream':
            result['failed_marked'] = changed - (before-after)
    return result


def restore(db, backup):
    # @ADR-0006 Only restore locally skipped work. Replacing the entire database
    # would also roll back new leads, contact changes and messages since the run.
    db.execute('ATTACH DATABASE ? AS old', (backup.resolve().as_uri() + '?mode=ro',))
    restored = {}
    with db:
        db.execute('BEGIN IMMEDIATE')
        for table, fields, eligible, unchanged in (
            ('messages', 'processed,local_screen,retry_count,last_error', 'b.processed=0',
             'q.dead_letter=b.dead_letter AND q.text=b.text AND q.collected_at=b.collected_at'),
            ('upstream_review_queue', 'status,local_screen,last_error,updated_at',
             "b.status='pending' AND b.score IS NULL",
             "q.status='screened' AND q.score IS NULL AND q.payload_json=b.payload_json AND q.attempts=b.attempts"),
        ):
            values = ','.join('b.' + key for key in fields.split(','))
            restored[table] = db.execute(f"""UPDATE main.{table} AS q SET ({fields})=({values})
                FROM old.{table} AS b WHERE q.local_screen=2 AND b.local_screen IN (0,1)
                AND q.group_peer=b.group_peer AND q.message_id=b.message_id AND q.sender_peer IS b.sender_peer
                AND {eligible} AND {unchanged}""").rowcount
    return dict(mode='restored', **restored)


def replay(data, *, apply=False, undo=None):
    path = data.resolve() / 'telegram-observation.sqlite3'
    if undo and (undo.resolve().parent != data.resolve() or not undo.match('before-recheck-*.sqlite3')):
        raise ValueError('只能使用同一运行目录的重筛备份')
    if not apply and not undo:
        # Use SQLite's private temporary database so even a large history does not
        # have to fit in RAM. The source handle cannot write or run migrations.
        with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as source, \
                closing(sqlite3.connect('')) as copy:
            source.backup(copy)
            return dict(mode='preview', **screen(copy))
    lock = web_runtime.InstanceLock(data / 'web-runtime.lock')
    if not lock.acquire():
        raise RuntimeError('机器人正在运行，请先停止再重筛')
    try:
        with closing(sqlite3.connect(path.as_uri() + '?mode=rw', uri=True)) as db:
            if undo:
                return restore(db, undo)
            backup = data / datetime.now().strftime('before-recheck-%Y%m%d-%H%M%S-%f.sqlite3')
            backup.touch(mode=0o600, exist_ok=False)
            with closing(sqlite3.connect(backup)) as saved:
                db.backup(saved)
                if saved.execute('PRAGMA quick_check').fetchone() != ('ok',):
                    raise RuntimeError('备份校验失败，未执行重筛')
            print('已备份', backup, flush=True)
            return dict(mode='applied', backup=str(backup), **screen(db))
    finally:
        lock.release()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data', type=Path, default=web_runtime.product_data_dir() / 'web-runtime')
    action = parser.add_mutually_exclusive_group()
    action.add_argument('--undo', type=Path, help='从本次备份恢复本地跳过的待办')
    action.add_argument('--apply', action='store_true', help='停止机器人后备份并写入结果，默认仅预览')
    args = parser.parse_args()
    print(json.dumps(replay(args.data, apply=args.apply, undo=args.undo), ensure_ascii=False, indent=2))
