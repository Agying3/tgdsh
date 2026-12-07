#!/usr/bin/env python3
"""Force-review gate: a buyer-ish verb + a resource word, short enough to be a real post."""
import json, re, sqlite3, sys
from pathlib import Path

VERBS = ("收", "求", "寻", "要", "找", "有无", "谁有", "供货", "采购", "需要", "买")
RES = ("key", "api", "额度", "中转", "并发", "claude", "gpt", "gemini", "azure", "aws", "vt", "kiro", "cc")
MAXLEN = 120


def hits(text: str) -> bool:
    t = (text or "").strip()
    if not t or len(t) > MAXLEN:
        return False
    low = t.lower()
    return any(v in t for v in VERBS) and any(r in low for r in RES)


def forced(db: str, since: str) -> list[dict]:
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        rows = con.execute(
            "SELECT group_peer, message_id, sender_peer, text FROM messages"
            " WHERE message_time >= ? ORDER BY message_time", (since,)).fetchall()
    finally:
        con.close()
    return [dict(r) for r in rows if hits(r["text"])]


if __name__ == "__main__":
    since = sys.argv[1] if len(sys.argv) > 1 else "1970-01-01"
    rows = forced("telegram-observation.sqlite3", since)
    out = sys.argv[2] if len(sys.argv) > 2 else ""
    if out:
        Path(out).write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + ("\n" if rows else ""),
                             encoding="utf-8")
    print(json.dumps({"forced": len(rows)}, ensure_ascii=False), file=sys.stderr)
