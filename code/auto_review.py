#!/usr/bin/env python3
"""Real model review (DSV4.1F) for JEV-tier candidates — no JEV-only pushing.

Calls the existing OpenAI-compatible provider directly:
  baseURL https://api.tccxy.top/v1 · model deepseek-v4.1-flash
  key from $TCCXY2_API_KEY or the DSH credential file (~/.dsh/.credentials.yaml)

Contract: {"decision": "lead"|"uncertain"|"no", "reason": str, "evidence": str}
  * evidence MUST be a literal substring of the original text, otherwise the review is
    downgraded to "uncertain";
  * any parse/HTTP failure is "uncertain" — never "lead". Nothing is pushed on doubt.

Keys are only ever read into memory; they are never logged or printed.
"""
from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from pathlib import Path

BASE_URL = os.environ.get("TCCXY2_BASE_URL", "https://api.tccxy.top/v1")
MODEL = os.environ.get("TCC_REVIEW_MODEL", "deepseek-v4.1-flash")
CRED = Path(os.environ.get("DSH_CREDENTIALS", str(Path.home() / ".dsh/.credentials.yaml")))
TIMEOUT = 30
DECISIONS = ("lead", "uncertain", "not_lead")

PROMPT = """你是 B2B 线索判官。判断这条群消息是否是「真实的、可联系的采购意向」。

判 lead 的条件：说话人是买方（不是卖货/招商/招代理广告），需求具体（要什么资源/型号/额度/报价方式），
并且采购方本人可被联系（双向贸易号只要采购部分具体、给了类型/额度/价格/质保等验收口径，
仍判 lead 并在 reason 注明「按贸易商对待」）：帖内给了联系方式或明确私聊入口即算；若只是没写联系方式但需求与身份都很明确，
仍可判 lead，并在 reason 里注明「联系方式待补」。

必须判 uncertain 的情形：纯卖货/代充/号池广告、双向贸易号且采购部分笼统无验收口径、
信息不足以判断、对方明确只要一手源头/官方直连/拒二道贩子（我方是 CCMax 中转，不匹配）、
只有模糊口号没有具体需求。

另外判断 ccmax_fit（我方是 CCMax 中转，卖的是 API 使用权/额度，不是官 key 直连）：
yes＝在买 API 使用权（要额度、并发、稳定、可测试、价格优势、长期用量），且没排斥中转；
no＝明确只要官方直连/AWS/Bedrock/一手源头号池，或明确拒中转/拒二道贩子；或纯卖货、招商、代发广告、招代理；
unclear＝只要官 key 但没拒中转且是长期买家（reason 写「只要官key，需确认能否接受中转」）；信息不足。
当 ccmax_fit 不是 yes 时，decision 必须给 uncertain（不要给 lead）。

只输出一行 JSON：{"decision":"lead|uncertain|not_lead","ccmax_fit":"yes|no|unclear","reason":"一句中文理由","evidence":"原文里的字面片段"}
evidence 必须从原文里原样复制一段连续文字（10-40 字），不得改写、不得翻译。

原文：
%s
"""


def load_api_key() -> str:
    key = os.environ.get("TCCXY2_API_KEY", "").strip()
    if key:
        return key
    try:
        text = CRED.read_text(encoding="utf-8")
    except OSError:
        return ""
    m = re.search(r"^\s*TCCXY2_API_KEY:\s*['\"]?([^'\"\s#]+)", text, re.M)
    return m.group(1) if m else ""


def _post(payload: dict, key: str, timeout: int = TIMEOUT) -> dict:
    req = urllib.request.Request(
        f"{BASE_URL}/chat/completions",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
        method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode())


def parse_reply(content: str, text: str) -> dict:
    """Lenient JSON extraction with a strict evidence check."""
    raw = (content or "").strip()
    blobs = re.findall(r"\{[^{}]*\}", raw)
    data = None
    for blob in blobs:
        try:
            data = json.loads(blob)
            break
        except ValueError:
            data = None
    if not isinstance(data, dict):
        return {"decision": "uncertain", "reason": "模型输出无法解析，按不确定处理", "evidence": "", "error": "unparsable"}
    decision = str(data.get("decision") or "").strip().lower()
    if decision == "no":
        decision = "not_lead"
    if decision not in DECISIONS:
        decision = "uncertain"
    reason = re.sub(r"\s+", " ", str(data.get("reason") or "")).strip()[:300]
    fit = str(data.get("ccmax_fit") or "").strip().lower()
    if fit not in ("yes", "no", "unclear"):
        fit = "unclear"
    evidence = str(data.get("evidence") or "").strip()
    if decision == "lead" and (not evidence or evidence not in (text or "")):
        return {"decision": "uncertain", "reason": f"证据不是原文片段，按不确定处理：{reason}"[:300],
                "evidence": "", "error": "evidence_not_literal"}
    fit = str(data.get("ccmax_fit") or "").strip().lower()
    if fit not in ("yes", "no", "unclear"):
        fit = "unclear"
    if decision == "lead" and fit == "no":
        reason = f"CCMax 不适配（{fit}）：{reason or ''}"[:240]
        decision = "uncertain"
    return {"decision": decision, "ccmax_fit": fit, "reason": reason or "(无理由)", "evidence": evidence}


def review(text: str, key: str | None = None, transport=None) -> dict:
    """Review one post. transport(payload, key) -> completion dict, injectable for tests."""
    key = key if key is not None else load_api_key()
    if not key:
        return {"decision": "uncertain", "reason": "缺少 API key，按不确定处理", "evidence": "", "error": "no_key"}
    payload = {"model": MODEL, "temperature": 0,
               "messages": [{"role": "user", "content": PROMPT % (text or "")[:2000]}]}
    try:
        data = (transport or _post)(payload, key)
        content = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        return {"decision": "uncertain", "reason": "响应结构异常，按不确定处理", "evidence": "", "error": "bad_response"}
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        return {"decision": "uncertain", "reason": f"调用失败按不确定处理：{type(exc).__name__}", "evidence": "", "error": "http"}
    return parse_reply(content, text)


APPLY_DECISION = {"lead": "lead", "uncertain": "uncertain", "not_lead": "no"}


def review_packet(packet: Path | str, out: Path | str, log=print, key: str | None = None,
                  transport=None, limit: int = 10) -> dict:
    """Review a review_round export packet and write verdicts for `review_round.py apply`."""
    packet, out = Path(packet), Path(out)
    rows = []
    for line in packet.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    verdicts, counts = [], {"lead": 0, "uncertain": 0, "no": 0, "error": 0}
    for row in rows[:limit]:
        res = review(row.get("text") or "", key=key, transport=transport)
        counts[res["decision"]] = counts.get(res["decision"], 0) + 1
        if res.get("error"):
            counts["error"] += 1
        verdicts.append({"group_peer": row.get("group_peer"), "message_id": row.get("message_id"),
                         "sender_peer": row.get("sender_peer"),
                         "decision": APPLY_DECISION.get(res["decision"], "uncertain"),
        "ccmax_fit": res.get("ccmax_fit"),
                         "reason": res["reason"], "evidence": res["evidence"], "reviewer": MODEL})
    out.write_text("".join(json.dumps(v, ensure_ascii=False) + "\n" for v in verdicts), encoding="utf-8")
    log(f"review: {len(verdicts)} rows {counts} -> {out}")
    return {"reviewed": len(verdicts), "counts": counts, "out": str(out)}


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description="DSV4.1F reviewer for JEV-tier candidates")
    ap.add_argument("--packet", default="/tmp/tg-review-packet.jsonl")
    ap.add_argument("--out", default="/tmp/tg-verdicts.jsonl")
    ap.add_argument("--text", default="", help="review a single text instead of a packet")
    ap.add_argument("--limit", type=int, default=10)
    args = ap.parse_args()
    if args.text:
        print(json.dumps(review(args.text), ensure_ascii=False, indent=1))
    else:
        print(json.dumps(review_packet(args.packet, args.out, limit=args.limit), ensure_ascii=False, indent=1))
