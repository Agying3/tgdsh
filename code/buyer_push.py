#!/usr/bin/env python3
"""Rule-first push: extract buyers, dedupe per person, rank, send as one human message."""
import hashlib, json, sqlite3, time
from pathlib import Path

import buyer_extract as bx
import command_entry as ce

DB = "telegram-observation.sqlite3"
STATE = "buyer-pushed.sqlite3"


def _state():
    con = sqlite3.connect(STATE)
    con.execute("CREATE TABLE IF NOT EXISTS pushed (key TEXT PRIMARY KEY, at REAL, sender TEXT)")
    return con


def build(since: str, limit: int = 10, log=print) -> dict:
    rows = bx.replay(DB, since)
    con = _state()
    seen, kept, dropped_dup, dropped_neg = {}, [], 0, 0
    cutoff = time.time() - 86400
    for r in rows:
        sig = hashlib.sha1(((r.get("sender_peer") or "") + "|" + (r.get("text") or "")[:40]).encode()).hexdigest()[:16]
        if sig in seen:
            dropped_dup += 1
            continue
        seen[sig] = 1
        if con.execute("SELECT 1 FROM pushed WHERE key=? AND at>=?", (sig, cutoff)).fetchone():
            dropped_dup += 1
            continue
        if not r["pos"]:
            dropped_neg += 1
            continue
        r["sig"] = sig
        kept.append(r)
    kept.sort(key=lambda x: -x["score"])
    top = kept[:limit]
    if not top:
        return {"text": "", "count": 0, "candidates": len(rows), "dropped_dup": dropped_dup}
    lines = []
    for i, r in enumerate(top, 1):
        who = (r.get("sender") or "").strip().replace("\n", " ")[:20] or "(未知)"
        when = (r.get("message_time") or "")[11:16]
        name = (r.get("group_name") or r.get("group_peer") or "")[:28]
        lines.append(f"{i}) {name} · {who} · {when}")
        lines.append(f"「{(r.get('text') or '').replace(chr(10), ' ')[:120]}」")
        lines.append("命中：" + " + ".join((r["pos"][:3] + r["res"][:3])))
        lines.append("")
    if len(kept) > limit:
        lines.append(f"另有 {len(kept) - limit} 条未列出，回「更多」看。")
    text = "\n".join(lines).rstrip()
    return {"text": text, "count": len(top), "candidates": len(rows), "dropped_dup": dropped_dup,
            "kept": len(kept), "sigs": [r["sig"] for r in top]}


def enqueue(text: str, key: str) -> bool:
    box = ce.NotificationOutbox(str(ce.OUTBOX))
    try:
        return box.enqueue(ce.DESTINATION, ce.LEAD_SCOPE, key, text)
    finally:
        box.close()


def mark(sigs: list[str], senders: str = "") -> None:
    con = _state()
    for s in sigs:
        con.execute("INSERT OR REPLACE INTO pushed(key, at, sender) VALUES(?,?,?)", (s, time.time(), senders))
    con.commit()
    con.close()
