"""Independent, read-only CCmax supplier discovery over the shared message store."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import os
import jev_prefilter
import uuid
import queue_prefilter
import hashlib
import html
import re
import sqlite3
from pathlib import Path

import command_entry as commands
import operator_notifications
import relay_review
from review_notify import NotificationOutbox
from review_round import adjacent_messages
from telegram_store import JEV_USAGE_SCHEMA, record_request, usage_tokens, SENDER_SCHEMA, public_username, sanitize_record, strip_credentials

SCOPE = "__upstream__"
DEFAULT_THRESHOLD = 0.50

CCMAX_TERMS = re.compile(r"(?i)(?:cc\s*max|ccmax|claude\s*code|claude\s*(?:api|中转|现签|号池)|兼容\s*claude)")
CCMAX_ACTION_TERMS = re.compile(r"(?i)(?:中转|现签|号池|供货|渠道|代理|转售|代发|注入|签名|rpm|并发|先用后付)")


def ccmax_related_text(text):
    """Return true only when text contains a CCmax/Claude relay signal plus a service signal.

    A bare model/API mention is intentionally insufficient: upstream discovery must retain
    evidence that a person is offering or discussing the relevant relay product.
    """
    value = str(text or "")
    return bool(CCMAX_TERMS.search(value) and CCMAX_ACTION_TERMS.search(value))


def profile_has_ccmax_evidence(db, sender_peer):
    """Check retained evidence before exposing legacy upstream profiles."""
    rows = db.execute("""SELECT r.evidence,q.payload_json FROM upstream_reviews r
        LEFT JOIN upstream_review_queue q USING(group_peer,message_id,sender_peer)
        WHERE r.sender_peer=? AND r.decision IN ('supplier','pending')""", (str(sender_peer),))
    for evidence, payload in rows:
        if ccmax_related_text(evidence):
            return True
        try:
            data = json.loads(payload or "{}")
        except (TypeError, ValueError):
            data = {}
        if ccmax_related_text(data.get("text")):
            return True
    return False

FIELDS = ("zero_injection", "signature_reuse", "client_limits", "rpm", "concurrency",
          "volume", "pool_relation", "traceability", "pool_management", "postpaid",
          "price", "unit", "minimum", "settlement")
FIELD_LABELS = {"zero_injection": "0 注入", "signature_reuse": "签名复用", "client_limits": "客户端限制",
                "rpm": "RPM", "concurrency": "并发", "volume": "供货量", "pool_relation": "号池来源",
                "traceability": "溯源能力", "pool_management": "号池管理", "postpaid": "先用后付",
                "price": "价格", "unit": "计费单位", "minimum": "最低采购量", "settlement": "结算方式"}

SCHEMA = jev_prefilter.SCHEMA + """
CREATE TABLE IF NOT EXISTS upstream_jev_cache (
 cache_key TEXT PRIMARY KEY, score REAL NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS upstream_review_queue (
 group_peer TEXT NOT NULL, message_id TEXT NOT NULL, sender_peer TEXT NOT NULL,
 score REAL, screened_at TEXT, payload_json TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending'
 CHECK(status IN ('pending','screened','reviewed')),
 attempts INTEGER NOT NULL DEFAULT 0, last_error TEXT NOT NULL DEFAULT '',
 created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
 PRIMARY KEY(group_peer,message_id,sender_peer));
CREATE TABLE IF NOT EXISTS upstream_reviews (
 group_peer TEXT NOT NULL, message_id TEXT NOT NULL, sender_peer TEXT NOT NULL,
 decision TEXT NOT NULL CHECK(decision IN ('supplier','pending','not_supplier')),
 relation TEXT NOT NULL, reason TEXT NOT NULL, evidence TEXT NOT NULL,
 details_json TEXT NOT NULL DEFAULT '{}', reviewed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
 PRIMARY KEY(group_peer,message_id,sender_peer));
CREATE TABLE IF NOT EXISTS upstream_profiles (
 sender_peer TEXT PRIMARY KEY, display_name TEXT NOT NULL DEFAULT '',
 decision TEXT NOT NULL, relation TEXT NOT NULL, current_details_json TEXT NOT NULL DEFAULT '{}',
 first_seen_at TEXT, last_seen_at TEXT, observe_until TEXT,
 updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS upstream_field_history (
 id INTEGER PRIMARY KEY AUTOINCREMENT, sender_peer TEXT NOT NULL, field TEXT NOT NULL,
 value TEXT NOT NULL, evidence TEXT NOT NULL, group_peer TEXT NOT NULL, group_name TEXT NOT NULL,
 message_id TEXT NOT NULL, message_time TEXT NOT NULL, source_kind TEXT NOT NULL DEFAULT 'group_self_report',
 created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS upstream_report_history (
 sender_peer TEXT NOT NULL, report_key TEXT NOT NULL UNIQUE,
 created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(sender_peer,report_key));
CREATE TABLE IF NOT EXISTS upstream_operator_note_queue (
 incoming_message_id TEXT PRIMARY KEY, sender_peer TEXT NOT NULL, content TEXT NOT NULL,
 source_kind TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending'
 CHECK(status IN ('pending','completed')), last_error TEXT NOT NULL DEFAULT '',
 created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE INDEX IF NOT EXISTS idx_upstream_profile_decision ON upstream_profiles(decision,last_seen_at);
"""


def _key(item):
    peer = str(item.get("sender_peer") or "").strip()
    if not peer or peer in {"unknown", "None"}:
        # Missing Telegram IDs must never merge unrelated users with the same display name.
        peer = f"unknown:{item.get('group_peer','')}:{item.get('message_id','')}"
    return str(item.get("group_peer") or ""), str(item.get("message_id") or ""), peer


def _score(result):
    if isinstance(result, (int, float)) and not isinstance(result, bool):
        score = float(result)
    else:
        answers = result.get("answers", result) if isinstance(result, dict) else {}
        node = answers.get("upstream_intent_score", answers.get("relevance", {})) if isinstance(answers, dict) else {}
        score = node.get("noul") if isinstance(node, dict) else node
        if isinstance(score, bool) or not isinstance(score, (int, float)):
            raise ValueError("JEV upstream score missing")
        score = float(score)
    if not 0 <= score <= 1:
        raise ValueError("JEV upstream score out of range")
    return score


class OutOfScopeEvidence(ValueError):
    """A valid quotation about an unrelated product cannot improve on retry."""


def _validate(verdict, item):
    if not isinstance(verdict, dict):
        raise ValueError("upstream verdict must be an object")
    decision = str(verdict.get("decision", "")).strip().lower()
    relation = str(verdict.get("relation", "unclear")).strip().lower()
    reason, evidence = verdict.get("reason"), verdict.get("evidence")
    allowed = {"supplier", "pending", "not_supplier"}
    if decision not in allowed or relation not in {"direct", "reseller", "referral", "unclear"}:
        raise ValueError("invalid upstream decision or relationship")
    if not isinstance(reason, str) or not reason.strip() or not isinstance(evidence, str) or not evidence.strip():
        raise ValueError("upstream verdict needs a reason and evidence")
    sources = [str(item.get("text") or ""), *(str(x) for x in item.get("context_before", [])),
               *(str(x) for x in item.get("context_after", []))]
    if decision == "supplier":
        sources = sources[:1]
    if not any(evidence in source for source in sources):
        raise ValueError("upstream evidence is not a literal group excerpt")
    if decision != "not_supplier" and item.get("group_peer") != "__operator__" and not ccmax_related_text("\n".join(sources)):
        raise OutOfScopeEvidence("upstream evidence is not CCmax-related")
    details = verdict.get("details") or {}
    if not isinstance(details, dict):
        raise ValueError("upstream details must be an object")
    clean = {}
    for field, raw in details.items():
        if field not in FIELDS:
            continue
        if isinstance(raw, dict):
            value = raw.get("value")
            excerpt = raw.get("evidence") or evidence
        else:
            value, excerpt = raw, evidence
        if value in (None, "", "unknown"):
            continue
        if not isinstance(value, (str, int, float, bool)) or not isinstance(excerpt, str):
            continue
        if any(excerpt and excerpt in source for source in sources):
            clean[field] = {"value": strip_credentials(str(value))[:300],
                            "evidence": strip_credentials(excerpt)[:700]}
    if decision == "supplier" and relation == "unclear":
        decision = "pending"
    return {"decision": decision, "relation": relation, "reason": strip_credentials(reason.strip())[:500],
            "evidence": strip_credentials(evidence.strip())[:1000], "details": clean}


def _contact_priority(profile):
    details = profile.get("details", {})

    def known_condition(field, positive, negative):
        entry = details.get(field)
        if not isinstance(entry, dict) or not entry.get("value"):
            return 1  # Unknown stays neutral; it is not treated as a failure.
        value = str(entry["value"]).casefold()
        compact = re.sub(r"\s+", "", value)
        if any(word.casefold() in compact for word in positive):
            return 2
        if any(word in value for word in negative):
            return 0
        return 1

    concurrency = details.get("concurrency", {})
    concurrency_value = str(concurrency.get("value") or "") if isinstance(concurrency, dict) else ""
    concurrency_numbers = [int(value.replace(",", "")) for value in re.findall(r"\d[\d,]*", concurrency_value)]
    return (
        known_condition("zero_injection", ("0注入", "zero", "无注入", "不注入"), ("注入",)),
        known_condition("signature_reuse", ("现签", "不复用", "不重复", "独立"), ("复用", "重复")),
        known_condition("client_limits", ("不限", "无限制", "不限制"), ("限制",)),
        known_condition("volume", ("大量", "大批", "海量", "不限量", "万", "百万"), ("少量",)),
        max(concurrency_numbers, default=-1),
        known_condition("pool_relation", ("自营", "自有"), ("外接", "第三方")),
        known_condition("traceability", ("可溯源", "可追溯", "全链路"), ("不可溯源",)),
        known_condition("pool_management", ("可管理", "自主管理", "完善"), ("无管理",)),
        known_condition("postpaid", ("先用后付", "后付"), ("预付",)),
    )


def _safe(value, limit=100):
    return html.escape(strip_credentials(value)[:limit])


def _source_link(item):
    handle = public_username(item.get("group_handle")) or public_username(item.get("group_peer"))
    mid = str(item.get("message_id") or "")
    if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{3,31}", handle) and mid.isdecimal():
        return f"https://t.me/{handle}/{mid}"
    return ""


def _source_line(item):
    stamp = item.get("message_time") or item.get("time") or ""
    if not item.get("message_time") and stamp:
        stamp = commands.beijing(stamp)
    stamp = _safe(stamp or "时间未知", 64)
    url = _source_link(item)
    if url:
        return f'🔗 <a href="{url}">打开原消息</a>　｜　{stamp}'
    group = _safe(item.get("group_name") or "来源群未知", 100)
    return f"来源 <code>{group}</code>　｜　{stamp}"


def _priority_rpm(profile):
    entry = profile.get("details", {}).get("rpm", {})
    if not isinstance(entry, dict):
        return False
    # @ADR-0006：重点标签需要单渠道、单模型的明确自述；并发数、总量和无范围 RPM 都不能代替。
    text = str(entry.get("evidence") or entry.get("value") or "")
    if not all(re.search(pattern, text, re.I) for pattern in (
            r"单(?:个)?(?:渠道|通道)|每(?:个)?(?:渠道|通道)", r"单(?:个)?模型|每(?:个)?模型")):
        return False
    text = text.replace(",", "")
    matches = re.findall(r"(?i)(\d+(?:\.\d+)?)\s*(k|万)?\s*RPM|RPM\s*[:：=≥]?\s*(\d+(?:\.\d+)?)\s*(k|万)?", text)
    return any(float(a or c) * ({"k": 1000, "万": 10000}.get((b or d).lower(), 1)) >= 2000
               for a, b, c, d in matches) and not re.search(r"低于|不足|不到|小于|少于|未到|<|≤|上限|最多|最高|最大|不高于|不大于|不超过|无法|不能|非单|不是|不支持|达不到|不满|合计|总计", text)


def _quote(item):
    evidence = str(item.get("evidence") or "")
    text = str(item.get("text") or "")
    # Context may belong to another speaker. Never present it as this person's own quote.
    source = evidence if evidence and (not text or evidence in text) else text
    needles = ("0注入", "0 注入", "零注入", "现签", "不复用", "不限客户端", "先用后付", "RPM", "自营", "价格", "CCmax")
    windows = [source[max(0, pos - 6):max(0, pos - 6) + 40]
               for word in needles if (pos := source.casefold().find(word.casefold())) >= 0]
    quote = max(windows, key=lambda s: sum(word.casefold() in s.casefold() for word in needles), default=source[:40])
    # Redaction is retained, but must never masquerade as literal original evidence.
    if strip_credentials(quote) != quote or re.search(r"\[(?:credential|email|phone|telegram-[a-z]+)\]", quote):
        return ""
    return quote


def _identity(profile, items):
    display = _safe(profile.get("display_name") or "未知用户", 80)
    username = public_username(profile.get("username"))
    name = f'<a href="https://t.me/{username}">{display}</a>' if username else display
    account = f"<code>@{username}</code>" if username else "无公开用户名"
    groups = list(dict.fromkeys(_safe(row.get("group_name") or "来源群未知", 80) for row in items))
    group_line = "、".join(f"<code>{group}</code>" for group in groups[:3])
    if len(groups) > 3:
        group_line += f" 等 {len(groups)} 个群"
    return [f"👤 用户　{name}", f"🆔 账号　{account}", f"👥 群聊　{group_line}"]


def _attribution(items):
    kinds = {item.get("source_kind", "group_self_report") for item in items}
    if kinds == {"user_verified"}:
        return "用户明确表示已测试，仅所补充的项目按用户已验证记录。"
    if "user_verified" in kinds:
        return "含用户已验证的补充；其余为对方自述，尚未验证。"
    if "operator_provided_unverified" in kinds:
        return "用户提供的对方自述，尚未验证。"
    return "群内自述，尚未验证。"


def _format_card(profile, items, changed_fields=None):
    items = items or [{}]
    if changed_fields is not None:
        if changed_fields:
            sources = {(entry.get('group_peer'), entry.get('message_id')) for entry in changed_fields.values()}
            items = [item for item in items if (item.get('group_peer'), str(item.get('message_id'))) in sources] or items
        body = ["<b>🔵 上游更新</b>", "", *_identity(profile, items), "", "───────────────", ""]
        for field, entry in changed_fields.items():
            value = _safe(entry.get("value"), 100)
            previous = entry.get("previous_value")
            label = FIELD_LABELS.get(field, field)
            if previous:
                label += "变更"
                if field == "price":
                    # Compare only a single numeric value with matching units. Ambiguous prices stay a generic change.
                    old_number = re.fullmatch(r"\s*(\d+(?:\.\d+)?)([^\d]*)", str(previous))
                    new_number = re.fullmatch(r"\s*(\d+(?:\.\d+)?)([^\d]*)", str(entry["value"]))
                    if old_number and new_number and old_number[2] == new_number[2] and float(new_number[1]) < float(old_number[1]):
                        label = "价格下调"
                body.append(f"<b>{label}</b>　{_safe(previous, 100)} → {value}")
            else:
                body.append(f"<b>新增条件</b>　{FIELD_LABELS.get(field, field)} · {value}")
        if not changed_fields:
            body.append("供货身份或关系有新证据，待核实。")
            body.append(_safe(items[-1].get("reason") or "", 100))
        body.extend(["", _attribution(items)])
        sources = list(dict.fromkeys(_source_line(item) for item in items))
        body.extend(sources[-3:])
        return "\n".join(body)
    supplier = profile["decision"] == "supplier"
    title = "🟢 上游供货" if supplier else "🟡 潜在上游 · 待判断"
    if supplier and _priority_rpm(profile):
        title += " · 重点关注"
    body = [f"<b>{title}</b>", "", *_identity(profile, items), "", "───────────────", ""]
    details = profile.get("details", {})
    highlights = [(field, entry) for field, entry in details.items() if field in (
        "zero_injection", "signature_reuse", "client_limits", "rpm", "volume", "concurrency") and entry.get("value")]
    highlights.sort(key=lambda pair: FIELDS.index(pair[0]))
    if highlights:
        body.append("<b>" + " · ".join(f"{FIELD_LABELS[field]} {_safe(entry['value'], 65)}" for field, entry in highlights[:4]) + "</b>")
    other = [(field, entry) for field, entry in details.items() if field not in {f for f, _ in highlights[:4]} and entry.get("value")]
    if other:
        body.append(" · ".join(f"{FIELD_LABELS[field]} {_safe(entry['value'], 65)}" for field, entry in other[:3]))
    reason = next((row.get("reason") for row in reversed(items) if row.get("reason")), "供货信息待核实")
    body.extend([_safe(" ".join(str(reason).split()), 95), _attribution(items)])
    selected = max(items, key=lambda row: (sum(word in str(row.get("evidence") or "") for word in ("现签", "注入", "RPM", "不复用", "先用后付")), str(row.get("time") or "")))
    quote = _quote(selected)
    if quote:
        body.extend(["", "💬「" + html.escape(quote) + "」"])
    body.extend(["", _source_line(selected)])
    return "\n".join(body)


def _split_report(text, limit=3500):
    from telegram_html import chunks
    # Reserve the part number. Keep complete cards together, reopening HTML only on long cards.
    limit -= 24
    blocks = []
    for section in re.split(r"\n\n(?=<b>[🟢🟡🔵])", str(text)):
        blocks.extend([section] if len(section) <= limit else chunks(section, limit))
    parts, current = [], ""
    for block in blocks:
        candidate = current + ("\n\n" if current else "") + block
        if current and len(candidate) > limit:
            parts.append(current)
            current = block
        else:
            current = candidate
    if current:
        parts.append(current)
    parts = parts or ["上游线索暂无可展示内容。"]
    if len(parts) > 1:
        total = len(parts)
        parts = [f"第 {index}/{total} 部分\n{part}" for index, part in enumerate(parts, 1)]
    return parts


class UpstreamPipeline:
    """Independent queue and identity profiles; raw Telegram messages stay shared.

    # @ADR-0006：共享采集、独立队列和账号档案，防止下游 processed 状态影响上游分析。
    """
    def __init__(self, db: str | Path, outbox: str | Path, *, threshold=DEFAULT_THRESHOLD,
                 allowed_groups=None, exact_peers=False):
        self.exact_peers = exact_peers
        self.db_path, self.outbox, self.threshold = str(db), str(outbox), float(threshold)
        self.allowed_groups = None if allowed_groups is None else {str(value).lstrip("@").casefold() for value in allowed_groups}
        self.db = sqlite3.connect(self.db_path, timeout=10)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA busy_timeout=10000")
        self.db.executescript(SCHEMA + SENDER_SCHEMA + JEV_USAGE_SCHEMA)
        if not any(row[1] == 'screened_at' for row in self.db.execute('PRAGMA table_info(upstream_review_queue)')):
            with self.db:
                self.db.execute('BEGIN IMMEDIATE')
                if not any(row[1] == 'screened_at' for row in self.db.execute('PRAGMA table_info(upstream_review_queue)')):
                    self.db.execute('ALTER TABLE upstream_review_queue ADD COLUMN screened_at TEXT')
                    self.db.execute('UPDATE upstream_review_queue SET screened_at=updated_at WHERE score IS NOT NULL')

        queue_prefilter.install(self.db, 'upstream_review_queue')

    def close(self):
        self.db.close()

    def status(self):
        scope, params = self._scope('q.group_peer', 'g.handle')
        counts = dict(self.db.execute("""SELECT
            count(*) FILTER (WHERE q.status='pending') AS pending,
            count(*) FILTER (WHERE q.status='screened' AND q.last_error<>'expired_7d') AS screened,
            count(*) FILTER (WHERE q.last_error='expired_7d') AS expired,
            count(*) FILTER (WHERE q.status='reviewed') AS reviewed,
            count(*) FILTER (WHERE q.status='pending' AND q.last_error<>'') AS failed,
            count(*) FILTER (WHERE q.status='pending' AND q.score IS NULL AND q.local_screen=0) AS local_pending,
            count(*) FILTER (WHERE q.status='pending' AND q.score IS NULL AND q.local_screen=1) AS ready,
            count(*) FILTER (WHERE q.status='pending' AND q.score IS NOT NULL) AS review_pending,
            count(*) FILTER (WHERE q.local_screen=2) AS local_skipped,
            count(*) FILTER (WHERE q.local_screen=3) AS jev_reused
            FROM upstream_review_queue q LEFT JOIN groups g USING(group_peer) WHERE 1""" + scope, params).fetchone())
        counts["priority_mode"] = jev_prefilter.enabled(self.db, "upstream")
        counts["profiles"] = self.db.execute("SELECT COUNT(*) FROM upstream_profiles").fetchone()[0]
        counts["suppliers"] = self.db.execute("SELECT COUNT(*) FROM upstream_profiles WHERE decision='supplier'").fetchone()[0]
        counts["observing"] = counts["profiles"] - counts["suppliers"]
        counts["screened_24h"], counts["reviewed_24h"] = self.db.execute("""
            SELECT COUNT(CASE WHEN screened_at>=datetime('now','-1 day') THEN 1 END),
                   COUNT(CASE WHEN status='reviewed' AND updated_at>=datetime('now','-1 day') THEN 1 END)
            FROM upstream_review_queue""").fetchone()
        return counts

    def _username(self, peer):
        row = self.db.execute("SELECT username FROM telegram_sender_names WHERE sender_peer=?", (peer,)).fetchone()
        return public_username(row[0]) if row else ""

    def report(self, decision=None, limit=30, sender_peer=None):
        relay_review.refresh_profiles(self.db)
        sql = "SELECT * FROM upstream_profiles"
        params = []
        if decision:
            sql += " WHERE decision=?"
            params.append(decision)
        if sender_peer is not None:
            sql += " AND sender_peer=?" if decision else " WHERE sender_peer=?"
            params.append(str(sender_peer))
        rows = self.db.execute(sql + " ORDER BY last_seen_at DESC", params).fetchall()
        if not rows:
            return "当前没有上游线索记录。"
        output = []
        profiles = []
        for row in rows:
            profile = dict(row)
            profile["details"] = json.loads(profile.pop("current_details_json") or "{}")
            profile["username"] = self._username(profile["sender_peer"])
            if relay_review.is_hidden(self.db, profile["sender_peer"],
                                      profile.get("display_name"), profile["username"]):
                continue
            if not profile_has_ccmax_evidence(self.db, profile["sender_peer"]):
                continue
            profiles.append(profile)
        profiles.sort(key=_contact_priority, reverse=True)
        for profile in profiles[:int(limit)]:
            peer = profile["sender_peer"]
            reports = self.db.execute("""SELECT r.reason,r.evidence,q.payload_json FROM upstream_reviews r
                JOIN upstream_review_queue q USING(group_peer,message_id,sender_peer)
                WHERE r.sender_peer=? AND r.decision!='not_supplier' ORDER BY r.reviewed_at DESC LIMIT 10""", (peer,)).fetchall()
            items = []
            for hit in reports:
                payload = json.loads(hit["payload_json"])
                items.append({**payload, "reason": hit["reason"], "evidence": hit["evidence"]})
            notes = self.db.execute("""SELECT r.reason,r.evidence,n.content,n.source_kind,n.created_at
                FROM upstream_reviews r JOIN upstream_operator_note_queue n
                  ON n.incoming_message_id=r.message_id AND n.sender_peer=r.sender_peer
                WHERE r.group_peer='__operator__' AND r.sender_peer=? ORDER BY r.reviewed_at DESC LIMIT 10""",
                                    (profile["sender_peer"],)).fetchall()
            for note in notes:
                items.append({"group_peer": "__operator__", "message_id": "", "group_name": "运营提供材料",
                              "message_time": note["created_at"], "text": note["content"],
                              "source_kind": note["source_kind"], "reason": note["reason"],
                              "evidence": note["evidence"]})
            if items:
                output.append(_format_card(profile, items))
        return "\n\n".join(output)

    def process_batch(self, items, *, classify, review, limit=50, workers=1, strict_peers=()):
        """Persist first, retry failures later, and enqueue only evidence-backed cards."""
        for raw in items:
            if not str(raw.get("text") or "").strip():
                continue
            item = dict(raw)
            item["sender_peer"] = _key(item)[2]
            item["group_handle"] = public_username(item.get("group_handle"))
            key = _key(item)
            self.db.execute("INSERT OR IGNORE INTO upstream_review_queue(group_peer,message_id,sender_peer,payload_json) VALUES(?,?,?,?)",
                            (*key, json.dumps(sanitize_record(item), ensure_ascii=False)))
        self.db.commit()
        scope, params = self._scope("q.group_peer", "g.handle")
        skipped = queue_prefilter.sweep(self.db, upstream=True, scope=scope, params=params, strict_peers=strict_peers)
        queue_prefilter.expire_backlog(self.db, upstream=True, scope=scope, params=params)
        # @ADR-0006：反复失败的旧消息不能占满整批，同时给到期重试留出位置。
        limit = max(0, int(limit))
        pending = ("SELECT q.* FROM upstream_review_queue q LEFT JOIN groups g USING(group_peer) "
                   "WHERE q.status='pending' AND (q.local_screen=1 OR q.score IS NOT NULL) " + scope)
        depth = self.db.execute("SELECT count(*) FROM (" + pending.replace('SELECT q.*', 'SELECT 1') +
                                " AND q.score IS NULL AND (q.last_error='' OR q.updated_at<=datetime('now','-60 seconds')) LIMIT ?)",
                                (*params, jev_prefilter.HIGH_WATER)).fetchone()[0]
        priority = jev_prefilter.priority_mode(self.db, 'upstream', depth)
        fresh = self.db.execute(pending + " AND q.last_error='' ORDER BY q.created_at,q.rowid LIMIT ?",
                                (*params, limit)).fetchall()
        retry_limit = max(limit - len(fresh), limit // 5)
        retries = self.db.execute(pending + " AND q.last_error<>'' AND q.updated_at<=datetime('now','-60 seconds') "
                                  "ORDER BY q.updated_at,q.rowid LIMIT ?", (*params, retry_limit)).fetchall()
        available = limit - len(retries)
        if priority and available:
            recent = self.db.execute(pending + " AND q.last_error='' ORDER BY q.rowid DESC LIMIT ?",
                                     (*params, jev_prefilter.WINDOW)).fetchall()
            fresh = jev_prefilter.prioritize(fresh, recent, available,
                                              lambda r: json.loads(r['payload_json'])['text'])
        rows = retries + fresh[:available]
        completed = []
        failed = 0

        # @ADR-0006：联网时不占共享库写锁；并行请求只返回结果，按消息顺序串行保存档案。
        def evaluate(task):
            item, score, future = task
            joint_hit = False
            try:
                if future is not None:
                    response = future.result()
                    score = _score(response)
                    joint_hit = isinstance(response, dict) and response.get('joint_cached', False)
                verdict = None
                if score is not None and score > self.threshold:
                    if not item.get("context_before") and not item.get("context_after"):
                        # 仅复核时读取邻近消息，不为每条闲聊重复保存 40 条上下文。
                        with closing(sqlite3.connect(self.db_path, timeout=10)) as reader:
                            before, after = adjacent_messages(reader, item["group_peer"], item["message_id"])
                        item.update(context_before=sanitize_record(before), context_after=sanitize_record(after))
                    answer = review(item)
                    try:
                        verdict = _validate(answer, item)
                    except OutOfScopeEvidence:
                        # 不相关的有效原话结束本次筛选，不生成档案。网络故障和缺失证据仍可重试。
                        return item, score, None, "", joint_hit
                return item, score, verdict, "", joint_hit
            except Exception as exc:
                return item, score, None, strip_credentials(f"{type(exc).__name__}: {exc}")[:500], joint_hit

        tasks, keys, futures = [], [], {}
        shared = set()
        reused = 0
        model = os.getenv('TYPESAFE_MODEL', 'jev-latest')
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for row in rows:
                item = json.loads(row['payload_json'])
                score = row['score']
                key = future = None
                if score is None:
                    day = str(item.get('time') or row['created_at'])[:10]
                    key = jev_prefilter.repeat_key(item, 'upstream', model, day)
                    if key:
                        # 旧上游队列未复制原消息的提及和上下文。复用前也要检查原记录。
                        original = self.db.execute("""SELECT mentions_json,context_json FROM messages
                            WHERE group_peer=? AND message_id=? AND sender_peer=?""", _key(item)).fetchone()
                        if original and any(json.loads(value) for value in original):
                            key = None
                    cached = key and self.db.execute(
                        'SELECT score FROM upstream_jev_cache WHERE cache_key=?', (key,)).fetchone()
                    if cached:
                        score = cached[0]
                        shared.add(len(tasks))
                    elif key in futures:
                        future = futures[key]
                        shared.add(len(tasks))
                    else:
                        future = pool.submit(classify, item)
                        if key:
                            futures[key] = future
                tasks.append((item, score, future))
                keys.append(key)
            outcomes = list(pool.map(evaluate, tasks))
        with self.db:
            self.db.executemany('INSERT OR IGNORE INTO upstream_jev_cache(cache_key, score) VALUES(?,?)',
                                [(k, result[1]) for k, result in zip(keys, outcomes) if k and result[1] is not None])
            for index, (row, (item, score, verdict, error, joint_hit)) in enumerate(zip(rows, outcomes)):
                future = tasks[index][2]
                if future is not None and index not in shared and not future.exception():
                    response = future.result()
                    if isinstance(response, dict) and 'joint_cached' not in response and isinstance(response.get('usage'), dict):
                        record_request(self.db, 'up:' + uuid.uuid4().hex, item['group_peer'], 'up',
                                       response.get('model') or model, *usage_tokens(response['usage']))
                did_reuse = bool(joint_hit or (index in shared and score is not None))
                reused += int(did_reuse)
                key = (row["group_peer"], row["message_id"], row["sender_peer"])
                self.db.execute("UPDATE upstream_review_queue SET attempts=attempts+1,score=?,last_error=?,"
                                "local_screen=CASE WHEN ? THEN 3 ELSE local_screen END,"
                                "screened_at=CASE WHEN ? IS NOT NULL THEN COALESCE(screened_at,CURRENT_TIMESTAMP) END,"
                                "updated_at=CURRENT_TIMESTAMP WHERE group_peer=? AND message_id=? AND sender_peer=?",
                                (score, error, did_reuse, score, *key))
                if error:
                    failed += 1
                elif verdict is None:
                    self.db.execute("UPDATE upstream_review_queue SET status='screened' WHERE group_peer=? AND message_id=? AND sender_peer=?", key)
                else:
                    changed, material_update = self._save_review(key, item, verdict)
                    completed.append((key[2], item, verdict, changed, material_update))
        try:
            queued = self._queue_reports(completed)
        except Exception as exc:
            # The review is durable, but leave its queue row retryable if outbox
            # insertion fails. Already inserted parts use deterministic keys.
            error = strip_credentials(f"report enqueue: {type(exc).__name__}: {exc}")[:500]
            for _, item, *_ in completed:
                key = _key(item)
                self.db.execute("UPDATE upstream_review_queue SET status='pending',last_error=?,updated_at=CURRENT_TIMESTAMP WHERE group_peer=? AND message_id=? AND sender_peer=?",
                                (error, *key))
            self.db.commit()
            failed += len(completed)
            queued = 0
        return {"screened": len(rows), "reviewed": len(completed), "failed": failed,
                "local_skipped": skipped, "jev_reused": reused, "queued": queued, "status": self.status()}

    def _scope(self, peer, handle):
        if self.allowed_groups is None:
            return "", []
        if not self.allowed_groups:
            return " AND 0", []
        slots = ",".join("?" for _ in self.allowed_groups)
        if self.exact_peers:
            return f" AND lower(ltrim({peer},'@')) IN ({slots})", sorted(self.allowed_groups)
        return (f" AND (lower(ltrim({peer},'@')) IN ({slots}) OR lower(ltrim({handle},'@')) IN ({slots}))",
                sorted(self.allowed_groups) * 2)

    def pull_shared_messages(self, limit=50, *, quiet=0, max_wait=0):
        scope, params = self._scope("m.group_peer", "g.handle")
        # gotd 提供 Unix 秒，旧记录用 ISO；补读时间不能把过期消息变成新消息。
        sql = """SELECT m.group_peer,m.message_id,m.sender_peer,m.sender,
            COALESCE(datetime(m.message_time,'unixepoch'),datetime(m.message_time),datetime(m.collected_at)) AS sent_at,
            (julianday('now')-julianday(m.collected_at))*86400 AS age,
            m.text,m.source_file,g.group_name,g.handle FROM messages m LEFT JOIN groups g USING(group_peer)
            LEFT JOIN upstream_review_queue q ON q.group_peer=m.group_peer AND q.message_id=m.message_id
              AND q.sender_peer=CASE WHEN COALESCE(trim(m.sender_peer),'') IN ('','None','unknown')
                THEN 'unknown:'||m.group_peer||':'||m.message_id ELSE trim(m.sender_peer) END
            WHERE q.message_id IS NULL AND m.text<>'' AND sent_at>=datetime('now','-7 days')
            """ + scope + " ORDER BY sent_at DESC, m.rowid DESC LIMIT ?"
        rows = self.db.execute(sql, (*params, int(limit))).fetchall()
        if quiet and rows and len(rows) < limit:
            ages = [row["age"] or 0 for row in rows]
            if min(ages) < quiet and max(ages) < max_wait:
                return []
        return [{"group_peer": row["group_peer"], "message_id": row["message_id"],
                 "sender_peer": row["sender_peer"], "sender": row["sender"],
                 "message_time": commands.beijing(row["sent_at"] + "+00:00"), "time": row["sent_at"] + "+00:00",
                 "group_name": row["group_name"] or row["group_peer"], "group_handle": row["handle"] or "", "text": row["text"],
                 "source_file": row["source_file"]} for row in reversed(rows)]

    def queue_operator_note(self, incoming_message_id, account, content, *, user_verified=False):
        account = str(account or "").strip()
        if not account or not str(content or "").strip():
            return {"queued": False, "reason": "missing_account_or_content"}
        if account.startswith('@'):
            matches = self.db.execute('''SELECT sender_peer FROM upstream_profiles JOIN telegram_sender_names
                USING(sender_peer) WHERE username=? COLLATE NOCASE''', (account[1:],)).fetchall()
        elif account.isdecimal():
            numbered = self.db.execute("SELECT 1 FROM sqlite_master WHERE name='operator_people'").fetchone()
            if numbered and len(account) <= 18 and (account.startswith('0') or len(account) < 5):
                matches = self.db.execute('''SELECT sender_peer FROM upstream_profiles JOIN operator_people
                    USING(sender_peer) WHERE number=?''', (int(account),)).fetchall()
            else:
                matches = self.db.execute('SELECT sender_peer FROM upstream_profiles WHERE sender_peer=?',
                                          (account,)).fetchall()
        else:
            matches = self.db.execute('SELECT sender_peer FROM upstream_profiles WHERE display_name=? COLLATE NOCASE',
                                      (account,)).fetchall()
        if len(matches) != 1:
            return {"queued": False, "reason": "account_not_found_or_ambiguous"}
        source_kind = "user_verified" if user_verified else "operator_provided_unverified"
        from telegram_store import strip_credentials
        content = strip_credentials(str(content).strip())[:5000]
        cur = self.db.execute("INSERT OR IGNORE INTO upstream_operator_note_queue(incoming_message_id,sender_peer,content,source_kind) VALUES(?,?,?,?)",
                              (str(incoming_message_id), matches[0]["sender_peer"], content, source_kind))
        self.db.commit()
        return {"queued": cur.rowcount == 1, "reason": "queued" if cur.rowcount else "already_queued",
                "sender_peer": matches[0]["sender_peer"]}

    def process_operator_notes(self, *, review, limit=5):
        rows = self.db.execute("SELECT * FROM upstream_operator_note_queue WHERE status='pending' "
                               "AND (last_error='' OR updated_at<=datetime('now','-60 seconds')) "
                               "ORDER BY created_at LIMIT ?",
                               (int(limit),)).fetchall()
        completed = failed = 0
        report_items = []
        for row in rows:
            key = ("__operator__", row["incoming_message_id"], row["sender_peer"])
            profile = self.db.execute("SELECT display_name FROM upstream_profiles WHERE sender_peer=?",
                                      (row["sender_peer"],)).fetchone()
            item = {"group_peer": key[0], "message_id": key[1], "sender_peer": key[2],
                    "sender": profile[0] if profile else key[2], "group_name": "运营提供材料",
                    "time": row["created_at"], "message_time": row["created_at"], "text": row["content"],
                    "context_before": [], "context_after": [], "source_kind": row["source_kind"]}
            try:
                verdict = _validate(review(item), item)
                changed, material_update = self._save_review(key, item, verdict)
                report_items.append((key[2], item, verdict, changed, material_update))
            except Exception as exc:
                self.db.execute("UPDATE upstream_operator_note_queue SET last_error=?,updated_at=CURRENT_TIMESTAMP WHERE incoming_message_id=?",
                                (strip_credentials(f"{type(exc).__name__}: {exc}")[:500], row["incoming_message_id"]))
                failed += 1
        self.db.commit()
        if report_items:
            try:
                self._queue_reports(report_items)
                for _, item, *_ in report_items:
                    self.db.execute("UPDATE upstream_operator_note_queue SET status='completed',last_error='' WHERE incoming_message_id=?",
                                    (item["message_id"],))
                completed = len(report_items)
            except Exception as exc:
                error = strip_credentials(f"report enqueue: {type(exc).__name__}: {exc}")[:500]
                for _, item, *_ in report_items:
                    self.db.execute("UPDATE upstream_operator_note_queue SET last_error=?,updated_at=CURRENT_TIMESTAMP WHERE incoming_message_id=?",
                                    (error, item["message_id"]))
                failed += len(report_items)
        self.db.commit()
        return {"completed": completed, "failed": failed, "pending": self.db.execute(
            "SELECT COUNT(*) FROM upstream_operator_note_queue WHERE status='pending'").fetchone()[0]}

    def _save_review(self, key, item, verdict):
        now = item.get("time") or ""
        old_review = self.db.execute("SELECT decision,relation,evidence FROM upstream_reviews WHERE sender_peer=? ORDER BY rowid DESC LIMIT 1", (key[2],)).fetchone()
        self.db.execute("INSERT OR REPLACE INTO upstream_reviews(group_peer,message_id,sender_peer,decision,relation,reason,evidence,details_json) VALUES(?,?,?,?,?,?,?,?)",
                        (*key, verdict["decision"], verdict["relation"], verdict["reason"], verdict["evidence"], json.dumps(verdict["details"], ensure_ascii=False)))
        self.db.execute("UPDATE upstream_review_queue SET status='reviewed',last_error='' WHERE group_peer=? AND message_id=? AND sender_peer=?", key)
        if verdict["decision"] == "not_supplier":
            return {}, False
        old = self.db.execute("SELECT * FROM upstream_profiles WHERE sender_peer=?", (key[2],)).fetchone()
        previous = json.loads(old["current_details_json"] or "{}") if old else {}
        current = dict(previous)
        changed = {}
        for field, entry in verdict["details"].items():
            if current.get(field, {}).get("value") != entry["value"]:
                source_kind = item.get("source_kind") or "group_self_report"
                sourced = {**entry, "group_peer": key[0], "group_name": item.get("group_name") or key[0],
                           "message_id": key[1], "time": now, "source_kind": source_kind}
                if now >= current.get(field, {}).get("time", ""):
                    changed[field] = {**sourced, "previous_value": current.get(field, {}).get("value")}
                    current[field] = sourced
                self.db.execute("INSERT INTO upstream_field_history(sender_peer,field,value,evidence,group_peer,group_name,message_id,message_time,source_kind) VALUES(?,?,?,?,?,?,?,?,?)",
                                (key[2], field, entry["value"], entry["evidence"], key[0], item.get("group_name") or key[0], key[1], now,
                                 source_kind))
        decision = verdict["decision"] if verdict["decision"] != "not_supplier" else (old["decision"] if old else "not_supplier")
        older = bool(old and now < old["last_seen_at"])
        first = min(old["first_seen_at"], now) if old else now
        self.db.execute("""INSERT INTO upstream_profiles(sender_peer,display_name,decision,relation,current_details_json,
            first_seen_at,last_seen_at,observe_until) VALUES(?,?,?,?,?,?,?,datetime('now','+7 days'))
            ON CONFLICT(sender_peer) DO UPDATE SET display_name=excluded.display_name,
            decision=CASE WHEN upstream_profiles.decision='supplier' AND excluded.decision='pending'
                          THEN upstream_profiles.decision ELSE excluded.decision END,
            first_seen_at=excluded.first_seen_at,
            relation=CASE WHEN excluded.last_seen_at < upstream_profiles.last_seen_at OR excluded.relation='unclear' THEN upstream_profiles.relation ELSE excluded.relation END,
            current_details_json=excluded.current_details_json,last_seen_at=max(upstream_profiles.last_seen_at,excluded.last_seen_at),
            observe_until=datetime('now','+7 days'),updated_at=CURRENT_TIMESTAMP""",
            (key[2], strip_credentials(item.get("sender") or ""), decision, verdict["relation"],
             json.dumps(current, ensure_ascii=False), first, now))
        material_update = (old_review is None
                           or (old_review["decision"] != "supplier" and verdict["decision"] == "supplier")
                           or (verdict["relation"] != "unclear" and old_review["relation"] != verdict["relation"]))
        return changed, material_update and (not older or (old["decision"] != "supplier" and decision == "supplier"))

    def _queue_reports(self, completed):
        by_sender = {}
        for peer, item, verdict, changed, material_update in completed:
            if verdict["decision"] == "not_supplier":
                continue
            profile_row = self.db.execute("SELECT * FROM upstream_profiles WHERE sender_peer=?", (peer,)).fetchone()
            profile = dict(profile_row)
            profile["username"] = self._username(peer)
            profile["details"] = json.loads(profile.pop("current_details_json") or "{}")
            bucket = by_sender.setdefault(peer, {"profile": profile, "items": [], "changed": {}})
            bucket["profile"] = profile
            bucket["items"].append({**item, **verdict})
            for field, entry in changed.items():
                first_value = bucket["changed"].get(field, entry).get("previous_value")
                bucket["changed"][field] = {**entry, "previous_value": first_value}
                if first_value == entry.get("value"):
                    del bucket["changed"][field]
            bucket["material_update"] = bucket.get("material_update", False) or material_update
        box = NotificationOutbox(self.outbox)
        queued = 0
        try:
            for peer, data in by_sender.items():
                relay_state = relay_review.review(self.db, peer,
                                                  data["profile"].get("display_name"),
                                                  data["profile"].get("username"))
                if relay_state["status"] in relay_review.ACTIVE_STATUSES or not any(ccmax_related_text(str(x.get("text") or "") + "\n" + str(x.get("evidence") or "")) for x in data["items"]):
                    continue
                source_keys = sorted(f"{x.get('group_peer')}:{x.get('message_id')}" for x in data["items"])
                digest = hashlib.sha256("|".join(source_keys).encode()).hexdigest()[:16]
                key = f"upstream:{peer}:{digest}"
                # First card contains the known profile; updates only include newly observed fields.
                old_card = self.db.execute("SELECT 1 FROM upstream_report_history WHERE sender_peer=? LIMIT 1", (peer,)).fetchone()
                profile = data["profile"]
                fields = data["changed"] if old_card else profile["details"]
                payload = _format_card(profile, data["items"], changed_fields=fields if old_card else None)
                if not old_card or fields or data.get("material_update"):
                    parts = [(f"{key}:part:{index}", part) for index, part in enumerate(_split_report(payload), 1)]
                    queued += operator_notifications.record(box, commands.DESTINATION, SCOPE, key, peer, 'up',
                        profile['decision'] == 'supplier' and _priority_rpm(profile), parts)
                    self.db.execute("INSERT OR IGNORE INTO upstream_report_history(sender_peer,report_key) VALUES(?,?)", (peer, key))
        finally:
            box.close()
        self.db.commit()
        return queued
