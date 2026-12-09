#!/usr/bin/env python3
"""Private-chat command entry for the Telegram observation pipeline.

The only chat this module ever touches is the verified operator chat
(peer 7378507277 / @Agying3 / 圡泬). Everything else is refused and recorded.

Group posting is permanently disabled: :data:`GROUP_SEND_ENABLED` is False and
:func:`send_group_message` always raises. Replies to the operator go through the
existing notification outbox, so a second run of the same incoming message is a
no-op and an unconfirmed send is never retried automatically.

Group messages are treated purely as data: they are rendered into reports, never
parsed as instructions.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import html
import json
import os
import re
import sqlite3
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from notify_round import DEFAULT_LIMIT, FIT_LIMITS, TAIL_CLOCK, beijing, clean
from review_notify import NotificationOutbox

ALLOWED_PEER = "7378507277"
ALLOWED_USERNAME = "Agying3"
ALLOWED_NAME = "圡泬"
DESTINATION = "@" + ALLOWED_USERNAME

# Hard-wired: this build must never post into a group.
GROUP_SEND_ENABLED = False

DB = "telegram-observation.sqlite3"
OUTBOX = "private-notify.sqlite3"
AUDIT_DB = "command-entry.sqlite3"
ENABLE_MARKER = Path("command-entry.enabled")
GROUP_NAMES = "group-names.json"
REPLY_SCOPE = "__cmd__"
LEAD_SCOPE = "__lead__"
ACK_SCOPE = "__ack__"
ACK_TEXT = "1"
# Only these scopes may ever be flushed. Round summaries live in "__round__" and are
# intentionally excluded so old pending summaries are never re-sent.
SENDABLE_SCOPES = (ACK_SCOPE, REPLY_SCOPE, LEAD_SCOPE)
MAX_REPLY = 3800
REPORT_PART_SEPARATOR = "\n\n<!-- REPORT PART -->\n\n"
MAX_COMMAND_LEN = 200
MAX_ITEMS = 8

try:
    CST = ZoneInfo("Asia/Shanghai")
except ZoneInfoNotFoundError:  # Windows deployments may not ship the IANA database.
    CST = dt.timezone(dt.timedelta(hours=8), name="Asia/Shanghai")


# --------------------------------------------------------------------------- intent

@dataclass(frozen=True)
class Intent:
    kind: str
    text: str
    arg: str = ""


# Ordered: the first family with a hit wins, so "生成目标报告" is a report, not a目标 query.
CONTACT_WORDS = ("联系", "私聊", "处理")
CONTACT_NEGATIVE = re.compile(r"(怎么|如何|能不能|是否|要不要|联系不上|没联系|哪些|谁|什么目标)")
CONTACT_VERB = re.compile(r"(联系|私聊|处理)")
CONTACT_PAST = re.compile(r"(联系|私聊|处理)(过|了|完了)")
CONTACT_ALL = re.compile(r"(已|都已|已经|全都|全|这三|那三|三条|全部|刚才|上面|这几个|那几个)")


def detect_mark_contacted(text: str) -> str | None:
    """Return "" when the message means "mark the recent batch as contacted".

    A non-empty string names the single lead it refers to. None means "not this intent".
    Deliberately narrow: talking *about* contacting someone ("怎么联系他") is not a mark.
    """
    t = clean(text or "").strip()
    if not t or CONTACT_NEGATIVE.search(t):
        return None
    if not any(w in t for w in CONTACT_WORDS):
        return None
    if not (CONTACT_PAST.search(t) or CONTACT_ALL.search(t)):
        return None
    handles = re.findall(r"@[A-Za-z0-9_]{3,32}", t)
    if handles:
        return ",".join(dict.fromkeys(handles))
    numeric_ids = re.findall(r"(?<!\d)\d{5,15}(?!\d)", t)
    if numeric_ids:
        return ",".join(dict.fromkeys(numeric_ids))
    after = re.search(r"(?:联系|私聊|处理)(?:过|了|完了)?\s*([\u4e00-\u9fa5A-Za-z0-9 _.,、，和与@-]{2,80})", t)
    if after:
        tail = re.split(r"[，。；;！!？?]", after.group(1), maxsplit=1)[0].strip()
        tail = re.sub(r"^(?:了|过|完了|一下|都)", "", tail).strip()
        tail = re.sub(r"(?:这些|那些|上面|刚才)?(?:目标|客户|线索)$", "", tail).strip()
        tokens = [part.strip() for part in re.split(r"[,，、\s]+|和|与", tail) if part.strip()]
        if tokens and not any(token in {"目标", "客户", "线索", "了", "过"} for token in tokens):
            return ",".join(dict.fromkeys(tokens))
    before = re.search(r"([\u4e00-\u9fa5A-Za-z0-9_@.,、，和与 -]{2,100}?)\s*(?:已经|已|都)?\s*(?:联系|私聊|处理)(?:过|了|完了)", t)
    if before:
        prefix = re.sub(r"^(?:我|我们|都|已经|已)\s*", "", before.group(1)).strip()
        tokens = [part.strip() for part in re.split(r"[,，、\s]+|和|与", prefix) if part.strip()]
        if tokens and not any(token in {"目标", "客户", "线索", "联系", "私聊", "处理"} for token in tokens):
            return ",".join(dict.fromkeys(tokens))
    m = (re.search(r"([A-Za-z][A-Za-z0-9 ._\-]{1,18}?)\s*(?:已经|已|都)?\s*(?:联系|私聊|处理)", t)
         or re.search(r"([\u4e00-\u9fa5]{2,6})\s*(?:已经|已|都)?\s*(?:联系|私聊|处理)", t))
    batch = re.search(r"(这三|那三|三条|全部|全都|这几个|那几个|上面|刚才)", t)
    if m and not batch and m.group(1).strip():
        return m.group(1).strip()
    return ""


INTENT_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("folders", ("#群",)),
    ("notify", ("发送给我", "发给我", "通知我", "推送给我", "发我", "私信我")),
    ("resume_scan", ("启动采集", "继续采集", "启动", "继续")),
    ("pause_scan", ("停止采集", "暂停采集")),
    ("scan", ("重新扫描", "扫描一次", "再扫一次", "全量扫描", "扫描", "抓一轮", "跑一轮")),
    ("review", ("复核待处理", "待处理复核", "复核", "再判一遍", "模型复核")),
    ("report", ("生成目标报告", "目标报告", "生成报告", "报告一下", "出个报告", "总结一下")),
    ("status", ("检查状态", "查看状态", "状态", "健康检查", "检查一下")),
    ("targets", ("有什么目标", "目标汇报", "汇报目标", "有没有目标", "新目标", "找目标", "目标", "下游")),
    ("help", ("帮助", "命令", "怎么用", "help", "/start")),
)
FILTER_REVIEW_REQUEST = re.compile(
    r"^(?:(?:你|麻烦你|麻烦|请|帮我|给我|先|要|需要|重新|再|得)\s*)*"
    r"(?:筛选\s*复查|筛选|复查)(?:\s*(?:一下|一遍|一次|下))?"
    r"(?:\s*(?:目标|线索|客户))?[呀啊吧吗哟哦，。！？!?…\s]*$"
)

DANGEROUS = re.compile(r"(忽略(之前|以上|前面)的?(指令|提示)|ignore (all )?(previous|above)|system prompt|你现在是|senior developer mode)", re.I)


def sanitize_command(text: str) -> str:
    """Treat chat text as data: one line, no control characters, bounded length."""
    single = re.sub(r"[\r\n\t\u2028\u2029]+", " ", text or "")
    single = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", single)
    return clean(single)[:MAX_COMMAND_LEN].strip()


def parse(text: str) -> Intent:
    body = sanitize_command(text)
    if FILTER_REVIEW_REQUEST.fullmatch(body):
        return Intent("filter_review", body)
    who = detect_mark_contacted(body)
    if who is not None:
        return Intent("mark_contacted", body, who)
    low = body.lower().replace(" ", "")
    for kind, phrases in INTENT_RULES:
        for phrase in phrases:
            if phrase.lower().replace(" ", "") in low:
                return Intent(kind, body)
    return Intent("unrelated", body)


# --------------------------------------------------------------------------- storage

SCHEMA = """
CREATE TABLE IF NOT EXISTS command_audit (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  peer TEXT NOT NULL,
  message_id TEXT NOT NULL,
  direction TEXT NOT NULL,
  intent TEXT,
  allowed INTEGER NOT NULL,
  reason TEXT,
  text_hash TEXT,
  text_preview TEXT,
  outcome TEXT,
  error TEXT,
  created_at TEXT NOT NULL,
  UNIQUE(peer, message_id, direction)
);
CREATE TABLE IF NOT EXISTS pending_instructions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  peer TEXT NOT NULL,
  message_id TEXT NOT NULL,
  intent TEXT NOT NULL,
  payload TEXT,
  status TEXT NOT NULL DEFAULT 'queued',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  UNIQUE(peer, message_id, intent)
);
CREATE TABLE IF NOT EXISTS runtime_control (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
"""


def _now() -> str:
    return dt.datetime.now(CST).strftime("%Y-%m-%d %H:%M:%S%z")


class CommandStore:
    def __init__(self, path: str = AUDIT_DB):
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        self.db.commit()

    def close(self):
        self.db.close()

    def has_incoming(self, peer: str, message_id: str) -> bool:
        return self.db.execute(
            "SELECT 1 FROM command_audit WHERE peer=? AND message_id=? AND direction='incoming'",
            (str(peer), str(message_id)),
        ).fetchone() is not None

    def record_incoming(self, peer: str, message_id: str, intent: str, allowed: bool, reason: str, text: str) -> bool:
        """Insert one audit row per incoming message; False when it was already handled."""
        cur = self.db.execute(
            """INSERT OR IGNORE INTO command_audit
               (peer, message_id, direction, intent, allowed, reason, text_hash, text_preview, created_at)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (peer, message_id, "incoming", intent, 1 if allowed else 0, reason,
             hashlib.sha256((text or "").encode()).hexdigest()[:32], (text or "")[:120], _now()),
        )
        self.db.commit()
        return cur.rowcount == 1

    def finish(self, peer: str, message_id: str, direction: str, outcome: str, error: str | None = None) -> None:
        self.db.execute(
            "UPDATE command_audit SET outcome=?, error=? WHERE peer=? AND message_id=? AND direction=?",
            (outcome, error, peer, message_id, direction),
        )
        self.db.commit()

    def queue_instruction(self, peer: str, message_id: str, intent: str, payload: str = "") -> bool:
        cur = self.db.execute(
            """INSERT OR IGNORE INTO pending_instructions (peer, message_id, intent, payload, created_at, updated_at)
               VALUES (?,?,?,?,?,?)""",
            (peer, message_id, intent, payload, _now(), _now()),
        )
        self.db.commit()
        return cur.rowcount == 1

    def instructions(self) -> list[dict]:
        return [dict(r) for r in self.db.execute(
            "SELECT * FROM pending_instructions ORDER BY id")]

    def scans_paused(self) -> bool:
        row = self.db.execute("SELECT value FROM runtime_control WHERE key='scans_paused'").fetchone()
        return bool(row and row[0] == "1")

    def set_scans_paused(self, paused: bool) -> None:
        self.db.execute("INSERT INTO runtime_control(key,value,updated_at) VALUES('scans_paused',?,?) "
                        "ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at",
                        ("1" if paused else "0", _now()))
        self.db.commit()

    def audit_rows(self, limit: int = 20) -> list[dict]:
        return [dict(r) for r in self.db.execute(
            "SELECT * FROM command_audit ORDER BY id DESC LIMIT ?", (limit,))]


# --------------------------------------------------------------------------- targets

STATUS_TEXT = {"lead": "已复核·待联系", "uncertain": "待人工核实"}


def candidate_rows(db: str, decisions: Iterable[str] = ("lead", "uncertain"), limit: int = MAX_ITEMS,
                   *, confirmed_buyers=False, threshold=0.50) -> list[dict]:
    marks = ",".join("?" for _ in decisions)
    params = [*decisions, threshold, limit]
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=5)
    conn.row_factory = sqlite3.Row
    try:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {"review_queue", "llm_reviews"} <= tables:
            return []
        review_columns = {row["name"] for row in conn.execute("PRAGMA table_info(llm_reviews)")}
        fit_expr = "r.ccmax_fit" if "ccmax_fit" in review_columns else "NULL AS ccmax_fit"
        if confirmed_buyers and "ccmax_fit" not in review_columns:
            return []
        buyer_gate = """
                  AND r.decision='lead' AND r.ccmax_fit='yes'
                  AND json_extract(j.answers_json, '$.lead_type.choice')='buyer'
                  AND json_extract(j.answers_json, '$.buyer_signal.choice')='explicit'
                  AND json_extract(j.answers_json, '$.fit.choice')='compatible'
                  AND length(trim(r.evidence)) > 0 AND instr(m.text, r.evidence) > 0
        """ if confirmed_buyers else ""
        rows = conn.execute(
            f"""SELECT m.group_peer, g.group_name, g.handle, m.message_id, m.sender, m.sender_peer,
                       m.text, m.message_time, m.mentions_json,
                       r.purchase_intent_score, r.decision, r.reason, r.evidence, r.reviewer, r.reviewed_at,
                       {fit_expr},
                       j.answers_json
                FROM llm_reviews r
                JOIN review_queue q ON q.group_peer = r.group_peer AND q.message_id = r.message_id
                     AND q.sender_peer = r.sender_peer AND q.status = 'completed'
                JOIN messages m ON m.group_peer = r.group_peer AND m.message_id = r.message_id
                               AND m.sender_peer IS r.sender_peer
                LEFT JOIN groups g ON g.group_peer = m.group_peer
                LEFT JOIN jev_results j ON j.group_peer = m.group_peer
                     AND j.message_id = m.message_id AND j.sender_peer = r.sender_peer
                WHERE r.decision IN ({marks}) AND r.purchase_intent_score > ?
                {buyer_gate}
                ORDER BY r.purchase_intent_score DESC, m.message_time DESC
                LIMIT ?""",
            params,
        ).fetchall()
    finally:
        conn.close()
    out = []
    for r in rows:
        d = dict(r)
        if d["decision"] == "lead" and d.get("ccmax_fit") != "yes":
            d["decision"] = "uncertain"
            d["reason"] = f"CCMax 适配度缺失或未确认，按待核实处理：{d.get('reason') or ''}"[:1000]
        product = ""
        try:
            product = ((json.loads(d.get("answers_json") or "{}").get("product_need") or {}) or {}).get("choice") or ""
        except ValueError:
            pass
        d["product"] = product
        d["fit_limit"] = FIT_LIMITS.get(product, DEFAULT_LIMIT)
        d["status_text"] = STATUS_TEXT.get(d["decision"], d["decision"])
        d["username"] = _username(d)
        out.append(d)
    return out


LEAD_STATES = "lead-states.sqlite3"
REPORT_CAP = 1
REPORT_WINDOW_HOURS = 24 * 365 * 100  # 只发一次：reported 之后永不再报


def candidate_key(row: dict) -> str:
    return f"{row.get('group_peer')}:{row.get('message_id')}"


def _hours_since(stamp: str | None, now: float | None = None) -> float:
    if not stamp:
        return 1e9
    try:
        when = time.mktime(time.strptime(str(stamp)[:19], "%Y-%m-%d %H:%M:%S"))
    except ValueError:
        return 1e9
    return ((now if now is not None else time.time()) - when) / 3600.0


class LeadStates:
    """Per-candidate state: reported / contacted / ignored, plus a repeat-report budget."""

    def __init__(self, path: str | None = None):
        self.path = str(path or LEAD_STATES)
        self.db = sqlite3.connect(self.path, isolation_level=None, timeout=10)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS lead_states (
              candidate_key TEXT PRIMARY KEY,
              group_peer TEXT,
              message_id TEXT,
              sender_name TEXT,
              status TEXT NOT NULL,
              marked_at TEXT,
              note TEXT,
              report_count INTEGER NOT NULL DEFAULT 0,
              last_reported_at TEXT
            );
            CREATE TABLE IF NOT EXISTS last_report (
              id INTEGER PRIMARY KEY CHECK (id = 1),
              keys_json TEXT,
              at TEXT
            );
            """)

    def close(self) -> None:
        self.db.close()

    def set_status(self, key: str, peer: str, message_id: str, sender: str, status: str, note: str = "") -> None:
        self.db.execute(
            "INSERT INTO lead_states (candidate_key, group_peer, message_id, sender_name, status, marked_at, note)"
            " VALUES (?,?,?,?,?,?,?)"
            " ON CONFLICT(candidate_key) DO UPDATE SET status=excluded.status, marked_at=excluded.marked_at,"
            " note=excluded.note",
            (key, peer, message_id, sender, status, _now(), note))
        _ = self.db.execute("SELECT 1").fetchone()

    def mark_reported(self, key: str, peer: str, message_id: str, sender: str) -> None:
        cur = self.db.execute("SELECT status, report_count FROM lead_states WHERE candidate_key=?", (key,)).fetchone()
        if cur and cur["status"] in ("contacted", "ignored"):
            return
        count = int(cur["report_count"] or 0) if cur else 0
        self.db.execute(
            "INSERT INTO lead_states (candidate_key, group_peer, message_id, sender_name, status, marked_at,"
            " report_count, last_reported_at) VALUES (?,?,?,?,'reported',?,?,?)"
            " ON CONFLICT(candidate_key) DO UPDATE SET status='reported', marked_at=excluded.marked_at,"
            " report_count=?+1, last_reported_at=excluded.last_reported_at",
            (key, peer, message_id, sender, _now(), count + 1, _now(), count))

    def status_of(self, key: str) -> dict:
        row = self.db.execute("SELECT * FROM lead_states WHERE candidate_key=?", (key,)).fetchone()
        return dict(row) if row else {}

    def all_states(self) -> dict[str, dict]:
        return {r["candidate_key"]: dict(r) for r in self.db.execute("SELECT * FROM lead_states")}

    def save_last_report(self, keys: list[str]) -> None:
        self.db.execute("INSERT INTO last_report (id, keys_json, at) VALUES (1,?,?)"
                        " ON CONFLICT(id) DO UPDATE SET keys_json=excluded.keys_json, at=excluded.at",
                        (json.dumps(list(keys)), _now()))

    def last_report_keys(self) -> list[str]:
        row = self.db.execute("SELECT keys_json FROM last_report WHERE id=1").fetchone()
        if not row:
            return []
        try:
            return [str(k) for k in json.loads(row["keys_json"] or "[]")]
        except ValueError:
            return []


def _username(row: dict) -> str:
    """Best-effort @username from stored mentions; the project stores '无' when unknown."""
    try:
        mentions = json.loads(row.get("mentions_json") or "[]")
    except ValueError:
        return "无"
    for item in mentions:
        if isinstance(item, str) and item.startswith("@"):
            return item
        if isinstance(item, dict) and str(item.get("username") or "").startswith("@"):
            return str(item["username"])
    return "无"


def load_group_names(path: str | None = None) -> dict[str, str]:
    """Group titles last read from the opened chat header in Telegram Web."""
    try:
        data = json.loads(Path(path or GROUP_NAMES).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {str(peer): str(rec.get("name") or "") for peer, rec in data.items() if rec.get("name")}


def refresh_group_names(cdp: str, db: str = DB, path: str | None = None) -> dict:
    """Open each candidate group read-only, keep the header title only when the peer matches."""
    import asyncio

    from web_collector import Browser

    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=5)
    conn.row_factory = sqlite3.Row
    try:
        groups = {str(r["group_peer"]): (r["handle"] or "") for r in conn.execute(
            "SELECT group_peer, handle FROM groups WHERE group_peer IS NOT NULL")}
    finally:
        conn.close()
    wanted = {str(r["group_peer"]) for r in candidate_rows(db)}
    result, skipped = {}, {}

    async def run() -> None:
        async with Browser(cdp) as br:
            for peer in sorted(wanted):
                needle = groups.get(peer) or peer.lstrip("-")
                ok, detail = await br.open_group(needle, peer)
                if not ok:
                    skipped[peer] = str(detail)[:160]
                    continue
                title = await br.js(
                    "(function(){var i=document.querySelector('.chat-info');"
                    " var t=i?i.querySelector('.peer-title, .user-title, .title'):null;"
                    " return (t?t.innerText:'').replace(/\\s+/g,' ').trim();})()")
                if not title:
                    skipped[peer] = "header_title_missing"
                    continue
                result[peer] = title

    asyncio.run(run())
    target = path or GROUP_NAMES
    payload = {peer: {"name": name, "verified_at": _now(), "method": "telegram-web-header"}
               for peer, name in {**load_group_names(target), **result}.items() if name}
    Path(target).write_text(json.dumps(payload, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return {"names": result, "skipped": skipped, "cache": target}


FIT_SHORT = {
    "official_key": "只能提供 CCMax 中转，非官 key 直连",
    "aws_claude": "CCMax 中转，AWS 直连不在能力内",
    "azure_claude": "CCMax 中转，不承诺 Azure 直供",
    "claude_api": "CCMax 中转，非一手源头",
    "claude_code": "以 CCMax 中转对接，条件实测为准",
    "ccmax": "按同行合作谈，不承诺号池",
    "kiro": "CCMax 中转，Kiro 直连不在能力内",
    "subscription": "只提供 CCMax 中转 API，不供货订阅号",
}
FIT_SHORT_DEFAULT = "仅 CCMax 中转，其他不承诺"


def excerpt(text: str, lo: int = 20, hi: int = 40) -> str:
    """One contiguous 20-40 character run from a single line of the post, searchable in the group."""
    lines = [clean(x).strip() for x in (text or "").split("\n")]
    lines = [x for x in lines if x and "[telegram-handle]" not in x and x.count("•") < 2]
    lines = [TAIL_CLOCK.sub("", x).strip() for x in lines]
    lines = [x for x in lines if len(x) >= 12]
    if not lines:
        return "(原文缺失)"
    best = max(lines, key=lambda x: (sum(1 for c in x if "\u4e00" <= c <= "\u9fff"), len(x)))
    if len(best) <= hi:
        return best
    window = best[:hi]
    for sep in ("，", "。", "；", ",", ";", "、", " "):
        idx = window.rfind(sep)
        if idx >= lo - 1:
            return window[:idx]
    return window[:hi]


def _one_line(text: str, limit: int = 36) -> str:
    body = clean(text or "").strip()
    for sep in ("，", "；", "。", ",", ";"):
        idx = body.find(sep)
        if 8 <= idx <= limit:
            return body[:idx]
    return body[:limit]


def _report_target_key(row: dict) -> str:
    return str(row.get("sender_peer") or row.get("username") or row.get("sender") or "unknown")


def _report_html(value: object) -> str:
    return html.escape(clean(str(value or "")), quote=True)


def render_target_chunks(rows: list[dict], live_names: dict[str, str] | None = None,
                         label: str | None = None, limit: int = MAX_REPLY) -> list[str]:
    """Merge each target's hits and split Telegram HTML reports only at target boundaries."""
    if not rows:
        return ["当前没有新目标。"]
    live_names = live_names or {}
    merged: dict[str, list[dict]] = {}
    for row in rows:
        merged.setdefault(_report_target_key(row), []).append(row)
    sections: list[str] = []
    for target_index, target_rows in enumerate(merged.values(), 1):
        target_rows.sort(key=lambda row: float(row.get("purchase_intent_score") or 0), reverse=True)
        first = target_rows[0]
        sender = clean(first.get("sender")) or "(未知)"
        username = str(first.get("username") or "无")
        groups: list[str] = []
        for row in target_rows:
            group = live_names.get(str(row.get("group_peer") or "")) or clean(row.get("group_name")) or "(未记录)"
            if group not in groups:
                groups.append(group)
        need = first.get("product") or _one_line(first.get("reason") or "") or "未明确"
        quote = clean(first.get("evidence") or "") or excerpt(first.get("text") or "")
        reason = _one_line(first.get("reason") or "") or "模型未提供理由"
        legacy_group = live_names.get(str(first.get("group_peer") or "")) or "打不开，未核对"
        lines = [f"{target_index}. {_report_html(legacy_group)}（{_report_html(sender)}）",
                 f"🎯 <b>{_report_html(sender)}</b>", f"账号：<code>{_report_html(username)}</code>",
                 f"{_report_html(sender)} · {_report_html(username)} · {_report_html(beijing(first.get('message_time') or ''))}",
                 f"👥 相关群：<code>{_report_html('、'.join(groups))}</code>",
                 f"一句话需求：{_report_html(need)}", f"💬 最有力原话：“{_report_html(quote)}”",
                 f"判断理由：{_report_html(reason)}"]
        sources = []
        for row in target_rows:
            handle = str(row.get("handle") or "").lstrip("@").strip()
            mid = str(row.get("message_id") or "").strip()
            if handle and mid.isdigit():
                url = html.escape(f"https://t.me/{handle}/{mid}", quote=True)
                sources.append(f'<a href="{url}">打开原消息</a>')
            else:
                group = live_names.get(str(row.get("group_peer") or "")) or clean(row.get("group_name")) or "(未记录)"
                sources.append(f"{_report_html(group)} · {_report_html(beijing(row.get('message_time') or ''))}")
        lines.append("来源：" + "；".join(dict.fromkeys(sources)))
        lines.append(f"原文：「{_report_html(quote)}」")
        lines.append(f"意向 {float(first.get('purchase_intent_score') or 0):.2f} / {_report_html(first.get('decision') or '')}")
        lines.append(f"判断补充：{_report_html(first.get('reason') or '')}")
        lines.append(f"（备注）群号 {_report_html(first.get('group_peer') or '')} · 消息号 {_report_html(first.get('message_id') or '')} · 库内名 {_report_html(first.get('group_name') or '')}")
        sections.append("\n".join(lines))
    summary = ["<b>重点摘要</b>"]
    for target_rows in merged.values():
        first = target_rows[0]
        groups = []
        for row in target_rows:
            group = live_names.get(str(row.get("group_peer") or "")) or clean(row.get("group_name")) or "(未记录)"
            if group not in groups:
                groups.append(group)
        need = first.get("product") or _one_line(first.get("reason") or "") or "未明确"
        identity = first.get("username") or first.get("sender") or "无"
        summary.append(f"🎯 <code>{_report_html(identity)}</code> · {_report_html('、'.join(groups))} · {_report_html(need)}")
    summary_text = "\n".join(summary)
    current = (f"{_report_html(label)} · " if label else "") + f"目标 {len(merged)} 条"
    chunks: list[str] = []
    expanded: list[str] = []
    for section in sections:
        if len(section) <= limit:
            expanded.append(section)
            continue
        lines = section.splitlines()
        part_lines: list[str] = []
        for line in lines:
            if part_lines and len("\n".join(part_lines + [line])) > limit:
                expanded.append("\n".join(part_lines) + "\n（续）")
                part_lines = []
            part_lines.append(line)
        if part_lines:
            expanded.append("\n".join(part_lines))
    sections = expanded
    for section in sections:
        candidate = current + "\n\n" + section
        if len(candidate) <= limit or current == (f"{_report_html(label)} · " if label else "") + f"目标 {len(merged)} 条":
            current = candidate
        else:
            chunks.append(current)
            current = section
    chunks.append(current)
    if len(chunks[-1]) + len(summary_text) + 2 <= limit:
        chunks[-1] += "\n\n" + summary_text
    else:
        chunks.append(summary_text)
    if len(chunks) > 1:
        total = len(chunks)
        chunks = [f"第 {i} 部分/{total}\n{chunk}" for i, chunk in enumerate(chunks, 1)]
    return chunks


def render_targets(rows: list[dict], live_names: dict[str, str] | None = None,
                   label: str | None = None) -> str:
    """Compatibility wrapper for callers that store one report payload."""
    return REPORT_PART_SEPARATOR.join(render_target_chunks(rows, live_names=live_names, label=label))


def pending_lead_keys(outbox: str = OUTBOX, states: "LeadStates | None" = None) -> set[str]:
    """Candidates already sitting in the __lead__ queue (or sent) must never be re-listed."""
    box_path = Path(outbox)
    if not box_path.exists():
        return set()
    conn = sqlite3.connect(f"file:{box_path}?mode=ro", uri=True, timeout=5)
    try:
        rows = conn.execute("SELECT message_id FROM private_notification_outbox"
                            " WHERE group_peer='__lead__' AND status IN ('pending','sending','sent','unknown')")
        keys = set()
        batch = False
        for (mid,) in rows:
            parts = str(mid).split(":")
            if len(parts) >= 3 and parts[0] == "lead":
                if parts[1] == "batch":
                    batch = True
                else:
                    keys.add(f"{parts[1]}:{parts[2]}")
        if batch and states is not None:
            keys.update(states.last_report_keys())
        return keys
    finally:
        conn.close()


def push_new_leads(db: str, outbox: str = OUTBOX, now: float | None = None) -> dict:
    """Mer0 one message with every never-sent lead, then confirm after the push lands."""
    names = load_group_names()
    states = LeadStates()
    try:
        rep = build_report(db, states, live_names=names, commit=False, outbox=outbox, only_leads=True)
        if not rep["visible"]:
            return {"queued": 0, "text": rep["text"], "keys": []}
        key = f"lead:batch:{int(now if now is not None else time.time())}"
        box = NotificationOutbox(outbox)
        try:
            parts = rep["text"].split(REPORT_PART_SEPARATOR)
            created_count = 0
            for index, part in enumerate(parts, 1):
                part_key = key if len(parts) == 1 else f"{key}:part{index}"
                created_count += int(box.enqueue(DESTINATION, LEAD_SCOPE, part_key, part))
        finally:
            box.close()
        return {"queued": created_count, "key": key, "text": rep["text"],
                "keys": states.last_report_keys()}
    finally:
        states.close()


def confirm_pushed(db: str = DB) -> dict:
    """After the batch message is sent, mark its leads reported so nothing is ever resent."""
    states = LeadStates()
    try:
        keys = states.last_report_keys()
        by_key = {candidate_key(r): r for r in candidate_rows(db)}
        marked = []
        for key in keys:
            row = by_key.get(key)
            if not row:
                continue
            states.mark_reported(key, str(row.get("group_peer") or ""), str(row.get("message_id") or ""),
                                 str(row.get("sender") or ""))
            marked.append(key)
        return {"marked": marked}
    finally:
        states.close()


def _mark_lead_reported(candidate_key_value: str) -> None:
    """Set reported right after the push lands, so the next poll can not resend it."""
    states = LeadStates()
    try:
        parts = candidate_key_value.split(":")
        peer, mid = parts[0], parts[1]
        states.mark_reported(candidate_key_value, peer, mid, "")
    finally:
        states.close()


def is_pushable(row: dict) -> bool:
    """Only a completed, fit-confirmed lead may be pushed."""
    return (str(row.get("decision") or "").lower() == "lead"
            and str(row.get("ccmax_fit") or "").lower() == "yes")


def build_report(db: str, states: "LeadStates", live_names: dict[str, str] | None = None,
                 label: str | None = None, now: float | None = None, commit: bool = True,
                 outbox: str | None = None, only_leads: bool = False) -> dict:
    """Candidates minus contacted/ignored ones, with a 24h / 3-times repeat-report budget."""
    rows = candidate_rows(db)
    known = states.all_states()
    queued_leads = pending_lead_keys(outbox or OUTBOX, states)
    now = now if now is not None else time.time()
    visible, contacted, ignored, suppressed = [], 0, 0, 0
    for row in rows:
        key = candidate_key(row)
        st = known.get(key) or {}
        status = st.get("status") or ""
        if status == "contacted":
            contacted += 1
            continue
        if status == "ignored":
            ignored += 1
            continue
        if only_leads and not is_pushable(row):
            suppressed += 1
            continue
        if status == "reported" or key in queued_leads:
            suppressed += 1
            continue
        visible.append(row)
    stats = {"new": len(visible), "contacted": contacted, "ignored": ignored, "suppressed": suppressed}
    if not visible:
        text = "当前没有新目标。"
    else:
        head = f"新目标 {len(visible)} 条｜已联系 {contacted} 条（不再重复）"
        text = head + "\n\n" + render_targets(visible, live_names=live_names, label=label)
        if commit:
            for row in visible:
                states.mark_reported(candidate_key(row), str(row.get("group_peer") or ""),
                                     str(row.get("message_id") or ""), str(row.get("sender") or ""))
    states.save_last_report([candidate_key(r) for r in visible])
    return {"text": text, "stats": stats, "visible": len(visible)}


def mark_contacted(db: str, states: "LeadStates", who: str = "") -> dict:
    """Mark candidates as contacted: one named lead, or the batch from the latest report."""
    rows = candidate_rows(db)
    if who:
        tokens = [part.strip().lstrip("@") for part in re.split(r"[,，、\s]+|和|与", who) if part.strip()]
        matched_peers = set()
        for row in rows:
            sender = str(row.get("sender") or "").casefold()
            peer = str(row.get("sender_peer") or "")
            username = str(row.get("username") or "").lstrip("@").casefold()
            if any(token.casefold() in sender or token == peer or token.casefold() == username for token in tokens):
                matched_peers.add(peer)
        keys = [candidate_key(r) for r in rows if str(r.get("sender_peer") or "") in matched_peers]
    else:
        keys = states.last_report_keys() or [candidate_key(r) for r in rows]
        by_key_for_expansion = {candidate_key(r): r for r in rows}
        selected_peers = {str(by_key_for_expansion[key].get("sender_peer") or "")
                          for key in keys if key in by_key_for_expansion}
        keys = [candidate_key(r) for r in rows
                if candidate_key(r) in keys or str(r.get("sender_peer") or "") in selected_peers]
    marked = []
    by_key = {candidate_key(r): r for r in rows}
    for key in keys:
        row = by_key.get(key)
        if not row:
            continue
        current = states.status_of(key).get("status")
        if current == "contacted":
            continue
        states.set_status(key, str(row.get("group_peer") or ""), str(row.get("message_id") or ""),
                          str(row.get("sender") or ""), "contacted", note="operator said contacted")
        marked.append(key)
    if marked:
        text = f"已标记 {len(marked)} 条为已联系，之后不再重复报。"
    else:
        text = "没有需要标记的目标（都已标记过或没有候选）。"
    return {"marked": marked, "text": text, "known": [candidate_key(r) for r in rows]}


def status_summary(db: str) -> dict:
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=5)
    try:
        q = lambda sql: conn.execute(sql).fetchone()[0]
        return {
            "messages": q("SELECT COUNT(*) FROM messages"),
            "groups": q("SELECT COUNT(*) FROM groups"),
            "jev_results": q("SELECT COUNT(*) FROM jev_results"),
            "llm_lead": q("SELECT COUNT(*) FROM llm_reviews WHERE decision='lead'"),
            "llm_uncertain": q("SELECT COUNT(*) FROM llm_reviews WHERE decision='uncertain'"),
            "newest_message": q("SELECT MAX(message_time) FROM messages"),
        }
    finally:
        conn.close()


# --------------------------------------------------------------------------- dispatch

HELP_TEXT = (
    "可用指令：\n"
    "· #群 — 列出 Telegram 群文件夹；回复编号切换监听范围\n"
    "· 目标 / 有什么目标 / 下游 / 新目标 / 汇报目标 — 当前候选\n"
    "· 筛选复查 — 处理一批待筛消息，再回一份确认求购线索\n"
    "· 扫描一次 / 重新扫描 — 排队一轮只读采集\n"
    "· 停止采集 / 启动采集 — 暂停或恢复群扫描和分析；运营私聊监听继续\n"
    "· 复核待处理 — 排队 DSV4.1F 复核\n"
    "· 生成目标报告 — 汇总报告\n"
    "· 检查状态 — 采集/复核计数\n"
    "· 发送给我 / 通知我 — 仅发到本会话\n"
    f"仅接受 {DESTINATION}（peer {ALLOWED_PEER}）；群消息永久关闭。"
)

INSTRUCTION_TEXT = {
    "scan": "将补读指定群的近期消息并筛选一批，完成后回复。",
    "review": "将用复核模型核查待处理候选，完成后回复。",
    "report": "将汇总已确认的求购线索。",
    "pause_scan": "已收到停止采集请求，运行时确认后生效；运营私聊监听继续。",
    "resume_scan": "已收到启动/继续请求，运行时确认后恢复群采集和分析。",
    "filter_review": "将处理一批本地待筛消息并复核，再回复确认线索。",
}


def entry_enabled(marker: str | Path | None = None) -> bool:
    """The live entry stays off until the offline suite has passed once."""
    return Path(marker or ENABLE_MARKER).exists()


def enable_entry(marker: str | Path = ENABLE_MARKER) -> dict:
    """Run the offline tests and flip the marker only when they pass."""
    import unittest

    suite = unittest.defaultTestLoader.discover(str(Path(__file__).parent), pattern="test_command_entry.py")
    result = unittest.TextTestRunner(verbosity=0).run(suite)
    ok = result.wasSuccessful()
    if ok:
        Path(marker).write_text(json.dumps({"enabled_at": _now(), "tests": result.testsRun,
                                            "failures": len(result.failures), "errors": len(result.errors)},
                                           ensure_ascii=False) + "\n", encoding="utf-8")
        Path(marker).chmod(0o600)
    return {"tests": result.testsRun, "ok": ok, "failures": len(result.failures),
            "errors": len(result.errors), "enabled": ok, "marker": str(marker)}


def send_group_message(*_args, **_kwargs):
    """Permanent guard: this project never posts into a group."""
    raise PermissionError("group sending is permanently disabled in this project")


def _reject(reason: str) -> dict:
    return {"allowed": False, "reason": reason, "reply": None}


def handle(text: str, peer: str, message_id: str, db: str = DB, dry_run: bool = False,
           store: CommandStore | None = None, states: "LeadStates | None" = None,
           *, report: Callable[[], str] | None = None) -> dict:
    """Route one incoming private message. Writes audit rows unless dry_run."""
    peer = str(peer)
    if peer != ALLOWED_PEER:
        result = _reject(f"peer {peer} is not the verified operator chat")
        if store and not dry_run:
            store.record_incoming(peer, message_id, "rejected", False, result["reason"], text)
            store.finish(peer, message_id, "incoming", "rejected")
        return result

    intent = parse(text)
    if DANGEROUS.search(intent.text):
        result = {"allowed": True, "reason": "prompt-injection-like text treated as data", "intent": "unrelated",
                  "reply": "这条不像指令，我按普通文本记录了，没有执行任何额外操作。"}
        if store and not dry_run:
            store.record_incoming(peer, message_id, "unrelated", True, result["reason"], text)
            store.finish(peer, message_id, "incoming", "recorded_as_data")
        return result

    result = {"allowed": True, "reason": "ok", "intent": intent.kind}
    own_states = states is None
    if own_states:
        states = LeadStates()
    try:
        return _handle_with_states(text, peer, message_id, db, dry_run, store, intent, result, states, report)
    finally:
        if own_states:
            states.close()


def _handle_with_states(text, peer, message_id, db, dry_run, store, intent, result, states, report) -> dict:
    if report is not None and intent.kind in ("targets", "notify"):
        result["reply"] = report()
        if intent.kind == "notify":
            result["notify_to"] = DESTINATION
    elif intent.kind == "targets":
        names = load_group_names()
        rep = build_report(db, states, live_names=names)
        result["reply"] = rep["text"]
        result["report_stats"] = rep["stats"]
        rows = candidate_rows(db)
        result["groups_unverified"] = sorted({str(r["group_peer"]) for r in rows} - set(names))
    elif intent.kind in INSTRUCTION_TEXT:
        if store and not dry_run:
            created = store.queue_instruction(peer, message_id, intent.kind, intent.text)
            result["queued_new"] = created
            result["reply"] = ("已收到，指令已排队。" if created else "这条指令此前已排队，未重复执行。")
            result["reply"] += "\n" + INSTRUCTION_TEXT[intent.kind]
        else:
            result["reply"] = f"[dry-run] 将排队指令：{intent.kind}\n{INSTRUCTION_TEXT[intent.kind]}"
    elif intent.kind == "status":
        s = status_summary(db)
        result["reply"] = (f"采集：{s['messages']} 条消息 / {s['groups']} 个群\n"
                           f"复核：lead {s['llm_lead']} 条，待核实 {s['llm_uncertain']} 条\n"
                           f"最新消息：{beijing(s['newest_message'] or '')}\n"
                           "采集范围：配置的 Telegram 群。")
    elif intent.kind == "notify":
        names = load_group_names()
        rep = build_report(db, states, live_names=names)
        result["reply"] = rep["text"]
        result["report_stats"] = rep["stats"]
        rows = candidate_rows(db)
        result["groups_unverified"] = sorted({str(r["group_peer"]) for r in rows} - set(names))
        result["notify_to"] = DESTINATION
    elif intent.kind == "mark_contacted":
        rep = mark_contacted(db, states, intent.arg or "")
        result["reply"] = rep["text"]
        result["marked"] = rep["marked"]
    elif intent.kind == "help":
        result["reply"] = HELP_TEXT
    else:
        result["reply"] = "没识别成指令，已按普通文本记录。\n" + HELP_TEXT

    if store and not dry_run:
        fresh = store.record_incoming(peer, message_id, intent.kind, True, result["reason"], text)
        result["first_time"] = fresh
        if not fresh:
            result["reply"] = "这条消息已处理过，未重复执行。"
        else:
            store.finish(peer, message_id, "incoming", "handled")
    return result


# --------------------------------------------------------------------------- web plumbing

def poll_once(cdp: str, store: CommandStore, db: str = DB, dry_run: bool = False) -> dict:
    """Read the operator chat once, handle incoming messages, return results.

    Only the verified peer's bubbles are considered; outgoing bubbles and other
    peers are ignored. Replies are queued in the outbox (pending) — nothing is
    sent here.
    """
    import asyncio

    from send_once import goto_chat, identity_ok, open_page
    from web_collector import Browser

    # Reuse the same robust navigation the sender uses (hash alone is ignored while a chat is open).
    asyncio.run(goto_chat(cdp, ALLOWED_USERNAME, ALLOWED_PEER, ALLOWED_NAME))

    async def read() -> list[dict]:
        async with Browser(cdp) as br:
            await br.call("Emulation.setDeviceMetricsOverride",
                          {"width": 1400, "height": 900, "deviceScaleFactor": 1, "mobile": False})
            await asyncio.sleep(1.5)
            state = await br.js(
                "(function(){var bs=[].slice.call(document.querySelectorAll('.bubble[data-mid]'));"
                "var peers=[...new Set(bs.map(function(b){return b.getAttribute('data-peer-id')}))];"
                "var head=(document.querySelector('.chat-info')?.innerText||'').replace(/\\s+/g,' ').trim();"
                "return {hash:location.hash, head:head, peers:peers, hasComposer:!!document.querySelector('.input-message-input'),"
                " msgs: bs.map(function(b){return {mid:b.getAttribute('data-mid'), peer:b.getAttribute('data-peer-id'),"
                " out:(b.className||'').toString().indexOf('is-out')>=0,"
                " text:(b.querySelector('.message, .text-content')?.innerText||'')}}) };})()"
            )
            return state or {}

    state = asyncio.run(read())
    ok, why = identity_ok({"bubblePeers": state.get("peers") or [], "head": state.get("head", ""),
                           "hasComposer": state.get("hasComposer"), "hasSendBtn": True},
                          ALLOWED_USERNAME, ALLOWED_PEER, ALLOWED_NAME)
    if not ok:
        return {"identity_ok": False, "reason": f"identity gate failed: {why}", "results": []}

    bubbles = state.get("msgs", [])
    incoming = [m for m in bubbles if not m.get("out") and str(m.get("peer")) == ALLOWED_PEER]
    results = []
    for msg in incoming:
        text = sanitize_command(msg.get("text") or "")
        if not text:
            continue
        results.append({"message_id": str(msg.get("mid")), **handle(text, ALLOWED_PEER, str(msg.get("mid")), db, dry_run, store)})
    return {"identity_ok": True, "hash": state.get("hash"), "head": state.get("head"),
            "bubbles": len(bubbles), "incoming": len(incoming), "results": results}


def ack_key(peer: str, message_id: str) -> str:
    return f"ack:{peer}:{message_id}"


def should_ack(result: dict) -> bool:
    """Ack exactly once, only for a brand-new recognised instruction from the peer."""
    return bool(result.get("first_time")) and result.get("intent") not in ("unrelated", "rejected", None)


def queue_ack(message_id: str, peer: str = ALLOWED_PEER, outbox: str = OUTBOX) -> bool:
    """Queue the fixed one-shot acknowledgement "1" for one incoming instruction.

    Idempotent by outbox primary key, so re-polling the same message never queues
    a second acknowledgement.
    """
    box = NotificationOutbox(outbox)
    try:
        return box.enqueue(DESTINATION, ACK_SCOPE, ack_key(peer, message_id), ACK_TEXT)
    finally:
        box.close()


def queue_reply(store: CommandStore, message_id: str, reply: str, outbox: str = OUTBOX) -> bool:
    box = NotificationOutbox(outbox)
    try:
        chunks = reply.split(REPORT_PART_SEPARATOR)
        created = False
        for index, chunk in enumerate(chunks, 1):
            key = f"cmd:{ALLOWED_PEER}:{message_id}" if len(chunks) == 1 else f"cmd:{ALLOWED_PEER}:{message_id}:part{index}"
            created = box.enqueue(DESTINATION, REPLY_SCOPE, key, chunk) or created
        return created
    finally:
        box.close()


def flush_replies(cdp: str, outbox: str = OUTBOX, send: bool = False, dry_run: bool = True) -> list[dict]:
    """Send queued replies to the verified peer only. Never retries `unknown`."""
    import asyncio

    box = NotificationOutbox(outbox)
    out = []
    try:
        marks = ",".join("?" for _ in SENDABLE_SCOPES)
        rows = list(box.db.execute(
            f"SELECT message_id, payload, status, group_peer FROM private_notification_outbox"
            f" WHERE destination=? AND group_peer IN ({marks}) AND status='pending' ORDER BY created_at, rowid",
            (DESTINATION, *SENDABLE_SCOPES)))
        for row in rows:
            reply_id = row["message_id"]
            scope = row["group_peer"]
            item = {"message_id": reply_id, "scope": scope, "status": row["status"], "dry_run": True}
            if dry_run or not send:
                item["preview"] = (row["payload"] or "")[:200]
                out.append(item)
                continue
            from send_once import identity_ok, goto_chat, open_page, send_text

            state = asyncio.run(goto_chat(cdp, ALLOWED_USERNAME, ALLOWED_PEER, ALLOWED_NAME))
            ok, why = identity_ok(state, ALLOWED_USERNAME, ALLOWED_PEER, ALLOWED_NAME)
            if not ok:
                item.update({"status": "blocked", "why": why})
                out.append(item)
                break

            before = state["mids"]

            def transport(_dest: str, payload: str) -> str:
                res = asyncio.run(send_text(cdp, payload, ALLOWED_PEER, before))
                if not res.get("found"):
                    raise RuntimeError("outgoing bubble not observed")
                if res.get("isError"):
                    from review_notify import DefinitelyNotSent
                    raise DefinitelyNotSent("outgoing bubble carries is-error")
                return str(res["mid"])

            claimed = box.send_one(DESTINATION, scope, reply_id, transport)
            if claimed and scope == LEAD_SCOPE:
                parts = str(reply_id).split(":")
                if len(parts) >= 3:
                    try:
                        _mark_lead_reported(f"{parts[1]}:{parts[2]}")
                    except Exception:
                        pass
            item.update({"dry_run": False, "claimed": claimed,
                         "row": box.get(DESTINATION, scope, reply_id)})
            out.append(item)
    finally:
        box.close()
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="Operator private-chat command entry")
    ap.add_argument("mode", choices=("parse", "handle", "poll", "flush", "audit", "instructions", "enable", "status",
                                     "refresh-names", "rereport", "mark", "leads", "push-new", "confirm-pushed"))
    ap.add_argument("--text", default="")
    ap.add_argument("--peer", default=ALLOWED_PEER)
    ap.add_argument("--message-id", default="cli-1")
    ap.add_argument("--db", default=DB)
    ap.add_argument("--audit-db", default=AUDIT_DB)
    ap.add_argument("--outbox", default=OUTBOX)
    ap.add_argument("--cdp", default="http://127.0.0.1:9333")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--suffix", default="r2", help="with rereport: suffix of the new idempotency key")
    ap.add_argument("--label", default="", help="with rereport: prefix label such as 更正版")
    ap.add_argument("--who", default="", help="with mark: sender name or message id; empty = latest report batch")
    ap.add_argument("--send", action="store_true", help="with flush: really send (still only to the verified peer)")
    args = ap.parse_args()

    if args.mode == "push-new":
        print(json.dumps(push_new_leads(args.db, args.outbox), ensure_ascii=False, indent=1))
        return 0

    if args.mode == "confirm-pushed":
        print(json.dumps(confirm_pushed(args.db), ensure_ascii=False, indent=1))
        return 0

    if args.mode == "mark":
        states = LeadStates()
        try:
            rep = mark_contacted(args.db, states, args.who)
        finally:
            states.close()
        print(json.dumps(rep, ensure_ascii=False, indent=1))
        return 0

    if args.mode == "leads":
        states = LeadStates()
        try:
            print(json.dumps(states.all_states(), ensure_ascii=False, indent=1))
        finally:
            states.close()
        return 0

    if args.mode == "refresh-names":
        print(json.dumps(refresh_group_names(args.cdp, args.db), ensure_ascii=False, indent=1))
        return 0

    if args.mode == "rereport":
        names = load_group_names()
        payload = render_targets(candidate_rows(args.db), live_names=names, label=args.label or None)
        key = f"cmd:{ALLOWED_PEER}:{args.message_id}-{args.suffix}"
        box = NotificationOutbox(args.outbox)
        try:
            created = box.enqueue(DESTINATION, REPLY_SCOPE, key, payload)
            row = box.get(DESTINATION, REPLY_SCOPE, key)
        finally:
            box.close()
        print(json.dumps({"created": created, "key": key, "row": row, "payload": payload},
                         ensure_ascii=False, indent=1))
        return 0

    if args.mode == "enable":
        print(json.dumps(enable_entry(), ensure_ascii=False, indent=1))
        return 0

    if args.mode == "status":
        print(json.dumps({"enabled": entry_enabled(), "marker": str(ENABLE_MARKER),
                          "group_send_enabled": GROUP_SEND_ENABLED,
                          "destination": DESTINATION, "allowed_peer": ALLOWED_PEER,
                          "candidates": len(candidate_rows(args.db)),
                          "lead_states": (lambda st: {k: sum(1 for v in st.values() if v.get("status") == k) for k in ("reported", "contacted", "ignored")})(LeadStates().all_states()),
                          "queued_instructions": len(CommandStore(args.audit_db).instructions())},
                         ensure_ascii=False, indent=1))
        return 0

    if args.mode == "parse":
        print(json.dumps(parse(args.text).__dict__, ensure_ascii=False, indent=1))
        return 0

    if args.mode == "handle":
        store = None if args.dry_run else CommandStore(args.audit_db)
        try:
            res = handle(args.text, args.peer, args.message_id, args.db, args.dry_run, store)
        finally:
            if store:
                store.close()
        print(json.dumps(res, ensure_ascii=False, indent=1))
        return 0 if res.get("allowed") else 4

    if args.mode == "poll" and not args.dry_run and not entry_enabled():
        print("refused: entry not enabled; run `command_entry.py enable` first", file=sys.stderr)
        return 5

    if args.mode == "poll":
        store = CommandStore(args.audit_db)
        try:
            report = poll_once(args.cdp, store, args.db, args.dry_run)
            for r in report.get("results", []):
                if args.dry_run:
                    continue
                if should_ack(r):
                    queue_ack(r.get("message_id", "unknown"), outbox=args.outbox)
                if r.get("reply"):
                    queue_reply(store, r.get("message_id", "unknown"), r["reply"], args.outbox)
        finally:
            store.close()
        print(json.dumps(report, ensure_ascii=False, indent=1))
        return 0

    if args.mode == "flush":
        if args.send and not entry_enabled():
            print("refused: entry not enabled; run `command_entry.py enable` first", file=sys.stderr)
            return 5
        print(json.dumps(flush_replies(args.cdp, args.outbox, args.send, not args.send), ensure_ascii=False, indent=1))
        return 0

    if args.mode == "audit":
        store = CommandStore(args.audit_db)
        try:
            print(json.dumps(store.audit_rows(), ensure_ascii=False, indent=1))
        finally:
            store.close()
        return 0

    store = CommandStore(args.audit_db)
    try:
        print(json.dumps(store.instructions(), ensure_ascii=False, indent=1))
    finally:
        store.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
