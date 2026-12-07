#!/usr/bin/env python3
"""Automatic lead notification: queue one record per newly reviewed lead.

Runs only after a read-only scan, JEV triage and DSV4.1F review have written
`llm_reviews`. For every `decision='lead'` whose message has never been queued
for the operator chat before, it appends a `pending` row to
`private_notify_outbox` under the fixed destination and a dedicated scope.

Properties this module guarantees, each covered by a test:
  * destination is always the verified operator chat (peer 7378507277);
  * one queue record per (group, message), forever: re-running a scan, or running
    several rounds, never appends a second record for the same lead;
  * a message that already has any outbox row (any scope) is skipped — so nothing
    is queued twice even across the round-summary and command paths;
  * `status='unknown'` rows are left untouched and are never retried here;
  * it never sends. It only writes queue records; sending stays with
    `command_entry.py flush`, behind its enable marker;
  * it never opens a chat and has no group-posting code path;
  * `--dry-run` writes nothing and prints exactly what it would queue.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

from command_entry import ALLOWED_PEER, DESTINATION, REPLY_SCOPE, candidate_rows, render_targets
from review_notify import NotificationOutbox

DB = "telegram-observation.sqlite3"
OUTBOX = "private-notify.sqlite3"
LEAD_SCOPE = "__lead__"

# Scopes the command entry is allowed to send. Round summaries live in __round__ and
# are deliberately excluded, so old pending summaries are never flushed by accident.
SENDABLE_SCOPES = (REPLY_SCOPE, LEAD_SCOPE)


def lead_rows(db: str = DB) -> list[dict]:
    """Reviewed leads, newest first, as the same dicts the command entry renders."""
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=5)
    try:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "review_queue" not in tables:
            return []
        columns = {row[1] for row in conn.execute("PRAGMA table_info(llm_reviews)")}
        if "ccmax_fit" not in columns:
            return []
        completed = {(str(row[0]), str(row[1]), str(row[2])) for row in conn.execute(
            """SELECT q.group_peer,q.message_id,q.sender_peer
               FROM review_queue q JOIN llm_reviews r
                 ON r.group_peer=q.group_peer AND r.message_id=q.message_id AND r.sender_peer=q.sender_peer
               WHERE q.status='completed' AND r.decision='lead' AND r.ccmax_fit='yes'"""
        )}
    finally:
        conn.close()
    return [row for row in candidate_rows(db, decisions=("lead",), limit=200)
            if row.get("decision") == "lead"
            and (str(row.get("group_peer")), str(row.get("message_id")), str(row.get("sender_peer"))) in completed]


def _read(path: str, sql: str, params: tuple = ()) -> list[dict]:
    """Read the outbox through a short-lived read-only connection.

    Reusing the writer's connection for reads proved flaky when several outbox
    files are opened in one process, so every read opens its own handle.
    """
    if not Path(path).exists():
        return []
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute(sql, params).fetchall()]
    finally:
        conn.close()


def lead_key(row: dict) -> str:
    return f"lead:{row['group_peer']}:{row['message_id']}"


def already_known(outbox: str, row: dict) -> bool:
    """True when this message already has a queue record in any scope."""
    key = lead_key(row)
    if _read(outbox, "SELECT 1 AS hit FROM private_notification_outbox WHERE message_id=? LIMIT 1", (key,)):
        return True
    return False


def plan(db: str = DB, outbox: str = OUTBOX) -> dict:
    """Dry-run: what would be queued, without touching the outbox at all."""
    rows = lead_rows(db)
    items = []
    for row in rows:
        key = lead_key(row)
        exists = (_read(outbox,
                        "SELECT status, remote_id FROM private_notification_outbox WHERE message_id=? LIMIT 1",
                        (key,)) or [None])[0]
        state = "skip_existing" if (exists or already_known(outbox, row)) else "would_queue"
        items.append({
            "key": key,
            "state": state,
            "existing_status": exists["status"] if exists else None,
            "sender": row.get("sender"),
            "score": row.get("purchase_intent_score"),
            "group_peer": row.get("group_peer"),
            "message_id": row.get("message_id"),
            "payload_preview": render_targets([row])[:160],
        })
    snapshot = _read(outbox, "SELECT group_peer, status, COUNT(*) AS n"
                             " FROM private_notification_outbox GROUP BY group_peer, status")
    return {
        "dry_run": True,
        "destination": DESTINATION,
        "leads_total": len(rows),
        "would_queue": sum(1 for i in items if i["state"] == "would_queue"),
        "skipped": sum(1 for i in items if i["state"] == "skip_existing"),
        "items": items,
        "outbox_snapshot": snapshot,
    }


def enqueue(db: str = DB, outbox: str = OUTBOX) -> dict:
    """Append one pending record per new lead. Idempotent; never sends."""
    rows = lead_rows(db)
    created, skipped = [], []
    box = NotificationOutbox(outbox)
    try:
        for row in rows:
            key = lead_key(row)
            if already_known(outbox, row):
                skipped.append(key)
                continue
            if box.enqueue(DESTINATION, LEAD_SCOPE, key, render_targets([row])):
                created.append({"key": key, "status": "pending"})
            else:
                skipped.append(key)
    finally:
        box.close()
    return {"queued": created, "skipped": skipped, "sent": 0,
            "destination": DESTINATION, "scope": LEAD_SCOPE}


def queue_state(outbox: str = OUTBOX) -> dict:
    rows = _read(outbox, "SELECT group_peer, message_id, status, attempt, remote_id"
                         " FROM private_notification_outbox ORDER BY created_at")
    return {"rows": rows, "count": len(rows)}


def main() -> int:
    ap = argparse.ArgumentParser(description="Queue operator notifications for new leads")
    ap.add_argument("mode", choices=("plan", "enqueue", "state"))
    ap.add_argument("--db", "--database", dest="db", default=DB,
                    help="与审核命令共享的 Telegram observation SQLite 路径")
    ap.add_argument("--outbox", default=OUTBOX)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    if args.mode == "plan" or (args.mode == "enqueue" and args.dry_run):
        print(json.dumps(plan(args.db, args.outbox), ensure_ascii=False, indent=1))
        return 0
    if args.mode == "enqueue":
        print(json.dumps(enqueue(args.db, args.outbox), ensure_ascii=False, indent=1))
        return 0
    print(json.dumps(queue_state(args.outbox), ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
