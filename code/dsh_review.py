#!/usr/bin/env python3
"""Durable, serial DSH review queue for JEV purchase candidates.

This module deliberately has no OpenAI-compatible fallback.  Until a real DSH
session is verified, the default adapter reports unavailable and queue rows
remain pending for a later run.
"""
from __future__ import annotations

import json
import sqlite3
import queue_prefilter
import threading
from abc import ABC, abstractmethod
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

SCORE_THRESHOLD = 0.50
INVALID_VERDICT_RETRY_SECONDS = 60
QUEUE_SCHEMA = """
CREATE TABLE IF NOT EXISTS review_queue (
    group_peer TEXT NOT NULL,
    message_id TEXT NOT NULL,
    sender_peer TEXT NOT NULL,
    purchase_intent_score REAL NOT NULL CHECK(purchase_intent_score > 0.5 AND purchase_intent_score <= 1),
    payload_json TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('pending','running','completed')) DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY(group_peer, message_id, sender_peer)
);
CREATE INDEX IF NOT EXISTS idx_review_queue_pending
    ON review_queue(status, purchase_intent_score DESC, created_at);
CREATE TABLE IF NOT EXISTS live_review_notifications (
    group_peer TEXT NOT NULL,
    message_id TEXT NOT NULL,
    sender_peer TEXT NOT NULL,
    PRIMARY KEY(group_peer, message_id, sender_peer)
);
"""


class DSHUnavailable(RuntimeError):
    """The DSH interface cannot be used for this run."""


class ReviewValidationError(ValueError):
    """A DSH verdict failed the evidence or fit contract."""


class DSHSessionAdapter(ABC):
    """Replaceable DSH session boundary.

    Implementations must set ``interface_verified`` to True only after they
    have verified the actual DSH interface.  No compatible HTTP API belongs
    behind this boundary.
    """

    name = "dsh-unverified"
    interface_verified = False

    @property
    def available(self) -> bool:
        return bool(self.interface_verified)

    @abstractmethod
    def review(self, candidate: dict[str, Any]) -> dict[str, Any]:
        raise DSHUnavailable("DSH 接口未验证，审核任务保留待审")


class UnavailableDSHAdapter(DSHSessionAdapter):
    """Default adapter: explicit unavailable state, never a compatibility API."""

    def review(self, candidate: dict[str, Any]) -> dict[str, Any]:
        raise DSHUnavailable("DSH 接口未验证，审核任务保留待审")


class SerialDSHSessionAdapter(DSHSessionAdapter):
    """Serialize all calls through one replaceable, verified session object."""

    def __init__(self, session_factory, *, name: str = "dsh-session"):
        self._factory = session_factory
        self._session = None
        self._lock = threading.Lock()
        self.name = name
        self.interface_verified = False

    def verify(self) -> bool:
        """Create one session and require an explicit verification result."""
        with self._lock:
            session = self._factory()
            verified = bool(getattr(session, "interface_verified", False))
            if not verified:
                self._session = None
                self.interface_verified = False
                return False
            self._session = session
            self.interface_verified = True
            return True

    @property
    def available(self) -> bool:
        return bool(self.interface_verified and self._session is not None)

    def review(self, candidate: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            if not self.available:
                raise DSHUnavailable("DSH 接口未验证，审核任务保留待审")
            return self._session.review(candidate)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _score(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("purchase_intent_score must be numeric")
    value = float(value)
    if not SCORE_THRESHOLD < value <= 1:
        raise ValueError("purchase_intent_score must be strictly above 0.50")
    return value


def _key(candidate: dict[str, Any]) -> tuple[str, str, str]:
    return (str(candidate.get("group_peer")), str(candidate.get("message_id")), str(candidate.get("sender_peer")))


def _candidate_payload(candidate: dict[str, Any]) -> dict[str, Any]:
    text = candidate.get("text")
    if not isinstance(text, str) or not text.strip():
        raise ValueError("source message text is required")
    context = candidate.get("context", [])
    if not isinstance(context, list) or any(not isinstance(item, str) for item in context):
        raise ValueError("source context must be a list of strings")
    return {
        "group_peer": str(candidate.get("group_peer")),
        "message_id": str(candidate.get("message_id")),
        "sender_peer": str(candidate.get("sender_peer")),
        "sender": str(candidate.get("sender") or ""),
        "time": str(candidate.get("time") or ""),
        "text": text,
        "context": context[:20],
        "purchase_intent_score": _score(candidate.get("purchase_intent_score")),
        "jev": candidate.get("jev") if isinstance(candidate.get("jev"), dict) else {},
    }


def validate_verdict(raw: Any, text: str, score: float) -> dict[str, Any]:
    """Validate source evidence and CCMax fit before a verdict is persisted."""
    score = _score(score)
    if not isinstance(raw, dict):
        raise ReviewValidationError("DSH verdict must be an object")
    decision = str(raw.get("decision") or "").strip().lower()
    if decision == "no":
        decision = "not_lead"
    if decision not in {"lead", "uncertain", "not_lead"}:
        raise ReviewValidationError("invalid decision")
    reason = str(raw.get("reason") or "").strip()[:1000] or "(无理由)"
    fit = str(raw.get("ccmax_fit") or "unclear").strip().lower()
    if fit not in {"yes", "no", "unclear"}:
        fit = "unclear"
    evidence = str(raw.get("evidence") or "").strip()
    if evidence and evidence not in text:
        return {"purchase_intent_score": score, "decision": "uncertain", "ccmax_fit": fit,
                "reason": f"原文证据校验失败，按不确定处理：{reason}"[:1000], "evidence": ""}
    if decision == "lead" and (not evidence or fit != "yes"):
        reason = f"适配度未确认（{fit}），按不确定处理：{reason}"
        decision = "uncertain"
    return {"purchase_intent_score": score, "decision": decision, "ccmax_fit": fit,
            "reason": reason, "evidence": evidence}


class ReviewQueue:
    """SQLite-backed queue with crash recovery and one-at-a-time processing."""

    def __init__(self, db: str | Path, *, allowed_groups=None):
        self.scope, self.params = queue_prefilter.downstream_scope(allowed_groups)
        self.db = sqlite3.connect(str(db), timeout=10, isolation_level=None, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self._db_lock = threading.RLock()
        self.db.execute("PRAGMA busy_timeout=10000")
        self.db.executescript(QUEUE_SCHEMA)
        self.db.execute("""CREATE TABLE IF NOT EXISTS llm_reviews (
            group_peer TEXT NOT NULL, message_id TEXT NOT NULL, sender_peer TEXT NOT NULL,
            purchase_intent_score REAL NOT NULL, decision TEXT NOT NULL,
            reason TEXT NOT NULL, evidence TEXT NOT NULL, reviewer TEXT NOT NULL,
            reviewed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, ccmax_fit TEXT,
            PRIMARY KEY(group_peer,message_id,sender_peer))""")
        columns = {row["name"] for row in self.db.execute("PRAGMA table_info(llm_reviews)")}
        if "ccmax_fit" not in columns:
            self.db.execute("ALTER TABLE llm_reviews ADD COLUMN ccmax_fit TEXT")

    def close(self) -> None:
        self.db.close()

    def recover_running(self) -> int:
        """Reset interrupted work; caller must first ensure no review runner is active."""
        return self.db.execute(
            "UPDATE review_queue SET status='pending', last_error='recovered_after_restart', updated_at=? WHERE status='running'",
            (_now(),),
        ).rowcount

    def enqueue(self, candidate: dict[str, Any]) -> bool:
        payload = _candidate_payload(candidate)
        key = _key(payload)
        cur = self.db.execute(
            "INSERT OR IGNORE INTO review_queue(group_peer,message_id,sender_peer,purchase_intent_score,payload_json) VALUES(?,?,?,?,?)",
            (*key, payload["purchase_intent_score"], json.dumps(payload, ensure_ascii=False)),
        )
        return cur.rowcount == 1

    def enqueue_many(self, candidates: Iterable[dict[str, Any]]) -> int:
        return sum(1 for candidate in candidates if self.enqueue(candidate))

    def pending(self) -> list[dict[str, Any]]:
        rows = self.db.execute("SELECT * FROM review_queue WHERE status='pending' ORDER BY purchase_intent_score DESC, created_at").fetchall()
        return [dict(row) for row in rows]

    def _claim(self, *, threshold: float = SCORE_THRESHOLD) -> dict[str, Any] | None:
        self.db.execute("BEGIN IMMEDIATE")
        try:
            row = self.db.execute(
                "SELECT * FROM review_queue q WHERE status='pending' AND purchase_intent_score > ? "
                "AND (last_error NOT GLOB 'invalid_verdict:*' OR "
                "julianday(updated_at) <= julianday('now', ?)) "
                "AND NOT EXISTS (SELECT 1 FROM review_queue WHERE status='running') "
                + self.scope + " ORDER BY purchase_intent_score DESC, created_at LIMIT 1",
                (threshold, f"-{INVALID_VERDICT_RETRY_SECONDS} seconds", *self.params),
            ).fetchone()
            if row is None:
                self.db.execute("COMMIT")
                return None
            self.db.execute(
                "UPDATE review_queue SET status='running', attempts=attempts+1, updated_at=? WHERE group_peer=? AND message_id=? AND sender_peer=?",
                (_now(), row["group_peer"], row["message_id"], row["sender_peer"]),
            )
            self.db.execute("COMMIT")
            return dict(row)
        except BaseException:
            self.db.execute("ROLLBACK")
            raise

    def _defer(self, row: dict[str, Any], error: str) -> None:
        self.db.execute(
            "UPDATE review_queue SET status='pending', last_error=?, updated_at=? WHERE group_peer=? AND message_id=? AND sender_peer=?",
            (error[:500], _now(), row["group_peer"], row["message_id"], row["sender_peer"]),
        )

    def _complete(self, row: dict[str, Any], verdict: dict[str, Any], reviewer: str,
                  *, notify_live: bool) -> None:
        key = _key(row)
        self.db.execute("BEGIN IMMEDIATE")
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO llm_reviews(group_peer,message_id,sender_peer,purchase_intent_score,decision,reason,evidence,reviewer,ccmax_fit) VALUES(?,?,?,?,?,?,?,?,?)",
                (*key, verdict["purchase_intent_score"], verdict["decision"], verdict["reason"],
                 verdict["evidence"], reviewer, verdict["ccmax_fit"]),
            )
            self.db.execute(
                "UPDATE review_queue SET status='completed', last_error='', updated_at=? WHERE group_peer=? AND message_id=? AND sender_peer=?",
                (_now(), *key),
            )
            # Record only live completions so an upgrade cannot replay historical results.
            if notify_live and verdict["decision"] == "lead":
                self.db.execute("INSERT OR IGNORE INTO live_review_notifications VALUES(?,?,?)", key)

    def run_once(self, adapter: DSHSessionAdapter, *, threshold: float = SCORE_THRESHOLD,
                 notify_live: bool = False) -> dict[str, Any]:
        with self._db_lock:
            row = self._claim(threshold=threshold)
            if row is None:
                return {"status": "idle"}
            if not bool(getattr(adapter, "available", False)):
                self._defer(row, "dsh_unverified: DSH 接口未验证")
                return {"status": "unavailable", "key": _key(row), "pending": True}
            candidate = json.loads(row["payload_json"])
            try:
                raw = adapter.review(candidate)
                verdict = validate_verdict(raw, candidate["text"], row["purchase_intent_score"])
            except DSHUnavailable as exc:
                self._defer(row, f"dsh_unavailable: {exc}")
                return {"status": "unavailable", "key": _key(row), "pending": True}
            except ReviewValidationError as exc:
                self._defer(row, f"invalid_verdict: {exc}")
                return {"status": "invalid_verdict", "key": _key(row), "pending": True}
            except Exception as exc:  # adapter failures must be recoverable
                self._defer(row, f"adapter_error: {type(exc).__name__}")
                return {"status": "deferred", "key": _key(row), "pending": True}
            self._complete(row, verdict, str(getattr(adapter, "name", "dsh")), notify_live=notify_live)
            return {"status": "completed", "key": _key(row), "decision": verdict["decision"]}

    def run(self, adapter: DSHSessionAdapter, limit: int | None = None, *,
            threshold: float = SCORE_THRESHOLD, notify_live: bool = False) -> list[dict[str, Any]]:
        results = []
        while limit is None or len(results) < limit:
            result = self.run_once(adapter, threshold=threshold, notify_live=notify_live)
            if result["status"] == "idle":
                break
            results.append(result)
            if result["status"] in {"unavailable", "deferred"}:
                break
        return results

    def status(self, *, threshold: float = SCORE_THRESHOLD) -> dict[str, int]:
        rows = self.db.execute(
            "SELECT CASE WHEN last_error='expired_7d' THEN 'expired' ELSE status END AS state, COUNT(*) AS n FROM review_queue "
            "WHERE (status <> 'pending' OR purchase_intent_score > ?)" + self.scope + " GROUP BY state",
            (threshold, *self.params),
        ).fetchall()
        result = {"pending": 0, "running": 0, "completed": 0}
        result.update({row["state"]: row["n"] for row in rows})
        return result

    def target_report(self) -> dict[str, list[dict[str, Any]]]:
        """Report leads separately from uncertain targets; only fit=yes is a lead."""
        rows = self.db.execute("""SELECT r.group_peer,r.message_id,r.sender_peer,m.sender,m.text,q.payload_json,
                r.purchase_intent_score,r.decision,r.ccmax_fit,r.reason,r.evidence
            FROM llm_reviews r JOIN review_queue q
              ON q.group_peer=r.group_peer AND q.message_id=r.message_id
             AND q.sender_peer=r.sender_peer AND q.status='completed'
            LEFT JOIN messages m ON m.group_peer=r.group_peer AND m.message_id=r.message_id
             AND m.sender_peer IS r.sender_peer
            WHERE r.decision IN ('lead','uncertain')
            ORDER BY r.purchase_intent_score DESC,r.reviewed_at DESC""").fetchall()
        report: dict[str, list[dict[str, Any]]] = {"lead": [], "uncertain": []}
        for row in rows:
            item = dict(row)
            payload = json.loads(item.pop("payload_json") or "{}")
            item["sender"] = item.get("sender") or payload.get("sender", "")
            item["text"] = item.get("text") or payload.get("text", "")
            if item["decision"] == "lead" and item["ccmax_fit"] == "yes":
                item["target_status"] = "lead"
                item["report_rule"] = "可列入 lead 汇报"
                report["lead"].append(item)
            else:
                item["target_status"] = "uncertain"
                if item["decision"] == "lead":
                    item["reason"] = f"CCMax 适配度未确认，按待核实处理：{item['reason']}"[:1000]
                item["report_rule"] = "仅列待核实，不进入 lead 推送"
                report["uncertain"].append(item)
        return report


def default_adapter() -> DSHSessionAdapter:
    return UnavailableDSHAdapter()
