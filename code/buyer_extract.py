#!/usr/bin/env python3
"""Deterministic buyer extractor: rules pick the people, the model only labels later."""
import json, re, sqlite3, sys

BUY = ("收货", "求购", "收 key", "收号", "想要", "谁出", "有无", "谁有", "采购", "需要",
       "收", "求", "寻", "要", "找", "买")
RES = ("ccmax", "cc max", "claude max", "官key", "官转", "直连", "跑付", "5x", "20x", "号池",
       "bedrock", "vertex", "codex", "claude", "gemini", "azure", "awsb", "aws", "kiro", "中转",
       "并发", "额度", "api", "key", "vt", "gpt", "pro")
NEG = ("出售", "出 key", "出货", "提供", "接单", "招商", "招代理", "代发", "广告", "批发",
       "价格表", "现价", "代理价", "折扣报价", "包养", "代刷", "假钞", "刷单", "拉人", "抖币", "卖")


def hits(text: str, words) -> list[str]:
    low = (text or "").lower()
    return [w for w in words if w.lower() in low]


def extract(text: str) -> dict:
    t = (text or "").strip()
    pos, res, neg = hits(t, BUY), hits(t, RES), hits(t, NEG)
    if neg and not pos:
        return {"pick": False, "why": "seller_only", "pos": pos, "res": res, "neg": neg, "score": 0}
    if not pos:
        return {"pick": False, "why": "no_buy_verb", "pos": pos, "res": res, "neg": neg, "score": 0}
    if not res and len(pos) < 2:
        return {"pick": False, "why": "weak", "pos": pos, "res": res, "neg": neg, "score": 0}
    if "cc" in t.lower() and not any(w in t.lower() for w in ("key", "api", "额度", "中转")):
        res = [w for w in res if w != "cc"]
    score = len(pos) * 2 + len(res) + (2 if len(t) <= 120 else 0) - (len(neg) if neg else 0)
    return {"pick": True, "why": "buyer_signal", "pos": pos, "res": res, "neg": neg, "score": score}


def replay(db="telegram-observation.sqlite3", since="2026-12-05T02:00:00") -> list[dict]:
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        rows = con.execute(
            "SELECT m.group_peer, g.group_name, m.sender, m.message_time, m.text, m.message_id"
            " FROM messages m LEFT JOIN groups g ON g.group_peer=m.group_peer"
            " WHERE m.message_time >= ? ORDER BY m.message_time DESC", (since,)).fetchall()
    finally:
        con.close()
    out = []
    for r in rows:
        v = extract(r["text"])
        if v["pick"]:
            out.append({**dict(r), **v})
    out.sort(key=lambda x: -x["score"])
    return out


if __name__ == "__main__":
    data = replay()
    print(json.dumps({"candidates": len(data)}, ensure_ascii=False), file=sys.stderr)
    for r in data[:15]:
        print(json.dumps({"群": (r["group_name"] or r["group_peer"])[:22], "人": (r["sender"] or "").strip()[:14],
                          "时": (r["message_time"] or "")[11:16], "分": r["score"],
                          "命中": r["pos"][:4] + r["res"][:5],
                          "文": (r["text"] or "").replace("\n", " ")[:150]}, ensure_ascii=False))
