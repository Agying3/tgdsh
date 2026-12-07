#!/usr/bin/env python3
"""Private notification to the operator account, with recipient proof and idempotency.

Two hard rules encoded here:
  * the destination is verified against the live Telegram Web search result before
    anything is queued — exact @username, numeric user peer, and a user (not a
    group, channel or bot);
  * enqueueing is idempotent per (destination, round) and sending is a separate,
    explicitly confirmed step. This round only enqueues; nothing is sent.

Modes:
    verify    show what the search result says about the destination, click nothing
    enqueue   verify, then queue one summary message for the round (status pending)
    status    list queued rows
    send      send one queued row; refuses unless DSH_NOTIFY_SEND_ALLOWED=1
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import os
import re
import sqlite3
import sys
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import review_notify

DEFAULT_CDP = "http://127.0.0.1:9333"
try:
    from web_collector import Browser, with_reconnect
except ImportError:  # Telethon runtime does not require the retired Web collector.
    Browser = None
    with_reconnect = None

OUTBOX = "private-notify.sqlite3"
SEARCH_ROWS = r"""JSON.stringify([...document.querySelectorAll('a.rp, .chatlist-chat')]
  .filter(r => r.offsetParent !== null)
  .map(r => {
    const href = r.getAttribute('href') || '';
    const peer = r.getAttribute('data-peer-id') || '';
    const mid = r.getAttribute('data-mid') || '';
    const text = (r.innerText || '').replace(/\s+/g, ' ').trim();
    return {href, peer, mid, text: text.slice(0, 160)};
  }).slice(0, 15))"""


def verify(destination: str, cdp: str) -> dict:
    """Return the peer proven by the search row; never opens the private chat."""
    if Browser is None or with_reconnect is None:
        raise RuntimeError("Telegram Web dependencies are not installed")
    handle = destination.lstrip("@")

    async def run() -> dict:
        async with Browser(cdp) as br:
            await br.js(
                "(() => {const i = document.querySelector('.input-search-input');"
                " if (i) { i.focus(); i.value = ''; i.dispatchEvent(new Event('input', {bubbles: true})); } return 1;})()"
            )
            await br.call("Input.insertText", {"text": "@" + handle})
            await asyncio.sleep(2.5)
            rows = json.loads(await with_reconnect(lambda: br.js(SEARCH_ROWS)))
            return {"rows": rows}

    data = asyncio.run(run())
    exact = [
        r
        for r in data["rows"]
        if f"@{handle}".lower() in r["text"].lower()
        and not r.get("mid")               # a user/chat row, not a message hit
        and not (r.get("href") or "").startswith("http")
    ]
    if not exact:
        return {"ok": False, "reason": "no row shows the exact username", "rows": data["rows"]}
    row = exact[0]
    peer = (row.get("peer") or "").strip() or None
    if not peer:
        match = re.fullmatch(r"#(-?\d+)", row["href"] or "")
        if match:
            peer = match.group(1)
    is_bot = "bot" in row["text"].lower().split("@")[-1][:12]
    is_group = bool(re.search(r"\b\d[\d\s]*\s*(members?|subscribers?)\b", row["text"], re.I))
    ok = bool(peer) and peer.isdigit() and int(peer) > 0 and not is_bot and not is_group
    return {
        "ok": ok,
        "destination": "@" + handle,
        "peer": peer,
        "row": row["text"],
        "is_bot": is_bot,
        "looks_like_group": is_group,
        "reason": "" if ok else "destination is not a plain user account",
    }


def beijing(stamp: str) -> str:
    """Render a stored ISO timestamp in the operator's timezone; fall back to the raw value."""
    try:
        value = dt.datetime.fromisoformat(stamp)
    except (TypeError, ValueError):
        return stamp or ""
    if value.tzinfo is None:
        return stamp
    try:
        zone = ZoneInfo("Asia/Shanghai")
    except ZoneInfoNotFoundError:
        zone = dt.timezone(dt.timedelta(hours=8), name="Asia/Shanghai")
    return value.astimezone(zone).strftime("%Y-%m-%d %H:%M (+08:00)")


PUA = re.compile(r"[\ue000-\uf8ff\u200b-\u200f\u202a-\u202e]")


def clean(text: str) -> str:
    """Drop Telegram private-use emoji and bidi marks so the preview reads cleanly."""
    return PUA.sub("", text or "").strip()


FIT_LIMITS = {
    "official_key": "对方要官 key / AWS 等官方资源；我方只能提供 CCMax 中转，不得说成官方直连或已确认采购 CCMax",
    "aws_claude": "对方要 AWS Claude；我方提供 CCMax 中转，AWS 直连需如实说明不在能力内",
    "azure_claude": "对方要 Azure Claude；我方提供 CCMax 中转，不可承诺 Azure 直供",
    "claude_api": "对方要 Claude API/一手源头；我方是 CCMax 中转，需如实说明层级与价格口径",
    "claude_code": "对方要 Claude Code 额度；我方以 CCMax 中转对接，条件以实测为准",
    "ccmax": "对方本身做 CCMax 相关生意，按同业内合作谈，不承诺号池或官方资源",
    "kiro": "对方要 Kiro；我方以 CCMax 中转对接，Kiro 直连不在能力内",
    "subscription": "对方在谈订阅/成品号；我方只提供 CCMax 中转 API，不供货订阅账号",
}
TAIL_CLOCK = re.compile(r"\s*\d{1,2}:\d{2}\s*(?:AM|PM)?\s*$")
DEFAULT_LIMIT = "仅提供 CCMax 中转，其他资源不承诺；不得表述为已确认采购 CCMax"


def build_payload(db: str, round_id: str, decisions: tuple[str, ...] = ("lead",)) -> str:
    """Render the operator summary. Reads only; the caller decides whether to queue it."""
    marks = ",".join("?" for _ in decisions)
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=5)
    try:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "review_queue" not in tables or "llm_reviews" not in tables:
            rows = []
        else:
            review_columns = {row[1] for row in conn.execute("PRAGMA table_info(llm_reviews)")}
            if "ccmax_fit" not in review_columns:
                rows = []
            else:
                rows = conn.execute(
                    f"""SELECT r.message_id, r.sender_peer, r.decision, r.ccmax_fit, r.reason, r.purchase_intent_score,
                               m.sender, m.group_peer, m.message_time, m.text,
                               (SELECT group_name FROM groups g WHERE g.group_peer = m.group_peer) AS gname,
                               (SELECT answers_json FROM jev_results j WHERE j.group_peer = m.group_peer
                                  AND j.message_id = m.message_id AND j.sender_peer = r.sender_peer LIMIT 1) AS answers
                        FROM llm_reviews r JOIN messages m
                          ON m.group_peer = r.group_peer AND m.message_id = r.message_id
                         AND m.sender_peer = r.sender_peer
                        JOIN review_queue q
                          ON q.group_peer = r.group_peer AND q.message_id = r.message_id
                         AND q.sender_peer = r.sender_peer AND q.status = 'completed'
                        WHERE r.decision IN ({marks}) AND r.purchase_intent_score > 0.5
                          AND (r.decision <> 'lead' OR r.ccmax_fit = 'yes')
                        ORDER BY r.purchase_intent_score DESC""",
                    decisions,
                ).fetchall()
    finally:
        conn.close()
    lines = [f"TG 线索复核 {round_id}：{len(rows)} 条 lead"]
    for i, (mid, sp, decision, fit, reason, score, sender, gp, when, text, gname, answers) in enumerate(rows, 1):
        body = TAIL_CLOCK.sub("", clean(text))[:220].replace("\n", " / ").rstrip(" /")
        product = ""
        try:
            product = ((json.loads(answers or "{}").get("product_need") or {}) or {}).get("choice") or ""
        except ValueError:
            pass
        lines.append(f"{i}. {clean(sender)}（sender_peer {sp}）")
        lines.append(f"   来源群：{clean(gname) or '(未记录)'}（{gp}）消息 {mid}")
        lines.append(f"   时间：{beijing(when)}  意向分：{score:.2f}（{decision}）")
        lines.append(f"   原文：{body}")
        lines.append(f"   判断：{clean(reason)[:100]}")
        lines.append(f"   适配限制：{FIT_LIMITS.get(product, DEFAULT_LIMIT)}")
    lines.append("以上均来自公开群只读采集，未私聊、未发送；需求未经对方确认，不代表已成交意向。")
    return "\n".join(lines)[:4000]


def main() -> int:
    ap = argparse.ArgumentParser(description="Operator notification with recipient proof")
    ap.add_argument("mode", choices=("verify", "preview", "enqueue", "status", "send"))
    ap.add_argument("--destination", default="@Agying3")
    ap.add_argument("--cdp", default=DEFAULT_CDP)
    ap.add_argument("--db", default="telegram-observation.sqlite3")
    ap.add_argument("--round", default="")
    ap.add_argument("--outbox", default=OUTBOX)
    ap.add_argument("--decisions", default="lead", help="comma separated review decisions to include")
    ap.add_argument("--yes", action="store_true", help="with send: required together with the env guard")
    args = ap.parse_args()
    decisions = tuple(x.strip() for x in args.decisions.split(",") if x.strip())
    bad = [d for d in decisions if d not in ("lead", "uncertain", "not_lead")]
    if bad:
        ap.error(f"unknown decision(s): {bad}")

    if args.mode == "preview":
        round_id = args.round or "manual"
        payload = build_payload(args.db, round_id, decisions)
        print(json.dumps({"dry_run": True, "queued": False, "round": round_id, "destination": args.destination,
                          "decisions": list(decisions), "payload": payload}, ensure_ascii=False, indent=1))
        return 0

    if args.mode == "verify":
        print(json.dumps(verify(args.destination, args.cdp), ensure_ascii=False, indent=1))
        return 0

    if args.mode == "status":
        box = review_notify.NotificationOutbox(args.outbox)
        try:
            for row in box.db.execute("SELECT destination,group_peer,message_id,status,attempt,remote_id,last_error,payload_hash FROM private_notification_outbox ORDER BY created_at"):
                print(dict(row))
        finally:
            box.close()
        return 0

    if args.mode == "send":
        if not args.yes or os.environ.get("DSH_NOTIFY_SEND_ALLOWED") != "1":
            print("refused: sending needs --yes and DSH_NOTIFY_SEND_ALLOWED=1", file=sys.stderr)
            return 2
        print("refused: no transport is configured in this build", file=sys.stderr)
        return 2

    proof = verify(args.destination, args.cdp)
    if not proof["ok"]:
        print(json.dumps(proof, ensure_ascii=False), file=sys.stderr)
        return 1
    round_id = args.round or "manual"
    payload = build_payload(args.db, round_id, decisions)
    box = review_notify.NotificationOutbox(args.outbox)
    try:
        created = box.enqueue(proof["destination"], "__round__", round_id, payload)
        row = box.get(proof["destination"], "__round__", round_id)
    finally:
        box.close()
    print(json.dumps({"created": created, "row": row, "proof": proof, "payload_preview": payload[:400]}, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
