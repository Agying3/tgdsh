"""Persist one notification per sustained failure in the existing outbox."""
from __future__ import annotations

import time

from review_notify import NotificationOutbox


FAULT_SCOPE = "__health__"
FAULT_LABELS = {"telegram": "Telegram 群采集", "jev": "JEV 初筛", "review": "模型复核"}
ALERT_AFTER_SECONDS = 60 * 60


class FaultAlerts:
    def __init__(self, path, destination, *, clock=time.time, after=ALERT_AFTER_SECONDS):
        self.path = path
        self.destination = destination
        self.clock = clock
        self.after = after

    def record(self, component, failed):
        if component not in FAULT_LABELS:
            raise ValueError("unknown health component")
        box = NotificationOutbox(self.path)
        try:
            box.db.execute("""CREATE TABLE IF NOT EXISTS runtime_faults(
                id INTEGER PRIMARY KEY AUTOINCREMENT, component TEXT NOT NULL,
                since REAL NOT NULL, last_failure REAL NOT NULL, recovered_at REAL
            )""")
            box.db.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS one_active_fault ON runtime_faults(component) WHERE recovered_at IS NULL"
            )
            now = self.clock()
            box.db.execute("BEGIN IMMEDIATE")
            try:
                if not failed:
                    row = box.db.execute(
                        "SELECT id FROM runtime_faults WHERE component=? AND recovered_at IS NULL", (component,)
                    ).fetchone()
                    if row is not None:
                        box.db.execute("UPDATE runtime_faults SET recovered_at=? WHERE id=?", (now, row[0]))
                        box.db.execute("""UPDATE private_notification_outbox
                            SET status='failed',last_error='recovered_before_send',updated_at=CURRENT_TIMESTAMP
                            WHERE destination=? AND group_peer=? AND message_id=? AND status='pending'""",
                            (self.destination, FAULT_SCOPE, f"{component}:{row[0]}"))
                else:
                    box.db.execute("INSERT OR IGNORE INTO runtime_faults(component,since,last_failure) VALUES(?,?,?)",
                                   (component, now, now))
                    box.db.execute("UPDATE runtime_faults SET last_failure=? WHERE component=? AND recovered_at IS NULL",
                                   (now, component))
                    incident, since = box.db.execute(
                        "SELECT id,since FROM runtime_faults WHERE component=? AND recovered_at IS NULL", (component,)
                    ).fetchone()
                    if now - since >= self.after:
                        box.enqueue(self.destination, FAULT_SCOPE, f"{component}:{incident}",
                                    f"{FAULT_LABELS[component]}持续失败已满一小时。请查看机器人状态。")
                box.db.execute("COMMIT")
            except BaseException:
                box.db.execute("ROLLBACK")
                raise
        finally:
            box.close()

    def active(self):
        box = NotificationOutbox(self.path)
        try:
            exists = box.db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='runtime_faults'"
            ).fetchone()
            if not exists:
                return {}
            now = self.clock()
            return {row[0]: int(max(0, now - row[1])) for row in box.db.execute(
                "SELECT component,since FROM runtime_faults WHERE recovered_at IS NULL"
            )}
        finally:
            box.close()
