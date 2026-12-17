#!/usr/bin/env python3
"""SQLite index for public Telegram observation runs.

The database is an index and dedupe layer; raw collector JSONL remains the audit source.
"""
from __future__ import annotations

import json
import sqlite3
import jev_prefilter
import queue_prefilter
from contextlib import contextmanager
from pathlib import Path
from typing import Iterable, Iterator
import re

DEFAULT_DB = Path(__file__).with_name("telegram-observation.sqlite3")
STORE_SECRET_PATTERNS = (
    re.compile(r"(?i)\bsk-(?:ant|proj|live|test)-[A-Za-z0-9_-]{8,}"),
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/-]{12,}=?"),
    re.compile(r"(?i)\b(?:api[ _-]?key|access[ _-]?token|secret|password|token|key)\s*[:=]\s*[\"']?[^\s,;\"']{8,}"),
    re.compile(r"\b\d{6,12}:[A-Za-z0-9_-]{25,}\b"),
    re.compile(r"(?i)https?://[^/\s?#]+:[^@/\s]+@[^/\s?#]+[^\s]*"),
    re.compile(r"(?i)(?:[?&](?:key|token|secret|password|auth|signature)=)[^&#\s]+"),
)


def strip_credentials(value):
    text = str(value or "")
    for pattern in STORE_SECRET_PATTERNS:
        text = pattern.sub("[credential]", text)
    text = re.sub(r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}", "[email]", text, flags=re.I)
    text = re.sub(r"(?<!\d)(?:\+?86[- ]?)?1[3-9]\d{9}(?!\d)", "[phone]", text)
    text = re.sub(r"(?i)https?://(?:www\.)?t\.me/[A-Za-z0-9_+/-]+", "[telegram-url]", text)
    text = re.sub(r"(?i)tg://user\?id=\d+", "tg://user?id=[telegram-id]", text)
    text = re.sub(r"(?<!\w)@[A-Za-z][A-Za-z0-9_]{0,31}", "[telegram-handle]", text)
    return text


def sanitize_record(value):
    if isinstance(value, dict):
        return {key: sanitize_record(item) for key, item in value.items()}
    if isinstance(value, list):
        return [sanitize_record(item) for item in value]
    if isinstance(value, str):
        return strip_credentials(value)
    return value


def sanitize_json_blob(raw: str, fallback):
    try:
        value = json.loads(raw or "")
    except (json.JSONDecodeError, TypeError):
        return json.dumps(strip_credentials(raw), ensure_ascii=False)
    return json.dumps(sanitize_record(value), ensure_ascii=False)

JEV_USAGE_SCHEMA = """
CREATE TABLE IF NOT EXISTS jev_usage_requests (
    cache_key TEXT PRIMARY KEY,
    model TEXT NOT NULL,
    input_tokens INTEGER NOT NULL,
    output_tokens INTEGER NOT NULL,
    estimated_usd REAL NOT NULL,
    recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS jev_usage_sources (
    cache_key TEXT PRIMARY KEY, group_peer TEXT NOT NULL, lane TEXT NOT NULL
);
"""


def usage_tokens(usage):
    def number(field):
        try:
            value = int(usage.get(field) or 0) if isinstance(usage, dict) else 0
            return value if 0 <= value < 2**63 else 0
        except (TypeError, ValueError, OverflowError):
            return 0
    return number('input_tokens'), number('output_tokens')


def record_request(db, key, group, lane, model, inputs, outputs, usd=None):
    # @ADR-0006 一次联筛只归到发起请求的群。缓存命中不能覆盖原归属或补猜旧记录。
    if usd is None:
        usd = inputs * 0.042 / 1_000_000
    inserted = db.execute("""INSERT OR IGNORE INTO jev_usage_requests
        (cache_key,model,input_tokens,output_tokens,estimated_usd) VALUES(?,?,?,?,?)""",
        (key, strip_credentials(str(model)), int(inputs), int(outputs), float(usd))).rowcount
    if inserted and group:
        db.execute('INSERT INTO jev_usage_sources VALUES(?,?,?)', (key, group, lane))


# @ADR-0006：公开用户名只来自 Telegram 发送者元数据，和会送入模型的正文分开保存。
SENDER_SCHEMA = """CREATE TABLE IF NOT EXISTS telegram_sender_names (
    sender_peer TEXT PRIMARY KEY, username TEXT NOT NULL, observed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);"""


def public_username(value):
    name = str(value or "").strip().removeprefix("@")
    return name if re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_]{3,31}", name) else ""


SCHEMA = JEV_USAGE_SCHEMA + SENDER_SCHEMA + """
PRAGMA journal_mode=DELETE;
CREATE TABLE IF NOT EXISTS groups (
    group_peer TEXT PRIMARY KEY,
    handle TEXT,
    group_name TEXT,
    enabled INTEGER NOT NULL DEFAULT 1,
    last_success_at TEXT,
    last_message_id TEXT,
    last_message_time TEXT,
    last_message_count INTEGER NOT NULL DEFAULT 0,
    consecutive_failures INTEGER NOT NULL DEFAULT 0,
    last_status TEXT,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS messages (
    group_peer TEXT NOT NULL,
    message_id TEXT NOT NULL,
    sender_peer TEXT,
    sender TEXT,
    message_time TEXT,
    text TEXT NOT NULL,
    mentions_json TEXT NOT NULL DEFAULT '[]',
    context_json TEXT NOT NULL DEFAULT '[]',
    source_file TEXT,
    processed INTEGER NOT NULL DEFAULT 0,
    retry_count INTEGER NOT NULL DEFAULT 0,
    next_attempt_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    last_error TEXT NOT NULL DEFAULT '',
    dead_letter INTEGER NOT NULL DEFAULT 0,
    collected_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (group_peer, message_id, sender_peer)
);
CREATE INDEX IF NOT EXISTS idx_messages_time ON messages(message_time);
CREATE INDEX IF NOT EXISTS idx_messages_context ON messages(group_peer, CAST(message_id AS INTEGER));
CREATE INDEX IF NOT EXISTS idx_messages_sender ON messages(sender_peer);
CREATE TABLE IF NOT EXISTS scan_runs (
    run_id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    collector TEXT NOT NULL,
    status TEXT NOT NULL,
    groups_seen INTEGER NOT NULL DEFAULT 0,
    messages_seen INTEGER NOT NULL DEFAULT 0,
    fresh_messages INTEGER NOT NULL DEFAULT 0,
    details_json TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS observer_outbox (
    group_peer TEXT NOT NULL,
    message_id TEXT NOT NULL,
    sender_peer TEXT NOT NULL,
    result_json TEXT NOT NULL,
    recommended INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (group_peer, message_id, sender_peer)
);
CREATE TABLE IF NOT EXISTS sender_posts (
    group_peer TEXT NOT NULL,
    message_id TEXT NOT NULL,
    sender_peer TEXT NOT NULL,
    sender TEXT NOT NULL DEFAULT '',
    group_name TEXT,
    message_time TEXT,
    text TEXT NOT NULL,
    product TEXT,
    tier TEXT,
    relevance REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (group_peer, message_id, sender_peer)
);
CREATE INDEX IF NOT EXISTS idx_sender_posts_peer ON sender_posts(sender_peer, message_time);
CREATE TABLE IF NOT EXISTS sender_profiles (
    sender_peer TEXT PRIMARY KEY,
    display_names_json TEXT NOT NULL DEFAULT '[]',
    groups_json TEXT NOT NULL DEFAULT '[]',
    products_json TEXT NOT NULL DEFAULT '[]',
    first_seen_at TEXT,
    last_seen_at TEXT,
    procurement_posts INTEGER NOT NULL DEFAULT 0,
    priority_posts INTEGER NOT NULL DEFAULT 0,
    verification_posts INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS contacts (
    identity_key TEXT PRIMARY KEY,
    sender_peer TEXT,
    display_name TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'contacted',
    last_contacted_at TEXT,
    notes TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS jev_cache (
    cache_key TEXT PRIMARY KEY,
    model TEXT NOT NULL,
    answers_json TEXT NOT NULL,
    usage_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS jev_results (
    group_peer TEXT NOT NULL,
    message_id TEXT NOT NULL,
    sender_peer TEXT,
    model TEXT,
    answers_json TEXT NOT NULL,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    estimated_usd REAL NOT NULL DEFAULT 0,
    classified_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (group_peer, message_id, sender_peer)
);
"""


class TelegramStore:
    def __init__(self, path: str | Path = DEFAULT_DB):
        memory_db = str(path) == ":memory:"
        self.path = Path(path)
        if memory_db:
            self.conn = sqlite3.connect(":memory:")
        else:
            self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            fd = __import__("os").open(self.path, __import__("os").O_CREAT | __import__("os").O_RDWR, 0o600)
            __import__("os").fchmod(fd, 0o600)
            __import__("os").close(fd)
            previous_umask = __import__("os").umask(0o077)
            try:
                self.conn = sqlite3.connect(self.path)
            finally:
                __import__("os").umask(previous_umask)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=DELETE")
        self.conn.executescript(SCHEMA + jev_prefilter.SCHEMA)
        if not memory_db and self.path.exists():
            self.path.chmod(0o600)
        columns = {row["name"] for row in self.conn.execute("PRAGMA table_info(messages)")}
        if "processed" not in columns:
            self.conn.execute("ALTER TABLE messages ADD COLUMN processed INTEGER NOT NULL DEFAULT 0")
        if "retry_count" not in columns:
            self.conn.execute("ALTER TABLE messages ADD COLUMN retry_count INTEGER NOT NULL DEFAULT 0")
        if "next_attempt_at" not in columns:
            self.conn.execute("ALTER TABLE messages ADD COLUMN next_attempt_at TEXT NOT NULL DEFAULT '1970-01-01 00:00:00'")
        if "last_error" not in columns:
            self.conn.execute("ALTER TABLE messages ADD COLUMN last_error TEXT NOT NULL DEFAULT ''")
        if "dead_letter" not in columns:
            self.conn.execute("ALTER TABLE messages ADD COLUMN dead_letter INTEGER NOT NULL DEFAULT 0")
        self.conn.execute("UPDATE messages SET sender_peer='unknown:legacy:' || rowid WHERE sender_peer IS NULL")
        self.conn.execute("CREATE INDEX IF NOT EXISTS idx_messages_pending ON messages(group_peer, processed, message_id)")
        contact_columns = {row["name"] for row in self.conn.execute("PRAGMA table_info(contacts)")}
        if "identity_key" not in contact_columns:
            self.conn.execute("ALTER TABLE contacts ADD COLUMN identity_key TEXT")
        self.conn.execute("UPDATE contacts SET identity_key=COALESCE(NULLIF(sender_peer,''), 'legacy:' || rowid) WHERE identity_key IS NULL OR identity_key=''")
        self.conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_contacts_identity_key ON contacts(identity_key)")
        post_columns = {row["name"] for row in self.conn.execute("PRAGMA table_info(sender_posts)")}
        if "sender" not in post_columns:
            self.conn.execute("ALTER TABLE sender_posts ADD COLUMN sender TEXT NOT NULL DEFAULT ''")
        # 旧数据只在迁移时脱敏；每批重写整库会长时间阻塞实时采集和上游入队。
        self.conn.execute("CREATE TABLE IF NOT EXISTS store_migrations (name TEXT PRIMARY KEY)")
        if self.conn.execute("INSERT OR IGNORE INTO store_migrations VALUES('scrub_legacy_text_v1')").rowcount:
            self._scrub_legacy_text()
        self.conn.commit()

        queue_prefilter.install(self.conn, 'messages')

    def _scrub_legacy_text(self) -> None:
        for row in self.conn.execute("SELECT run_id,details_json FROM scan_runs").fetchall():
            self.conn.execute("UPDATE scan_runs SET details_json=? WHERE run_id=?", (sanitize_json_blob(row["details_json"], {}), row["run_id"]))
        for row in self.conn.execute("SELECT group_peer,message_id,sender_peer,sender,text,mentions_json,context_json,last_error FROM messages").fetchall():
            safe_mentions = sanitize_json_blob(row["mentions_json"], [])
            safe_context = sanitize_json_blob(row["context_json"], [])
            self.conn.execute("UPDATE messages SET sender=?,text=?,mentions_json=?,context_json=?,last_error=? WHERE group_peer=? AND message_id=? AND sender_peer=?", (strip_credentials(row["sender"]), strip_credentials(row["text"]), safe_mentions, safe_context, strip_credentials(row["last_error"]), row["group_peer"], row["message_id"], row["sender_peer"]))
        for row in self.conn.execute("SELECT group_peer,message_id,sender_peer,answers_json FROM jev_results").fetchall():
            safe_answers = sanitize_json_blob(row["answers_json"], {})
            self.conn.execute("UPDATE jev_results SET answers_json=? WHERE group_peer=? AND message_id=? AND COALESCE(sender_peer,'')=?", (safe_answers, row["group_peer"], row["message_id"], row["sender_peer"] or ""))
        for row in self.conn.execute("SELECT cache_key,answers_json FROM jev_cache").fetchall():
            safe_answers = sanitize_json_blob(row["answers_json"], {})
            self.conn.execute("UPDATE jev_cache SET answers_json=? WHERE cache_key=?", (safe_answers, row["cache_key"]))
        for row in self.conn.execute("SELECT group_peer,message_id,sender_peer,result_json FROM observer_outbox").fetchall():
            safe_result = json.dumps(sanitize_record(json.loads(row["result_json"] or "{}")), ensure_ascii=False)
            self.conn.execute("UPDATE observer_outbox SET result_json=? WHERE group_peer=? AND message_id=? AND sender_peer=?", (safe_result, row["group_peer"], row["message_id"], row["sender_peer"]))
        for row in self.conn.execute("SELECT group_peer,message_id,sender_peer,sender,group_name,text,product FROM sender_posts").fetchall():
            self.conn.execute("UPDATE sender_posts SET sender=?,group_name=?,text=?,product=? WHERE group_peer=? AND message_id=? AND sender_peer=?", (strip_credentials(row["sender"]), strip_credentials(row["group_name"]), strip_credentials(row["text"]), strip_credentials(row["product"]), row["group_peer"], row["message_id"], row["sender_peer"]))
        for row in self.conn.execute("SELECT sender_peer,display_names_json,groups_json,products_json FROM sender_profiles").fetchall():
            self.conn.execute("UPDATE sender_profiles SET display_names_json=?,groups_json=?,products_json=? WHERE sender_peer=?", (sanitize_json_blob(row["display_names_json"], []), sanitize_json_blob(row["groups_json"], []), sanitize_json_blob(row["products_json"], []), row["sender_peer"]))
        for row in self.conn.execute("SELECT identity_key,display_name,notes FROM contacts").fetchall():
            self.conn.execute("UPDATE contacts SET display_name=?,notes=? WHERE identity_key=?", (strip_credentials(row["display_name"]), strip_credentials(row["notes"]), row["identity_key"]))
        for row in self.conn.execute("SELECT cache_key,usage_json FROM jev_cache").fetchall():
            self.conn.execute("UPDATE jev_cache SET usage_json=? WHERE cache_key=?", (sanitize_json_blob(row["usage_json"], {}), row["cache_key"]))
        for row in self.conn.execute("SELECT cache_key,model FROM jev_usage_requests").fetchall():
            self.conn.execute("UPDATE jev_usage_requests SET model=? WHERE cache_key=?", (strip_credentials(row["model"]), row["cache_key"]))

    def close(self) -> None:
        self.conn.close()

    def upsert_group(self, group_peer: str, *, handle: str = "", group_name: str = "", status: str = "ok", message_count: int = 0, last_message_id: str = "", last_message_time: str = "", success: bool = True, now: str | None = None) -> None:
        now = now or __import__("datetime").datetime.now().astimezone().isoformat()
        row = self.conn.execute("SELECT consecutive_failures FROM groups WHERE group_peer=?", (str(group_peer),)).fetchone()
        failures = 0 if success else (int(row[0]) if row else 0) + 1
        self.conn.execute("""INSERT INTO groups(group_peer,handle,group_name,last_success_at,last_message_id,last_message_time,last_message_count,consecutive_failures,last_status,updated_at)
            VALUES(?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(group_peer) DO UPDATE SET handle=excluded.handle, group_name=excluded.group_name,
            last_success_at=CASE WHEN excluded.last_success_at!='' THEN excluded.last_success_at ELSE groups.last_success_at END,
            last_message_id=CASE WHEN excluded.last_message_id!='' THEN excluded.last_message_id ELSE groups.last_message_id END,
            last_message_time=CASE WHEN excluded.last_message_time!='' THEN excluded.last_message_time ELSE groups.last_message_time END,
            last_message_count=excluded.last_message_count, consecutive_failures=excluded.consecutive_failures,
            last_status=excluded.last_status, updated_at=excluded.updated_at""",
            (str(group_peer), handle, group_name, now if success else "", str(last_message_id), last_message_time, int(message_count), failures, status, now))
        self.conn.commit()

    def enqueue_observer_results(self, rows: Iterable[dict]) -> None:
        for row in rows:
            item = row.get("item", {})
            if row.get("error"):
                continue
            key = (str(item.get("group_peer", "")), str(item.get("message_id", "")), str(item.get("sender_peer") or ""))
            self.conn.execute("""INSERT INTO observer_outbox(group_peer,message_id,sender_peer,result_json,recommended)
                VALUES(?,?,?,?,?) ON CONFLICT(group_peer,message_id,sender_peer) DO UPDATE SET
                result_json=excluded.result_json,recommended=excluded.recommended""",
                (*key, json.dumps(sanitize_record(row), ensure_ascii=False), int(bool(row.get("review", {}).get("recommended")))))
        self.conn.commit()

    def import_legacy_observer_jsonl(self, results_path: str | Path, recommended_path: str | Path) -> int:
        imported = 0
        pending_recommendations = []
        for path, source_type in ((Path(results_path), "results"), (Path(recommended_path), "recommended")):
            if not path.exists():
                continue
            for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                try:
                    row = json.loads(line)
                    item = row.get("item", {})
                    if not item.get("group_peer") or not item.get("message_id"):
                        continue
                    key = (str(item["group_peer"]), str(item["message_id"]), str(item.get("sender_peer") or ""))
                    existing = self.conn.execute("SELECT 1 FROM observer_outbox WHERE group_peer=? AND message_id=? AND sender_peer=?", key).fetchone()
                    recommended = source_type == "recommended" or bool(row.get("review", {}).get("recommended", False))
                    if existing:
                        if source_type == "recommended":
                            pending_recommendations.append((key, row))
                        continue
                    if recommended:
                        row.setdefault("review", {})["recommended"] = True
                    sanitized = sanitize_record(row)
                    self.conn.execute("INSERT OR IGNORE INTO observer_outbox(group_peer,message_id,sender_peer,result_json,recommended) VALUES(?,?,?,?,?)", (*key, json.dumps(sanitized, ensure_ascii=False), int(recommended)))
                    imported += self.conn.execute("SELECT changes()").fetchone()[0]
                except (json.JSONDecodeError, TypeError, ValueError):
                    continue
        for key, row in pending_recommendations:
            row.setdefault("review", {})["recommended"] = True
            sanitized = sanitize_record(row)
            self.conn.execute("UPDATE observer_outbox SET result_json=?,recommended=1 WHERE group_peer=? AND message_id=? AND sender_peer=?", (json.dumps(sanitized, ensure_ascii=False), *key))
        self.conn.commit()
        return imported

    def export_observer_jsonl(self, results_path: str | Path, recommended_path: str | Path) -> None:
        self.import_legacy_observer_jsonl(results_path, recommended_path)
        rows = self.conn.execute("SELECT result_json,recommended FROM observer_outbox ORDER BY created_at,group_peer,CAST(message_id AS INTEGER)").fetchall()
        results = [row["result_json"] for row in rows]
        recommended = [row["result_json"] for row in rows if row["recommended"]]
        self._atomic_write_jsonl(Path(results_path), results)
        self._atomic_write_jsonl(Path(recommended_path), recommended)

    @staticmethod
    def _atomic_write_jsonl(path: Path, lines: list[str]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            try:
                path.chmod(0o600)
            except OSError:
                pass
        import tempfile
        fd, temp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
        temp = Path(temp_name)
        try:
            with __import__("os").fdopen(fd, "w", encoding="utf-8") as stream:
                __import__("os").fchmod(stream.fileno(), 0o600)
                for line in lines:
                    stream.write(line + "\n")
                stream.flush()
                __import__("os").fsync(stream.fileno())
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)

    def record_sender_posts(self, rows: Iterable[dict]) -> None:
        for row in rows:
            item = row.get("item", {})
            peer = str(item.get("sender_peer") or "")
            if not peer or row.get("error"):
                continue
            context = row.get("context_review", {})
            if not peer.isdigit():
                continue
            self.conn.execute("""INSERT OR REPLACE INTO sender_posts(group_peer,message_id,sender_peer,sender,group_name,message_time,text,product,tier,relevance)
                VALUES(?,?,?,?,?,?,?,?,?,?)""", (str(item.get("group_peer", "")), str(item.get("message_id", "")), peer, strip_credentials(item.get("sender", "")), strip_credentials(item.get("group_name", "")), item.get("time", ""), strip_credentials(item.get("text", "")), context.get("product_need", ""), row.get("review", {}).get("tier", "excluded"), float(context.get("relevance", 0) or 0)))
        self.conn.commit()

    def sender_aggregates(self) -> list[dict]:
        output = []
        peers = self.conn.execute("SELECT DISTINCT sender_peer FROM sender_posts")
        for peer_row in peers:
            peer = peer_row[0]
            rows = self.conn.execute("SELECT * FROM sender_posts WHERE sender_peer=? ORDER BY message_time, CAST(message_id AS INTEGER)", (peer,)).fetchall()
            if not rows:
                continue
            output.append({"sender_peer": peer, "sender": next((r["sender"] for r in reversed(rows) if r["sender"]), "unknown"), "display_names": sorted({r["sender"] for r in rows if r["sender"]}), "groups": sorted({r["group_peer"] for r in rows}), "products": sorted({r["product"] for r in rows if r["product"]}), "posts": [{"group_peer": r["group_peer"], "group_name": r["group_name"], "message_id": r["message_id"], "time": r["message_time"], "text": r["text"], "product": r["product"], "tier": r["tier"], "relevance": r["relevance"]} for r in rows], "priority_posts": sum(r["tier"] == "priority" for r in rows), "verification_posts": sum(r["tier"] == "verification" for r in rows), "max_relevance": max(float(r["relevance"] or 0) for r in rows)})
        return sorted(output, key=lambda x: (-x["priority_posts"], -x["verification_posts"], -x["max_relevance"], x["sender_peer"]))

    def record_sender_aggregates(self, aggregates: Iterable[dict]) -> None:
        now = __import__("datetime").datetime.now().astimezone().isoformat()
        for item in aggregates:
            peer = str(item.get("sender_peer") or "")
            if not peer:
                continue
            row = self.conn.execute("SELECT * FROM sender_profiles WHERE sender_peer=?", (peer,)).fetchone()
            names = set(json.loads(row["display_names_json"])) if row else set()
            groups = set(json.loads(row["groups_json"])) if row else set()
            products = set(json.loads(row["products_json"])) if row else set()
            if item.get("sender"):
                names.add(strip_credentials(item["sender"]))
            groups.update(strip_credentials(x) for x in item.get("groups", []) if x)
            products.update(strip_credentials(x) for x in item.get("products", []) if x)
            posts = item.get("posts", [])
            times = [p.get("time") for p in posts if p.get("time")]
            first = min([x for x in ([row["first_seen_at"]] if row else []) + times]) if times or row else now
            last = max([x for x in ([row["last_seen_at"]] if row else []) + times]) if times or row else now
            counts = self.conn.execute("SELECT SUM(tier IN ('priority','verification')) AS total,SUM(tier='priority') AS priority,SUM(tier='verification') AS verification,MIN(CASE WHEN tier IN ('priority','verification') THEN message_time END) AS first_seen,MAX(CASE WHEN tier IN ('priority','verification') THEN message_time END) AS last_seen FROM sender_posts WHERE sender_peer=?", (peer,)).fetchone()
            self.conn.execute("""INSERT INTO sender_profiles(sender_peer,display_names_json,groups_json,products_json,first_seen_at,last_seen_at,procurement_posts,priority_posts,verification_posts)
                VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(sender_peer) DO UPDATE SET display_names_json=excluded.display_names_json,
                groups_json=excluded.groups_json,products_json=excluded.products_json,first_seen_at=excluded.first_seen_at,last_seen_at=excluded.last_seen_at,
                procurement_posts=excluded.procurement_posts,priority_posts=excluded.priority_posts,verification_posts=excluded.verification_posts""",
                (peer, json.dumps(sorted(names), ensure_ascii=False), json.dumps(sorted(groups), ensure_ascii=False), json.dumps(sorted(products), ensure_ascii=False), counts["first_seen"] or first, counts["last_seen"] or last, int(counts["total"] or 0), int(counts["priority"] or 0), int(counts["verification"] or 0)))
        self.conn.commit()

    def seed_contacts(self, identities: Iterable[str]) -> int:
        count = 0
        for identity in identities:
            key = str(identity).strip()
            if not key:
                continue
            cur = self.conn.execute(
                "INSERT OR IGNORE INTO contacts(identity_key, sender_peer, display_name) VALUES(?,?,?)",
                (key, key if key.isdigit() else "", "" if key.isdigit() else key),
            )
            count += cur.rowcount
        self.conn.commit()
        return count

    def is_contacted(self, sender_peer: str, display_name: str = "") -> bool:
        for key in (str(sender_peer or '').strip(), str(display_name or '').strip()):
            row = key and self.conn.execute('SELECT status FROM contacts WHERE identity_key=?', (key,)).fetchone()
            if row:
                return row[0] == 'contacted'
        return False

    def dead_letter_count(self) -> int:
        return int(self.conn.execute("SELECT COUNT(*) FROM messages WHERE dead_letter=1 AND processed=0").fetchone()[0])

    def requeue_dead_letters(self) -> int:
        cur = self.conn.execute("UPDATE messages SET dead_letter=0,processed=0,retry_count=0,last_error='',next_attempt_at=CURRENT_TIMESTAMP WHERE dead_letter=1 AND processed=0")
        self.conn.commit()
        return cur.rowcount

    def pending_messages(self, group_peer: str, limit: int) -> list[dict]:
        rows = self.conn.execute("SELECT * FROM messages WHERE group_peer=? AND processed=0 AND dead_letter=0 AND next_attempt_at<=CURRENT_TIMESTAMP ORDER BY CAST(message_id AS INTEGER) LIMIT ?", (str(group_peer), int(limit))).fetchall()
        return [{"group_peer": row["group_peer"], "message_id": row["message_id"], "sender_peer": row["sender_peer"], "sender": row["sender"], "time": row["message_time"], "text": row["text"], "mentions": json.loads(row["mentions_json"]), "context": json.loads(row["context_json"]), "source_file": row["source_file"]} for row in rows]

    def pending_batch(self, limit: int, group_peers: Iterable[str] | None = None, *, screened=False) -> list[dict]:
        """Return one globally ordered, bounded batch across all monitored groups."""
        scope, params = queue_prefilter.downstream_scope(group_peers)
        where = "processed=0 AND dead_letter=0 AND next_attempt_at<=CURRENT_TIMESTAMP" + scope
        if screened:
            where += " AND local_screen=1"
        count = self.conn.execute(f"SELECT count(*) FROM (SELECT 1 FROM messages WHERE {where} LIMIT ?)",
                                  [*params, jev_prefilter.HIGH_WATER]).fetchone()[0]
        priority = jev_prefilter.priority_mode(self.conn, 'downstream', count)
        # 补读历史时按实际发送日隔离文案，与上游初筛使用相同的 UTC 日期。
        fields = "*, COALESCE(date(message_time,'unixepoch'),date(message_time),date(collected_at)) AS screen_day"
        rows = self.conn.execute(f"""SELECT {fields} FROM messages WHERE {where}
            ORDER BY collected_at, group_peer, CAST(message_id AS INTEGER) LIMIT ?""", [*params, int(limit)]).fetchall()
        if priority:
            recent = self.conn.execute(f"SELECT {fields} FROM messages WHERE {where} ORDER BY rowid DESC LIMIT ?",
                                       [*params, jev_prefilter.WINDOW]).fetchall()
            rows = jev_prefilter.prioritize(rows, recent, limit, lambda r: r['text'])
        return [{"group_peer": row["group_peer"], "message_id": row["message_id"],
                 "sender_peer": row["sender_peer"], "sender": row["sender"],
                 "time": row["message_time"], "text": row["text"], "screen_day": row["screen_day"],
                 "mentions": json.loads(row["mentions_json"]),
                 "context": json.loads(row["context_json"]),
                 "source_file": row["source_file"]} for row in rows]

    def pending_window_age(self) -> tuple[float, float, int] | None:
        """Return newest/oldest eligible queue age in seconds and count."""
        row = self.conn.execute("""SELECT
            MIN((julianday('now')-julianday(collected_at))*86400.0) AS newest_age,
            MAX((julianday('now')-julianday(collected_at))*86400.0) AS oldest_age,
            COUNT(*) AS count FROM messages
            WHERE processed=0 AND dead_letter=0 AND next_attempt_at<=CURRENT_TIMESTAMP""").fetchone()
        if not row or not row["count"]:
            return None
        return max(0.0, float(row["newest_age"] or 0)), max(0.0, float(row["oldest_age"] or 0)), int(row["count"])

    def mark_failed(self, keys: Iterable[tuple[str, str, str]], error: str, max_attempts: int = 5) -> int:
        count = 0
        for group_peer, message_id, sender_peer in keys:
            self.conn.execute("UPDATE messages SET retry_count=retry_count+1,last_error=?,dead_letter=CASE WHEN retry_count+1>=? THEN 1 ELSE 0 END,next_attempt_at=datetime('now', '+' || MIN(3600, (1 << MIN(retry_count, 10))) || ' seconds') WHERE group_peer=? AND message_id=? AND COALESCE(sender_peer,'')=? AND processed=0 AND dead_letter=0", (strip_credentials(str(error))[:1000], int(max_attempts), str(group_peer), str(message_id), str(sender_peer or "")))
            count += self.conn.execute("SELECT changes()").fetchone()[0]
        self.conn.commit()
        return count

    def mark_processed(self, keys: Iterable[tuple[str, str, str]], *, reused=False) -> int:
        count = 0
        for group_peer, message_id, sender_peer in keys:
            cur = self.conn.execute("UPDATE messages SET processed=1,local_screen=CASE WHEN ? THEN 3 ELSE local_screen END,retry_count=0,next_attempt_at=CURRENT_TIMESTAMP,last_error='',dead_letter=0 WHERE group_peer=? AND message_id=? AND COALESCE(sender_peer,'')=? AND processed=0", (reused, str(group_peer), str(message_id), str(sender_peer or "")))
            count += cur.rowcount
        self.conn.commit()
        return count

    def insert_messages(self, messages: Iterable[dict]) -> int:
        count = 0
        for m in messages:
            username = public_username(m.get("sender_username"))
            peer = str(m.get("sender_peer") or "")
            if peer.isdecimal() and username:
                self.conn.execute("""INSERT INTO telegram_sender_names(sender_peer,username) VALUES (?,?)
                    ON CONFLICT(sender_peer) DO UPDATE SET username=excluded.username,observed_at=CURRENT_TIMESTAMP
                    WHERE username<>excluded.username""", (peer, username))
            safe_text = strip_credentials(m.get("text", ""))
            safe_context = [strip_credentials(value) for value in m.get("context", [])]
            cur = self.conn.execute("""INSERT OR IGNORE INTO messages(group_peer,message_id,sender_peer,sender,message_time,text,mentions_json,context_json,source_file,processed)
                VALUES(?,?,?,?,?,?,?,?,?,?)""", (str(m.get("group_peer", "")), str(m.get("message_id", "")), str(m.get("sender_peer") or ""), strip_credentials(m.get("sender", "")), m.get("time", ""), safe_text, json.dumps(sanitize_record(m.get("mentions", [])), ensure_ascii=False), json.dumps(safe_context, ensure_ascii=False), m.get("source_file", ""), int(not str(safe_text).strip())))
            count += cur.rowcount
        self.conn.commit()
        return count

    def start_run(self, collector: str, started_at: str) -> int:
        cur = self.conn.execute("INSERT INTO scan_runs(started_at,collector,status) VALUES(?,?,?)", (started_at, collector, "running"))
        self.conn.commit()
        return int(cur.lastrowid)

    def finish_run(self, run_id: int, *, status: str, finished_at: str, groups_seen: int, messages_seen: int, fresh_messages: int, details: dict | None = None) -> None:
        self.conn.execute("UPDATE scan_runs SET finished_at=?,status=?,groups_seen=?,messages_seen=?,fresh_messages=?,details_json=? WHERE run_id=?", (finished_at, status, groups_seen, messages_seen, fresh_messages, json.dumps(sanitize_record(details or {}), ensure_ascii=False)[:12000], run_id))
        self.conn.commit()

    def health(self) -> list[dict]:
        return [dict(row) for row in self.conn.execute("SELECT * FROM groups ORDER BY group_peer")]

    def group_cursor(self, group_peer: str) -> int:
        row = self.conn.execute("SELECT last_message_id FROM groups WHERE group_peer=?", (str(group_peer),)).fetchone()
        try:
            return int(row[0]) if row and row[0] else 0
        except (TypeError, ValueError):
            return 0

    def get_jev_cache(self, cache_key: str) -> dict | None:
        row = self.conn.execute("SELECT model,answers_json,usage_json FROM jev_cache WHERE cache_key=?", (cache_key,)).fetchone()
        if not row:
            return None
        return {"model": row["model"], "answers": json.loads(row["answers_json"]), "usage": json.loads(row["usage_json"])}

    def put_jev_cache(self, cache_key: str, *, model: str, answers: dict, usage: dict) -> None:
        self.conn.execute("INSERT OR REPLACE INTO jev_cache(cache_key,model,answers_json,usage_json) VALUES(?,?,?,?)", (cache_key, model, json.dumps(answers, ensure_ascii=False), json.dumps(usage, ensure_ascii=False)))
        self.conn.commit()

    def record_jev_usage(self, *, cache_key: str, model: str, input_tokens: int, output_tokens: int, estimated_usd: float) -> None:
        self.conn.execute("INSERT INTO jev_usage_requests(cache_key,model,input_tokens,output_tokens,estimated_usd) VALUES(?,?,?,?,?) ON CONFLICT(cache_key) DO NOTHING", (str(cache_key), model, int(input_tokens), int(output_tokens), float(estimated_usd)))

    def record_jev_classification(self, *, cache_key: str, usage_owner: bool, group_peer: str, message_id: str, sender_peer: str, model: str = "", answers: dict | None = None, input_tokens: int = 0, output_tokens: int = 0, estimated_usd: float = 0.0) -> None:
        with self.conn:
            if usage_owner:
                record_request(self.conn, cache_key, group_peer, 'down', model, input_tokens, output_tokens, estimated_usd or None)
            self.record_jev(group_peer=group_peer, message_id=message_id, sender_peer=sender_peer, model=model, answers=answers, input_tokens=input_tokens, output_tokens=output_tokens, estimated_usd=estimated_usd)

    def record_jev(self, *, group_peer: str, message_id: str, sender_peer: str, model: str = "", answers: dict | None = None, input_tokens: int = 0, output_tokens: int = 0, estimated_usd: float = 0.0) -> None:
        self.conn.execute("""INSERT INTO jev_results(group_peer,message_id,sender_peer,model,answers_json,input_tokens,output_tokens,estimated_usd)
            VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(group_peer,message_id,sender_peer) DO UPDATE SET
            model=excluded.model, answers_json=excluded.answers_json, input_tokens=excluded.input_tokens,
            output_tokens=excluded.output_tokens, estimated_usd=excluded.estimated_usd, classified_at=CURRENT_TIMESTAMP""",
            (str(group_peer), str(message_id), str(sender_peer or ""), model, json.dumps(sanitize_record(answers or {}), ensure_ascii=False), int(input_tokens), int(output_tokens), float(estimated_usd)))

    def unseen(self, messages: Iterable[dict]) -> list[dict]:
        result = []
        for m in messages:
            row = self.conn.execute(
                "SELECT 1 FROM messages WHERE group_peer=? AND message_id=? AND sender_peer=?",
                (str(m.get("group_peer", "")), str(m.get("message_id", "")), str(m.get("sender_peer") or "")),
            ).fetchone()
            if row is None:
                result.append(m)
        return result


@contextmanager
def open_store(path: str | Path = DEFAULT_DB) -> Iterator[TelegramStore]:
    store = TelegramStore(path)
    try:
        yield store
    finally:
        store.close()
