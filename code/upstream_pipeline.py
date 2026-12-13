"""Independent, read-only CCmax supplier discovery over the shared message store."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import hashlib
import html
import re
import sqlite3
from pathlib import Path

import command_entry as commands
from review_notify import NotificationOutbox
from review_round import adjacent_messages
from telegram_store import sanitize_record, strip_credentials

SCOPE = "__upstream__"
DEFAULT_THRESHOLD = 0.50
FIELDS = ("zero_injection", "signature_reuse", "client_limits", "rpm", "concurrency",
          "volume", "pool_relation", "traceability", "pool_management", "postpaid",
          "price", "unit", "minimum", "settlement")
FIELD_LABELS = {"zero_injection": "0 注入", "signature_reuse": "签名复用", "client_limits": "客户端限制",
                "rpm": "RPM", "concurrency": "并发", "volume": "供货量", "pool_relation": "号池来源",
                "traceability": "溯源能力", "pool_management": "号池管理", "postpaid": "先用后付",
                "price": "价格", "unit": "计费单位", "minimum": "最低采购量", "settlement": "结算方式"}

SCHEMA = """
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


def _format_card(profile, items, changed_fields=None):
    peer = str(profile["sender_peer"])
    display = html.escape(strip_credentials(profile.get("display_name") or "")[:80])
    account = "@" + display.lstrip("@") if display.startswith("@") else ("ID " + html.escape(peer))
    label = "确认供货线索" if profile["decision"] == "supplier" else "待判断上游"
    why_text = "；".join(dict.fromkeys(strip_credentials(row["reason"])[:500] for row in items if row.get("reason"))) or "相关供货信息待核实"
    why = html.escape(why_text[:350])
    excerpts = [row for row in items if row.get("evidence")]
    # Prefer one substantive excerpt; repeating every hit makes a card hard to scan.
    excerpt = max(excerpts, key=lambda row: min(len(str(row.get("evidence") or "")), 240), default=None)
    groups = []
    for row in items:
        group = html.escape(strip_credentials(row.get("group_name") or row.get("group_peer") or "未知群")[:120])
        stamp = html.escape(strip_credentials(row.get("message_time") or "时间未知")[:64])
        handle = str(row.get("group_handle") or "").lstrip("@").strip()
        message_id = str(row.get("message_id") or "")
        if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{3,31}", handle) and message_id.isdigit():
            groups.append(f'<a href="https://t.me/{handle}/{message_id}"><code>{group}</code></a> · {stamp}')
        else:
            groups.append(f"<code>{group}</code> · {stamp}")
    body = [f"{label}｜<code>{account}</code>", *["群：" + value for value in dict.fromkeys(groups)],
            "原因：" + why]
    if excerpt:
        body.append("原话： “" + html.escape(strip_credentials(str(excerpt["evidence"]))[:240]) + "”")
    detail_lines = []
    source_details = profile.get("details", {}) if changed_fields is None else changed_fields
    for field, entry in source_details.items():
        if isinstance(entry, dict) and entry.get("value"):
            detail = f"{FIELD_LABELS.get(field, field)}：{html.escape(strip_credentials(entry['value']))}"
            if entry.get("group_name") or entry.get("time"):
                origin = html.escape(strip_credentials(entry.get("group_name") or entry.get("group_peer") or "")[:120])
                stamp = html.escape(strip_credentials(entry.get("time") or "")[:64])
                detail += f"（{origin} {stamp}）"
            detail_lines.append(detail)
    if detail_lines:
        body.extend("已提到：" + line for line in detail_lines)
    rpm = profile.get("details", {}).get("rpm", {})
    rpm_value = str(rpm.get("value") or "") if isinstance(rpm, dict) else ""
    rpm_numbers = [int(value.replace(",", "")) for value in re.findall(r"\d[\d,]*", rpm_value)]
    if rpm_numbers and max(rpm_numbers) >= 2000:
        body.append("⭐ 重点：对方自述单渠道/单模型 RPM 达到 2000 以上。")
    if any(row.get("source_kind") == "user_verified" for row in items):
        body.append("运营者明确表示已测试；仅该项按用户验证记录。")
    elif any(row.get("source_kind") == "operator_provided_unverified" for row in items):
        body.append("补充信息由运营者提供，未注明已测试；按未验证自述记录。")
    else:
        body.append("来源为群内自述，尚未验证。")
    return "\n".join(body)


def _split_report(text, limit=3500):
    parts, current = [], ""
    for line in str(text).splitlines():
        candidate = current + ("\n" if current else "") + line
        if current and len(candidate) > limit:
            parts.append(current)
            current = line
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
                 allowed_groups=None):
        self.db_path, self.outbox, self.threshold = str(db), str(outbox), float(threshold)
        self.allowed_groups = None if allowed_groups is None else {str(value).lstrip("@").casefold() for value in allowed_groups}
        self.db = sqlite3.connect(self.db_path, timeout=10)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA busy_timeout=10000")
        self.db.executescript(SCHEMA)
        if not any(row[1] == 'screened_at' for row in self.db.execute('PRAGMA table_info(upstream_review_queue)')):
            with self.db:
                self.db.execute('BEGIN IMMEDIATE')
                if not any(row[1] == 'screened_at' for row in self.db.execute('PRAGMA table_info(upstream_review_queue)')):
                    self.db.execute('ALTER TABLE upstream_review_queue ADD COLUMN screened_at TEXT')
                    self.db.execute('UPDATE upstream_review_queue SET screened_at=updated_at WHERE score IS NOT NULL')

    def close(self):
        self.db.close()

    def status(self):
        rows = self.db.execute("SELECT status,COUNT(*) AS n FROM upstream_review_queue GROUP BY status").fetchall()
        counts = {"pending": 0, "screened": 0, "reviewed": 0}
        counts.update({row["status"]: row["n"] for row in rows})
        counts["profiles"] = self.db.execute("SELECT COUNT(*) FROM upstream_profiles").fetchone()[0]
        counts["failed"] = self.db.execute("SELECT COUNT(*) FROM upstream_review_queue WHERE status='pending' AND last_error<>''").fetchone()[0]
        counts["suppliers"] = self.db.execute("SELECT COUNT(*) FROM upstream_profiles WHERE decision='supplier'").fetchone()[0]
        counts["observing"] = counts["profiles"] - counts["suppliers"]
        counts["screened_24h"], counts["reviewed_24h"] = self.db.execute("""
            SELECT COUNT(CASE WHEN screened_at>=datetime('now','-1 day') THEN 1 END),
                   COUNT(CASE WHEN status='reviewed' AND updated_at>=datetime('now','-1 day') THEN 1 END)
            FROM upstream_review_queue""").fetchone()
        return counts

    def report(self, decision=None, limit=30):
        sql = "SELECT * FROM upstream_profiles"
        params = []
        if decision:
            sql += " WHERE decision=?"
            params.append(decision)
        rows = self.db.execute(sql + " ORDER BY last_seen_at DESC", params).fetchall()
        if not rows:
            return "当前没有上游线索记录。"
        output = []
        profiles = []
        for row in rows:
            profile = dict(row)
            profile["details"] = json.loads(profile.pop("current_details_json") or "{}")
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

    def process_batch(self, items, *, classify, review, limit=50, workers=1):
        """Persist first, retry failures later, and enqueue only evidence-backed cards."""
        for raw in items:
            if not str(raw.get("text") or "").strip():
                continue
            item = dict(raw)
            item["sender_peer"] = _key(item)[2]
            key = _key(item)
            self.db.execute("INSERT OR IGNORE INTO upstream_review_queue(group_peer,message_id,sender_peer,payload_json) VALUES(?,?,?,?)",
                            (*key, json.dumps(sanitize_record(item), ensure_ascii=False)))
        self.db.commit()
        scope, params = self._scope("q.group_peer", "g.handle")
        # @ADR-0006：反复失败的旧消息不能占满整批，同时给到期重试留出位置。
        limit = max(0, int(limit))
        pending = ("SELECT q.* FROM upstream_review_queue q LEFT JOIN groups g USING(group_peer) "
                   "WHERE q.status='pending' " + scope)
        fresh = self.db.execute(pending + " AND q.last_error='' ORDER BY q.created_at,q.rowid LIMIT ?",
                                (*params, limit)).fetchall()
        retry_limit = max(limit - len(fresh), limit // 5)
        retries = self.db.execute(pending + " AND q.last_error<>'' AND q.updated_at<=datetime('now','-60 seconds') "
                                  "ORDER BY q.updated_at,q.rowid LIMIT ?", (*params, retry_limit)).fetchall()
        rows = retries + fresh[:limit - len(retries)]
        completed = []
        failed = 0

        # @ADR-0006：联网时不占共享库写锁；并行请求只返回结果，按消息顺序串行保存档案。
        def evaluate(row):
            item = json.loads(row["payload_json"])
            score = row["score"]
            try:
                if score is None:
                    score = _score(classify(item))
                verdict = None
                if score > self.threshold:
                    if not item.get("context_before") and not item.get("context_after"):
                        # 仅复核时读取邻近消息，不为每条闲聊重复保存 40 条上下文。
                        with closing(sqlite3.connect(self.db_path, timeout=10)) as reader:
                            before, after = adjacent_messages(reader, item["group_peer"], item["message_id"])
                        item.update(context_before=sanitize_record(before), context_after=sanitize_record(after))
                    verdict = _validate(review(item), item)
                return item, score, verdict, ""
            except Exception as exc:
                return item, score, None, strip_credentials(f"{type(exc).__name__}: {exc}")[:500]

        with ThreadPoolExecutor(max_workers=workers) as pool:
            outcomes = list(pool.map(evaluate, rows))
        with self.db:
            for row, (item, score, verdict, error) in zip(rows, outcomes):
                key = (row["group_peer"], row["message_id"], row["sender_peer"])
                self.db.execute("UPDATE upstream_review_queue SET attempts=attempts+1,score=?,last_error=?,"
                                "screened_at=CASE WHEN ? IS NOT NULL THEN COALESCE(screened_at,CURRENT_TIMESTAMP) END,"
                                "updated_at=CURRENT_TIMESTAMP WHERE group_peer=? AND message_id=? AND sender_peer=?",
                                (score, error, score, *key))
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
                "queued": queued, "status": self.status()}

    def _scope(self, peer, handle):
        if self.allowed_groups is None:
            return "", []
        if not self.allowed_groups:
            return " AND 0", []
        slots = ",".join("?" for _ in self.allowed_groups)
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
        account = str(account or "").strip().lstrip("@")
        if not account or not str(content or "").strip():
            return {"queued": False, "reason": "missing_account_or_content"}
        matches = self.db.execute("SELECT sender_peer,display_name FROM upstream_profiles WHERE sender_peer=? OR lower(ltrim(display_name,'@'))=lower(?)",
                                  (account, account)).fetchall()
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
                    changed[field] = sourced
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
            profile["details"] = json.loads(profile.pop("current_details_json") or "{}")
            bucket = by_sender.setdefault(peer, {"profile": profile, "items": [], "changed": {}})
            bucket["profile"] = profile
            bucket["items"].append({**item, **verdict})
            bucket["changed"].update(changed)
            bucket["material_update"] = bucket.get("material_update", False) or material_update
        box = NotificationOutbox(self.outbox)
        queued = 0
        try:
            for peer, data in by_sender.items():
                source_keys = sorted(f"{x.get('group_peer')}:{x.get('message_id')}" for x in data["items"])
                digest = hashlib.sha256("|".join(source_keys).encode()).hexdigest()[:16]
                key = f"upstream:{peer}:{digest}"
                # First card contains the known profile; updates only include newly observed fields.
                old_card = self.db.execute("SELECT 1 FROM upstream_report_history WHERE sender_peer=? LIMIT 1", (peer,)).fetchone()
                profile = data["profile"]
                fields = data["changed"] if old_card else profile["details"]
                payload = _format_card(profile, data["items"], changed_fields=fields)
                if not old_card or fields or data.get("material_update"):
                    for index, part in enumerate(_split_report(payload), 1):
                        queued += int(box.enqueue(commands.DESTINATION, SCOPE, f"{key}:part:{index}", part))
                    self.db.execute("INSERT OR IGNORE INTO upstream_report_history(sender_peer,report_key) VALUES(?,?)", (peer, key))
        finally:
            box.close()
        self.db.commit()
        return queued
