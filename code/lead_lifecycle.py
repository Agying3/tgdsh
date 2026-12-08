"""Durable per-sender lead snapshots and retention for the gotd runtime.

The active message tables remain the processing queue. This module stores only
small, source-backed snapshots needed for later lookup after raw messages expire.
"""
from __future__ import annotations

import json
import math
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from telegram_store import strip_credentials

DEFAULT_RETENTION_DAYS = 7
DEFAULT_OBSERVATION_DAYS = 7
MAX_EVIDENCE_PER_SENDER = 50

SCHEMA = """
CREATE TABLE IF NOT EXISTS lead_profiles (
    profile_key TEXT PRIMARY KEY,
    sender_peer TEXT,
    status TEXT NOT NULL CHECK(status IN ('confirmed','uncertain')),
    sender TEXT NOT NULL DEFAULT '',
    group_peer TEXT NOT NULL,
    group_name TEXT NOT NULL DEFAULT '',
    message_id TEXT NOT NULL,
    source_time TEXT,
    purchase_intent_score REAL NOT NULL,
    product TEXT NOT NULL DEFAULT '',
    ccmax_fit TEXT NOT NULL DEFAULT 'unclear',
    decision TEXT NOT NULL,
    rule_revision INTEGER NOT NULL DEFAULT 0,
    reason TEXT NOT NULL,
    evidence TEXT NOT NULL,
    excerpt TEXT NOT NULL,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    observation_expires_at TEXT,
    reported_at TEXT,
    evidence_count INTEGER NOT NULL DEFAULT 1,
    source_expired INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_lead_profiles_status
    ON lead_profiles(status, observation_expires_at, last_seen_at);
CREATE TABLE IF NOT EXISTS lead_evidence (
    profile_key TEXT NOT NULL,
    group_peer TEXT NOT NULL,
    message_id TEXT NOT NULL,
    sender_peer TEXT NOT NULL,
    source_time TEXT,
    status TEXT NOT NULL,
    score REAL NOT NULL,
    product TEXT NOT NULL DEFAULT '',
    fit TEXT NOT NULL DEFAULT 'unclear',
    rule_revision INTEGER NOT NULL DEFAULT 0,
    reason TEXT NOT NULL,
    evidence TEXT NOT NULL,
    excerpt TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    PRIMARY KEY(group_peer,message_id,sender_peer)
);
CREATE INDEX IF NOT EXISTS idx_lead_evidence_profile
    ON lead_evidence(profile_key, source_time DESC, recorded_at DESC);
CREATE TABLE IF NOT EXISTS lead_evidence_seen (
    profile_key TEXT NOT NULL, group_peer TEXT NOT NULL, message_id TEXT NOT NULL, sender_peer TEXT NOT NULL,
    PRIMARY KEY(profile_key,group_peer,message_id,sender_peer)
);
CREATE TABLE IF NOT EXISTS lead_report_receipts (sender_peer TEXT PRIMARY KEY, reported_at TEXT NOT NULL);
"""


def _now(value: datetime | str | None = None) -> datetime:
    if value is None:
        return datetime.now(timezone.utc)
    if isinstance(value, datetime):
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)
    text = str(value).strip()
    if not text:
        return datetime.now(timezone.utc)
    try:
        number = float(text)
        if math.isfinite(number) and number > 0:
            if number > 100_000_000_000:
                number /= 1000
            return datetime.fromtimestamp(number, timezone.utc)
    except (ValueError, OverflowError, OSError):
        pass
    normalized = text.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
            try:
                parsed = datetime.strptime(text, fmt)
                break
            except ValueError:
                continue
        else:
            return datetime.now(timezone.utc)
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)


def _stamp(value: datetime | str | None = None) -> str:
    return _now(value).isoformat(timespec="seconds")


def _answers(raw: str | None) -> dict[str, Any]:
    try:
        value = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _choice(answers: dict[str, Any], key: str) -> str:
    value = answers.get(key)
    return str(value.get("choice") or "").strip().casefold() if isinstance(value, dict) else ""


def _score(answers: dict[str, Any], fallback: Any) -> float | None:
    value = answers.get("purchase_intent_score")
    if isinstance(value, dict):
        value = value.get("noul")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        value = fallback
    try:
        value = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return value if math.isfinite(value) else None


def _product(answers: dict[str, Any]) -> str:
    value = answers.get("product_need")
    return str(value.get("choice") or "").strip() if isinstance(value, dict) else ""


class LeadLifecycle:
    """Store source-backed lead summaries independently from expiring raw rows."""

    def __init__(self, database: str | Path, *, threshold: float = 0.50,
                 observation_days: int = DEFAULT_OBSERVATION_DAYS,
                 retention_days: int = DEFAULT_RETENTION_DAYS):
        if not math.isfinite(float(threshold)) or not 0 <= float(threshold) < 1:
            raise ValueError("threshold must be finite and in [0,1)")
        if int(observation_days) < 1 or int(retention_days) < 1:
            raise ValueError("retention and observation days must be positive")
        self.database = str(database)
        self.threshold = float(threshold)
        self.observation_days = int(observation_days)
        self.retention_days = int(retention_days)
        self.db = sqlite3.connect(self.database, timeout=10)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA busy_timeout=10000")
        self.db.executescript(SCHEMA)
        profile_columns = {row["name"] for row in self.db.execute("PRAGMA table_info(lead_profiles)")}
        if "rule_revision" not in profile_columns:
            self.db.execute("ALTER TABLE lead_profiles ADD COLUMN rule_revision INTEGER NOT NULL DEFAULT 0")
        if "source_expired" not in profile_columns:
            self.db.execute("ALTER TABLE lead_profiles ADD COLUMN source_expired INTEGER NOT NULL DEFAULT 0")
        evidence_columns = {row["name"] for row in self.db.execute("PRAGMA table_info(lead_evidence)")}
        if "rule_revision" not in evidence_columns:
            self.db.execute("ALTER TABLE lead_evidence ADD COLUMN rule_revision INTEGER NOT NULL DEFAULT 0")
        evidence_pk = [row["name"] for row in sorted(self.db.execute("PRAGMA table_info(lead_evidence)"), key=lambda row: row["pk"]) if row["pk"]]
        if evidence_pk != ["profile_key", "group_peer", "message_id", "sender_peer"]:
            self.db.executescript("""
                ALTER TABLE lead_evidence RENAME TO lead_evidence_legacy;
                CREATE TABLE lead_evidence (profile_key TEXT NOT NULL,group_peer TEXT NOT NULL,message_id TEXT NOT NULL,
                    sender_peer TEXT NOT NULL,source_time TEXT,status TEXT NOT NULL,score REAL NOT NULL,product TEXT NOT NULL DEFAULT '',
                    fit TEXT NOT NULL DEFAULT 'unclear',rule_revision INTEGER NOT NULL DEFAULT 0,reason TEXT NOT NULL,
                    evidence TEXT NOT NULL,excerpt TEXT NOT NULL,recorded_at TEXT NOT NULL,
                    PRIMARY KEY(profile_key,group_peer,message_id,sender_peer));
                INSERT OR IGNORE INTO lead_evidence SELECT profile_key,group_peer,message_id,sender_peer,source_time,status,score,
                    product,fit,rule_revision,reason,evidence,excerpt,recorded_at FROM lead_evidence_legacy;
                DROP TABLE lead_evidence_legacy;
                CREATE INDEX IF NOT EXISTS idx_lead_evidence_profile ON lead_evidence(profile_key,source_time DESC,recorded_at DESC);
            """)
        for profile in self.db.execute("SELECT profile_key,sender_peer,rule_revision,reported_at FROM lead_profiles").fetchall():
            old_key = str(profile["profile_key"])
            revision = int(profile["rule_revision"] or 0)
            if old_key.startswith("sender:") and old_key.count(":") == 1:
                new_key = f"{old_key}:r{revision}"
                self.db.execute("UPDATE lead_profiles SET profile_key=? WHERE profile_key=?", (new_key, old_key))
                self.db.execute("UPDATE lead_evidence SET profile_key=? WHERE profile_key=?", (new_key, old_key))
            if profile["reported_at"] and profile["sender_peer"]:
                self.db.execute("INSERT OR IGNORE INTO lead_report_receipts(sender_peer,reported_at) VALUES(?,?)",
                                (profile["sender_peer"], profile["reported_at"]))
        self.db.execute("""INSERT OR IGNORE INTO lead_evidence_seen(profile_key,group_peer,message_id,sender_peer)
            SELECT profile_key,group_peer,message_id,sender_peer FROM lead_evidence""")
        self.db.commit()

    def close(self) -> None:
        self.db.close()

    def __enter__(self) -> "LeadLifecycle":
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    @staticmethod
    def _profile_key(sender_peer: str, group_peer: str, message_id: str, rule_revision: int = 0) -> str:
        peer = str(sender_peer or "")
        if peer.isdecimal():
            return f"sender:{peer}:r{rule_revision}"
        # {意图：身份缺失时按消息留在人工待确认，不能跨消息误合并或自动确认为客户。}
        return f"message:{group_peer}:{message_id}:{peer or 'unknown'}:r{rule_revision}"

    @staticmethod
    def _qualifies(row: sqlite3.Row, answers: dict[str, Any], threshold: float) -> tuple[str, str, float, int] | None:
        score = _score(answers, row["purchase_intent_score"])
        if score is None or score <= threshold:
            return None
        fit = str(row["ccmax_fit"] or "unclear").strip().casefold()
        evidence = str(row["evidence"] or "").strip()
        text = str(row["text"] or "")
        revision = answers.get("_operator_rule_revision", 0)
        if isinstance(revision, bool) or not isinstance(revision, int) or revision < 0:
            return None
        status = "confirmed" if (
            str(row["decision"] or "").casefold() == "lead"
            and fit == "yes"
            and (revision > 0 or (
                _choice(answers, "lead_type") == "buyer"
                and _choice(answers, "buyer_signal") == "explicit"
                and _choice(answers, "fit") == "compatible"
            ))
            and evidence
            and evidence in text
        ) else "uncertain"
        if str(row["decision"] or "").casefold() == "not_lead":
            return None
        # Keep even uncertain long-term facts strictly source-backed.
        if not evidence or evidence not in text:
            return None
        return status, _product(answers), score, revision

    def sync_completed(self, *, now: datetime | str | None = None) -> dict[str, int]:
        """Copy newly completed source-backed reviews into durable lifecycle rows.

        Confirmed identities never downgrade to uncertain. Newer qualifying
        evidence refreshes the profile while preserving its first-report receipt.
        """
        stamp = _stamp(now)
        rows = self.db.execute("""SELECT q.group_peer,q.message_id,q.sender_peer,q.payload_json,
                    q.purchase_intent_score,r.decision,r.ccmax_fit,r.reason,r.evidence,r.reviewed_at,
                    m.sender,m.text,m.message_time,g.group_name,j.answers_json
            FROM review_queue q
            JOIN llm_reviews r ON r.group_peer=q.group_peer AND r.message_id=q.message_id
                AND r.sender_peer=q.sender_peer
            LEFT JOIN messages m ON m.group_peer=q.group_peer AND m.message_id=q.message_id
                AND m.sender_peer IS q.sender_peer
            LEFT JOIN groups g ON g.group_peer=q.group_peer
            LEFT JOIN jev_results j ON j.group_peer=q.group_peer AND j.message_id=q.message_id
                AND j.sender_peer=q.sender_peer
            WHERE q.status='completed'
            ORDER BY r.reviewed_at,q.group_peer,q.message_id,q.sender_peer""").fetchall()
        confirmed = uncertain = ignored = 0
        with self.db:
            for row in rows:
                answers = _answers(row["answers_json"])
                verdict = self._qualifies(row, answers, self.threshold)
                if verdict is None:
                    ignored += 1
                    continue
                observed_status, product, score, rule_revision = verdict
                status = observed_status
                sender_peer = str(row["sender_peer"] or "")
                group_peer, message_id = str(row["group_peer"]), str(row["message_id"])
                profile_key = self._profile_key(sender_peer, group_peer, message_id, rule_revision)
                source_time = _stamp(row["message_time"] or row["reviewed_at"] or now)
                seen_at = _stamp(row["reviewed_at"] or now)
                expires = _stamp(_now(row["message_time"] or row["reviewed_at"] or now)
                                 + timedelta(days=self.observation_days)) if status == "uncertain" else None
                text = strip_credentials(row["text"] or "")
                evidence = strip_credentials(row["evidence"] or "")[:240]
                reason = strip_credentials(row["reason"] or "")[:500]
                sender = strip_credentials(row["sender"] or "")[:120]
                group_name = strip_credentials(row["group_name"] or "")[:160]
                existing = self.db.execute("SELECT * FROM lead_profiles WHERE profile_key=?", (profile_key,)).fetchone()
                # {意图：后续弱证据可以更新观察时间，但不能抹掉已有确认结论。}
                if existing and existing["status"] == "confirmed":
                    status = "confirmed"
                latest_is_newer = not existing or (source_time, int(message_id) if message_id.isdecimal() else -1) > (
                    existing["source_time"] or "", int(existing["message_id"]) if str(existing["message_id"]).isdecimal() else -1)
                promote_confirmation = bool(existing and existing["status"] == "uncertain"
                                            and observed_status == "confirmed")
                use_incoming_snapshot = latest_is_newer or promote_confirmation
                seen = self.db.execute("INSERT OR IGNORE INTO lead_evidence_seen(profile_key,group_peer,message_id,sender_peer) VALUES(?,?,?,?)",
                                       (profile_key, group_peer, message_id, sender_peer))
                if not seen.rowcount:
                    continue
                self.db.execute("""INSERT OR IGNORE INTO lead_evidence
                    (profile_key,group_peer,message_id,sender_peer,source_time,status,score,product,fit,rule_revision,
                     reason,evidence,excerpt,recorded_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (profile_key, group_peer, message_id, sender_peer, source_time, observed_status, score,
                     product, str(row["ccmax_fit"] or "unclear"), rule_revision, reason, evidence, text[:280], seen_at))
                prior_count = int(existing["evidence_count"] or 0) if existing else 0
                if not existing:
                    self.db.execute("""INSERT INTO lead_profiles
                        (profile_key,sender_peer,status,sender,group_peer,group_name,message_id,source_time,
                         purchase_intent_score,product,ccmax_fit,decision,rule_revision,reason,evidence,excerpt,first_seen_at,
                         last_seen_at,observation_expires_at,reported_at,evidence_count,updated_at)
                        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (profile_key, sender_peer or None, status, sender, group_peer, group_name, message_id,
                         source_time, score, product, str(row["ccmax_fit"] or "unclear"), str(row["decision"]),
                         rule_revision, reason, evidence, text[:280], source_time, source_time, expires, None, 1, stamp))
                elif existing["status"] == "confirmed" and observed_status != "confirmed":
                    # An ambiguous later observation extends the known activity
                    # window but cannot replace or weaken the confirmed snapshot.
                    self.db.execute("UPDATE lead_profiles SET last_seen_at=?,evidence_count=?,updated_at=? WHERE profile_key=?",
                                    (max(existing["last_seen_at"], source_time), prior_count + 1, stamp, profile_key))
                else:
                    values = (status, sender or existing["sender"], source_time if use_incoming_snapshot else existing["source_time"],
                              group_peer if use_incoming_snapshot else existing["group_peer"],
                              group_name if use_incoming_snapshot else existing["group_name"],
                              message_id if use_incoming_snapshot else existing["message_id"],
                              score if use_incoming_snapshot else existing["purchase_intent_score"],
                              product if use_incoming_snapshot else existing["product"],
                              str(row["ccmax_fit"] or "unclear") if use_incoming_snapshot else existing["ccmax_fit"],
                              str(row["decision"]) if use_incoming_snapshot else existing["decision"],
                              rule_revision if use_incoming_snapshot else existing["rule_revision"],
                              reason if use_incoming_snapshot else existing["reason"], evidence if use_incoming_snapshot else existing["evidence"],
                              text[:280] if use_incoming_snapshot else existing["excerpt"],
                              max(existing["last_seen_at"], source_time),
                              (expires if use_incoming_snapshot else existing["observation_expires_at"]) if status == "uncertain" else None,
                              existing["reported_at"], prior_count + 1, (0 if use_incoming_snapshot else existing["source_expired"]), stamp, profile_key)
                    self.db.execute("""UPDATE lead_profiles SET status=?,sender=?,source_time=?,group_peer=?,group_name=?,
                        message_id=?,purchase_intent_score=?,product=?,ccmax_fit=?,decision=?,rule_revision=?,reason=?,evidence=?,excerpt=?,
                        last_seen_at=?,observation_expires_at=?,reported_at=?,evidence_count=?,source_expired=?,updated_at=?
                        WHERE profile_key=?""", values)
                if status == "confirmed":
                    confirmed += int(not existing or existing["status"] != "confirmed")
                else:
                    uncertain += int(not existing or existing["status"] != "uncertain")
                # Bound retained evidence while preserving the newest source facts.
                evidence_rows = self.db.execute("SELECT group_peer,message_id,sender_peer FROM lead_evidence WHERE profile_key=? ORDER BY source_time DESC,recorded_at DESC LIMIT -1 OFFSET ?",
                                                (profile_key, MAX_EVIDENCE_PER_SENDER)).fetchall()
                self.db.executemany("DELETE FROM lead_evidence WHERE group_peer=? AND message_id=? AND sender_peer=?",
                                    [(e["group_peer"], e["message_id"], e["sender_peer"]) for e in evidence_rows])
        return {"confirmed": confirmed, "uncertain": uncertain, "ignored": ignored}

    def reportable(self, limit: int = 8, *, only_new: bool = True,
                   rule_revision: int | None = 0) -> list[dict[str, Any]]:
        if int(limit) < 1:
            return []
        query = "SELECT * FROM lead_profiles WHERE status='confirmed'"
        if only_new:
            query += " AND reported_at IS NULL AND NOT EXISTS ("
            query += "SELECT 1 FROM lead_report_receipts x WHERE x.sender_peer=lead_profiles.sender_peer)"
        params: list[Any] = []
        if rule_revision is not None:
            query += " AND rule_revision=?"
            params.append(int(rule_revision))
        query += " ORDER BY source_time DESC,profile_key LIMIT ?"
        params.append(int(limit))
        rows = self.db.execute(query, params).fetchall()
        return [self._render_row(row) for row in rows]

    def confirmed(self, limit: int = 200, *, rule_revision: int | None = 0) -> list[dict[str, Any]]:
        query = "SELECT * FROM lead_profiles WHERE status='confirmed'"
        params: list[Any] = []
        if rule_revision is not None:
            query += " AND rule_revision=?"
            params.append(int(rule_revision))
        query += " ORDER BY source_time DESC,profile_key LIMIT ?"
        params.append(max(0, int(limit)))
        rows = self.db.execute(query, params).fetchall()
        return [self._render_row(row) for row in rows]

    @staticmethod
    def _render_row(row: sqlite3.Row) -> dict[str, Any]:
        return {"profile_key": row["profile_key"], "sender_peer": row["sender_peer"] or "",
                "sender": row["sender"], "group_peer": row["group_peer"], "group_name": row["group_name"],
                "message_id": row["message_id"], "message_time": row["source_time"], "source_time": row["source_time"],
                "text": row["excerpt"], "mentions_json": "[]", "decision": row["decision"],
                "rule_revision": row["rule_revision"],
                "ccmax_fit": row["ccmax_fit"], "purchase_intent_score": row["purchase_intent_score"],
                "product": row["product"], "reason": row["reason"], "evidence": row["evidence"],
                "reported_at": row["reported_at"], "evidence_count": row["evidence_count"],
                "source_expired": bool(row["source_expired"])}

    def mark_reported(self, sender_peers: list[str] | tuple[str, ...], *, now: datetime | str | None = None) -> int:
        stamp = _stamp(now)
        peers = sorted({str(peer) for peer in sender_peers if str(peer).isdecimal()})
        with self.db:
            result = 0
            for peer in peers:
                result += self.db.execute("INSERT OR IGNORE INTO lead_report_receipts(sender_peer,reported_at) VALUES(?,?)",
                                          (peer, stamp)).rowcount
                self.db.execute("UPDATE lead_profiles SET reported_at=COALESCE(reported_at,?),updated_at=?"
                                " WHERE sender_peer=? AND status='confirmed'", (stamp, stamp, peer))
            return result

    def pending_confirmations(self, *, now: datetime | str | None = None,
                              include_expired: bool = True, limit: int | None = None,
                              rule_revision: int | None = 0) -> list[dict[str, Any]]:
        stamp = _stamp(now)
        query = "SELECT * FROM lead_profiles WHERE status='uncertain'"
        params: list[Any] = []
        if rule_revision is not None:
            query += " AND rule_revision=?"
            params.append(int(rule_revision))
        if not include_expired:
            query += " AND observation_expires_at > ?"
            params.append(stamp)
        query += " ORDER BY last_seen_at DESC,profile_key"
        if limit is not None:
            query += " LIMIT ?"
            params.append(max(0, int(limit)))
        rows = self.db.execute(query, params).fetchall()
        return [{**self._render_row(row), "observation_expires_at": row["observation_expires_at"],
                 "observation_expired": bool(row["observation_expires_at"] and row["observation_expires_at"] <= stamp)}
                for row in rows]

    def observed_sender_context(self, sender_peer: str, group_peer: str, message_id: str,
                                limit: int = 20) -> list[dict[str, str]]:
        """Return only this known sender's messages from the requested group."""
        peer = str(sender_peer or "")
        if not peer.isdecimal() or not str(group_peer).strip() or not str(message_id).isdigit():
            return []
        rows = self.db.execute("""SELECT message_id,message_time,text FROM messages
            WHERE sender_peer=? AND group_peer=? AND message_id<>?
                AND text IS NOT NULL AND text<>''
            ORDER BY collected_at DESC,CAST(message_id AS INTEGER) DESC LIMIT ?""",
            (peer, str(group_peer), str(message_id), min(20, max(0, int(limit))))).fetchall()
        return [{"message_id": str(r["message_id"]), "time": str(r["message_time"] or ""),
                 "text": strip_credentials(r["text"])} for r in rows]

    def purge_expired(self, *, now: datetime | str | None = None, retention_days: int | None = None) -> dict[str, int]:
        """Purge terminal raw messages; pending queue items and group cursors survive."""
        days = self.retention_days if retention_days is None else int(retention_days)
        if days < 1:
            raise ValueError("retention_days must be positive")
        cutoff = _stamp(_now(now) - timedelta(days=days))
        with self.db:
            expired = self.db.execute("""SELECT m.group_peer,m.message_id,m.sender_peer
                    ,m.text
                FROM messages m WHERE datetime(m.collected_at) < datetime(?) AND m.processed=1
                AND NOT EXISTS (SELECT 1 FROM review_queue q WHERE q.group_peer=m.group_peer
                    AND q.message_id=m.message_id AND q.sender_peer=m.sender_peer
                    AND q.status IN ('pending','running'))""", (cutoff,)).fetchall()
            deleted = 0
            expired_keys: set[tuple[str, str, str]] = set()
            expired_texts: set[str] = set()
            for row in expired:
                key = (row["group_peer"], row["message_id"], row["sender_peer"])
                raw_text = strip_credentials(row["text"] or "")
                expired_keys.add(key)
                if len(raw_text) >= 8:
                    expired_texts.add(raw_text)
                self.db.execute("DELETE FROM messages WHERE group_peer=? AND message_id=? AND sender_peer=?", key)
                deleted += self.db.execute("SELECT changes()").fetchone()[0]
                self.db.execute("UPDATE lead_profiles SET source_expired=1,excerpt='',updated_at=? WHERE group_peer=? AND message_id=? AND COALESCE(sender_peer,'')=COALESCE(?,'')",
                                (_stamp(now), *key))
                self.db.execute("UPDATE lead_evidence SET excerpt='' WHERE group_peer=? AND message_id=? AND sender_peer=?", key)
                if self._table_exists("observer_outbox"):
                    self.db.execute("UPDATE observer_outbox SET result_json='{}',recommended=0 WHERE group_peer=? AND message_id=? AND sender_peer=?", key)
                if self._table_exists("sender_posts"):
                    self.db.execute("DELETE FROM sender_posts WHERE group_peer=? AND message_id=? AND sender_peer=?", key)
            # Scrub each completed payload once, regardless of how many source
            # messages expired in this batch.
            if expired_keys or expired_texts:
                payload_rows = self.db.execute("SELECT group_peer,message_id,sender_peer,payload_json FROM review_queue WHERE status='completed'").fetchall()
                for copy in payload_rows:
                    copy_key = (copy["group_peer"], copy["message_id"], copy["sender_peer"])
                    payload = _answers(copy["payload_json"])
                    changed = False
                    if copy_key in expired_keys:
                        for field in ("text", "context", "context_before", "context_after", "mentions"):
                            if field in payload:
                                payload[field] = [] if isinstance(payload[field], list) else ""
                                changed = True
                        payload["source_expired"] = True
                        changed = True
                    if expired_texts:
                        for field in ("context", "context_before", "context_after"):
                            value = payload.get(field)
                            if isinstance(value, list):
                                cleaned = [item for item in value if not (isinstance(item, str) and any(raw in item for raw in expired_texts))]
                                if len(cleaned) != len(value):
                                    payload[field] = cleaned
                                    changed = True
                            elif isinstance(value, str):
                                cleaned = value
                                for raw in expired_texts:
                                    cleaned = cleaned.replace(raw, "")
                                if cleaned != value:
                                    payload[field] = cleaned
                                    changed = True
                    if changed:
                        self.db.execute("UPDATE review_queue SET payload_json=? WHERE group_peer=? AND message_id=? AND sender_peer=?",
                                        (json.dumps(payload, ensure_ascii=False), *copy_key))
            # Legacy prototype rows may not have a corresponding messages row.
            if self._table_exists("sender_posts"):
                old_posts = self.db.execute("SELECT group_peer,message_id,sender_peer,message_time FROM sender_posts").fetchall()
                keys = [(row["group_peer"], row["message_id"], row["sender_peer"])
                        for row in old_posts if row["message_time"] and _now(row["message_time"]) < _now(cutoff)]
                self.db.executemany("DELETE FROM sender_posts WHERE group_peer=? AND message_id=? AND sender_peer=?", keys)
                sender_deleted = len(keys)
            else:
                sender_deleted = 0
        return {"messages": deleted, "sender_posts": sender_deleted, "cutoff": cutoff}

    def _table_exists(self, name: str) -> bool:
        return self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None
