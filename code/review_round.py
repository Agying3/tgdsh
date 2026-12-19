#!/usr/bin/env python3
"""Second-pass review of JEV candidates by the assistant model.

JEV gives a cheap first pass. Anything whose purchase score is strictly above
0.5 is exported with its original text and nearby public context, reviewed by
the model, and the verdict is validated (evidence must be a literal excerpt of
the message) before it is stored. Export and apply are separate so the model
never writes to the database directly.

Usage:
    python3 review_round.py export --out /tmp/review-packet.jsonl
    python3 review_round.py apply --in /tmp/review-verdicts.jsonl
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

import review_notify

DEFAULT_DB = "telegram-observation.sqlite3"
SCHEMA = """CREATE TABLE IF NOT EXISTS llm_reviews (
    group_peer TEXT NOT NULL, message_id TEXT NOT NULL, sender_peer TEXT NOT NULL,
    purchase_intent_score REAL NOT NULL, decision TEXT NOT NULL CHECK(decision IN ('lead','not_lead','uncertain')),
    reason TEXT NOT NULL, evidence TEXT NOT NULL, reviewer TEXT NOT NULL,
    reviewed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY(group_peer, message_id, sender_peer))"""


def connect(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute(SCHEMA)
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(llm_reviews)")}
    if "ccmax_fit" not in columns:
        conn.execute("ALTER TABLE llm_reviews ADD COLUMN ccmax_fit TEXT")
    from dsh_review import QUEUE_SCHEMA

    conn.executescript(QUEUE_SCHEMA)
    return conn


def queue_candidates(conn: sqlite3.Connection, queue, *, threshold: float = 0.50, allowed_groups=None) -> int:
    """Persist candidates above the configured review threshold."""
    added = 0
    for candidate in candidates(conn, threshold=threshold):
        if allowed_groups is not None and str(candidate['group_peer']).lstrip('@').casefold() not in allowed_groups:
            continue
        key = (str(candidate["group_peer"]), str(candidate["message_id"]), str(candidate["sender_peer"]))
        queue.db.execute("BEGIN IMMEDIATE")
        try:
            added += int(queue.enqueue(candidate))
            row = queue.db.execute("SELECT payload_json FROM review_queue WHERE group_peer=? AND message_id=? AND sender_peer=? AND status='pending'", key).fetchone()
            if row is not None:
                payload = json.loads(row[0])
                payload["context_before"] = candidate["context_before"]
                payload["context_after"] = candidate["context_after"]
                queue.db.execute("UPDATE review_queue SET payload_json=? WHERE group_peer=? AND message_id=? AND sender_peer=? AND status='pending'",
                                 (json.dumps(payload, ensure_ascii=False), *key))
            queue.db.execute("COMMIT")
        except BaseException:
            queue.db.execute("ROLLBACK")
            raise
    return added


def adjacent_messages(conn: sqlite3.Connection, group_peer: str, message_id: str) -> tuple[list[str], list[str]]:
    """Use only available messages from this group, ordered from older to newer."""
    try:
        mid = int(message_id)
    except (TypeError, ValueError):
        return [], []
    def side(operator, direction):
        return [row[0] for row in conn.execute(
            f"SELECT text FROM messages WHERE group_peer=? AND CAST(message_id AS INTEGER) {operator} ? "
            f"AND text IS NOT NULL AND text<>'' ORDER BY CAST(message_id AS INTEGER) {direction} LIMIT 20",
            (str(group_peer), mid))]
    before = side("<", "DESC")
    return list(reversed(before)), side(">", "ASC")


def candidates(conn: sqlite3.Connection, *, threshold: float = 0.50) -> list[dict]:
    if conn.row_factory is None:
        conn.row_factory = sqlite3.Row
    rows = conn.execute(
        """SELECT j.group_peer, j.message_id, j.sender_peer, j.answers_json, m.sender, m.text,
                  m.message_time, m.context_json
           FROM jev_results j
           JOIN messages m ON m.group_peer = j.group_peer AND m.message_id = j.message_id
                              AND m.sender_peer IS j.sender_peer
           LEFT JOIN llm_reviews r ON r.group_peer = j.group_peer AND r.message_id = j.message_id
                                    AND r.sender_peer = j.sender_peer
           WHERE r.message_id IS NULL AND NOT EXISTS (
               SELECT 1 FROM review_queue q WHERE q.group_peer=j.group_peer AND q.message_id=j.message_id
               AND q.sender_peer IS j.sender_peer AND q.last_error='expired_7d')"""
    ).fetchall()
    out = []
    for row in rows:
        answers = json.loads(row["answers_json"] or "{}")
        score = review_notify.purchase_score(answers)
        if score is None or score <= threshold:
            continue
        try:
            context = json.loads(row["context_json"] or "[]")
        except ValueError:
            context = []
        before, after = adjacent_messages(conn, row["group_peer"], row["message_id"])
        out.append(
            {
                "group_peer": row["group_peer"],
                "message_id": row["message_id"],
                "sender_peer": row["sender_peer"],
                "sender": row["sender"],
                "time": row["message_time"],
                "text": row["text"],
                "context": [c for c in context if isinstance(c, str)][:5],
                "context_before": before,
                "context_after": after,
                "purchase_intent_score": score,
                "jev": {
                    "lead_type": (answers.get("lead_type") or {}).get("choice"),
                    "product_need": (answers.get("product_need") or {}).get("choice"),
                    "relevance": (answers.get("relevance") or {}).get("noul"),
                    "fit": (answers.get("fit") or {}).get("choice"),
                },
            }
        )
    return sorted(out, key=lambda x: -x["purchase_intent_score"])


def main() -> int:
    ap = argparse.ArgumentParser(description="Export or apply the model review of JEV candidates")
    ap.add_argument("mode", choices=("export", "apply", "list", "queue", "run", "status", "report", "recover"))
    ap.add_argument("--db", "--database", dest="db", default=DEFAULT_DB,
                    help="调用方共享的 Telegram observation SQLite 路径")
    ap.add_argument("--out")
    ap.add_argument("--in", dest="inp")
    ap.add_argument("--reviewer", default="deepseek-v4.1-flash")
    args = ap.parse_args()

    conn = connect(args.db)
    try:
        if args.mode in ("queue", "run", "status", "report", "recover"):
            from dsh_review import ReviewQueue, default_adapter

            queue = ReviewQueue(args.db)
            try:
                added = queue_candidates(conn, queue) if args.mode in ("queue", "run") else 0
                result = {"dsh_interface": "unavailable_unverified", "enqueued": added}
                if args.mode == "run":
                    results = queue.run(default_adapter())
                    result.update({"processed": results, "queue": queue.status()})
                elif args.mode == "recover":
                    result.update({"recovered": queue.recover_running(), "queue": queue.status()})
                elif args.mode == "report":
                    targets = queue.target_report()
                    result.update({"targets": targets,
                                   "counts": {key: len(value) for key, value in targets.items()}})
                else:
                    result["queue"] = queue.status()
                print(json.dumps(result, ensure_ascii=False, indent=1))
                return 0
            finally:
                queue.close()
        pending = candidates(conn)
        if args.mode == "list":
            for c in pending:
                print(json.dumps({k: c[k] for k in ("group_peer", "message_id", "sender_peer", "sender", "time", "purchase_intent_score", "jev")}, ensure_ascii=False))
            print(f"pending={len(pending)}", file=sys.stderr)
            return 0
        if args.mode == "export":
            if not args.out:
                ap.error("--out is required for export")
            Path(args.out).write_text(
                "\n".join(json.dumps(c, ensure_ascii=False) for c in pending) + ("\n" if pending else ""), encoding="utf-8"
            )
            print(f"exported={len(pending)} to {args.out}", file=sys.stderr)
            return 0

        if not args.inp:
            ap.error("--in is required for apply")
        applied = rejected = 0
        for line in Path(args.inp).read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            verdict = json.loads(line)
            key = (str(verdict["group_peer"]), str(verdict["message_id"]), str(verdict["sender_peer"]))
            row = conn.execute(
                "SELECT answers_json, text, context_json, m.sender, m.message_time FROM jev_results j JOIN messages m "
                "ON m.group_peer=j.group_peer AND m.message_id=j.message_id AND m.sender_peer IS j.sender_peer "
                "WHERE j.group_peer=? AND j.message_id=? AND j.sender_peer=?",
                key,
            ).fetchone()
            if row is None:
                row = (None, verdict.get("text") or "", None)
                rejected += 1
                continue
            answers = json.loads(row["answers_json"] or "{}")
            item = {"text": row["text"], "context": json.loads(row["context_json"] or "[]")}
            try:
                from dsh_review import validate_verdict

                score = review_notify.purchase_score(answers)
                if score is None or score <= 0.5:
                    raise ValueError("score gate")
                if str(verdict.get("decision") or "").lower() in ("lead", "yes"):
                    evidence = str(verdict.get("evidence") or "")
                    if not evidence or evidence not in item["text"]:
                        raise ValueError("evidence is not from target message")
                checked = validate_verdict(verdict, item["text"], score)
            except Exception as exc:  # noqa: BLE001 - a bad verdict is a data error, not a crash
                print(f"reject {key}: {type(exc).__name__}", file=sys.stderr)
                rejected += 1
                continue
            if checked is None:
                print(f"reject {key}: score gate", file=sys.stderr)
                rejected += 1
                continue
            conn.execute(
                "INSERT OR REPLACE INTO llm_reviews(group_peer,message_id,sender_peer,purchase_intent_score,decision,reason,evidence,reviewer,ccmax_fit) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                (*key, checked["purchase_intent_score"], checked["decision"], checked["reason"], checked["evidence"], args.reviewer, checked["ccmax_fit"]),
            )
            payload = json.dumps({
                "group_peer": key[0], "message_id": key[1], "sender_peer": key[2],
                "sender": row["sender"] or "", "time": row["message_time"] or "",
                "text": item["text"], "context": item["context"],
                "purchase_intent_score": score,
                "jev": answers,
            }, ensure_ascii=False)
            conn.execute("""INSERT OR IGNORE INTO review_queue
                (group_peer,message_id,sender_peer,purchase_intent_score,payload_json,status)
                VALUES(?,?,?,?,?,'pending')""", (*key, score, payload))
            conn.execute("""UPDATE review_queue SET status='completed',last_error='',updated_at=CURRENT_TIMESTAMP
                WHERE group_peer=? AND message_id=? AND sender_peer=?""", key)
            applied += 1
        conn.commit()
        print(f"applied={applied} rejected={rejected}", file=sys.stderr)
        return 0 if rejected == 0 else 1
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
