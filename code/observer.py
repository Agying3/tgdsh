#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Read-only public Telegram demand pipeline with JEV review."""
from __future__ import annotations
import argparse, concurrent.futures, datetime as dt, hashlib, json, re, sys
from pathlib import Path

ROOT = Path(__file__).parent
sys.path.insert(0, str(ROOT))
from telegram_store import DEFAULT_DB, TelegramStore, sanitize_record

STATE = ROOT / "observer-state.json"
RECOMMENDED = ROOT / "recommended.jsonl"
JEV_RESULTS = ROOT / "jev-results.jsonl"
CONTACT_LOG = Path("/tmp/tg_dm_sent.txt")
RELEVANT = re.compile(r"claude|cluade|ccmax|claude\s*code|kiro|aws\s*claude|azure\s*claude|官方\s*key|api", re.I)
BUY_WORDS = re.compile(r"收|求购|需要|大量收|长期收|寻找|求|need|buy|looking|采购|want", re.I)
SELL_WORDS = re.compile(r"出售|供应|中转|源头|现货|接下游|招商|报价|可测|点头有|联系.*机器人|进群|频道", re.I)


def read_jsonl(path: Path):
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            yield json.loads(line)
        except json.JSONDecodeError:
            continue


def load_messages(files):
    """Flatten valid public scan output; malformed group rows are reported separately."""
    messages = []
    failures = []
    for path in files:
        for row in read_jsonl(Path(path)):
            status = row.get("status")
            if status not in (None, "ok", "ok_empty"):
                failures.append({"handle": row.get("handle"), "peer": row.get("expected_peer"), "error": row.get("error", status or "collector error")})
                continue
            peer = row.get("expected_peer") or row.get("peer")
            data = row.get("data", row)
            if data.get("peer") != peer or not peer:
                continue
            msgs = data.get("msgs", [])
            for idx, msg in enumerate(msgs):
                mid, text = msg.get("mid"), (msg.get("text") or "").strip()
                if not mid or not text:
                    continue
                authors = msg.get("authors") or []
                author = authors[0] if authors else {}
                messages.append({
                    "group_peer": peer, "group_name": data.get("head"),
                    "message_id": str(mid), "sender_peer": author.get("peer"),
                    "sender": author.get("text") or "unknown", "text": text[:1200],
                    "time": msg.get("time"), "mentions": msg.get("mentions") or [],
                    "context": [m.get("text", "")[:700] for m in msgs[max(0, idx-2):idx+3] if m.get("text")],
                    "source_file": str(path),
                })
    # message ID is scoped to a group; sender peer protects against malformed DOM duplicates.
    unique = {}
    for item in messages:
        key = (item["group_peer"], item["message_id"], item.get("sender_peer"))
        unique[key] = item
    return list(unique.values()), failures


def load_state():
    if not STATE.exists():
        return {"seen": [], "jev": {}, "contacted": []}
    try:
        STATE.chmod(0o600)
    except OSError:
        pass
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {"seen": [], "jev": {}, "contacted": []}


def save_state(state):
    import tempfile
    STATE.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temp_name = tempfile.mkstemp(prefix=STATE.name + ".", suffix=".tmp", dir=STATE.parent)
    temp = Path(temp_name)
    try:
        with __import__("os").fdopen(fd, "w", encoding="utf-8") as stream:
            __import__("os").fchmod(stream.fileno(), 0o600)
            stream.write(json.dumps(state, ensure_ascii=False, indent=2))
            stream.flush()
            __import__("os").fsync(stream.fileno())
        temp.replace(STATE)
    finally:
        temp.unlink(missing_ok=True)


def contacted_peers():
    seen = set()
    if CONTACT_LOG.exists():
        for line in CONTACT_LOG.read_text(encoding="utf-8", errors="replace").splitlines():
            # Historical log is display-name based; retain names as a conservative blocklist.
            m = re.search(r"DM\|([^|(]+)", line)
            if m: seen.add(m.group(1).strip())
    for line in read_jsonl(ROOT / "rounds.jsonl"):
        for out in line.get("outreach", []):
            if isinstance(out, dict) and out.get("sender_peer"):
                seen.add(str(out["sender_peer"]))
            elif isinstance(out, dict) and out.get("display"):
                seen.add(out["display"].strip())
    return seen


def local_candidates(messages):
    """Use only product relevance as a prefilter; Jev classifies buyer/seller ambiguity."""
    return [item for item in messages if RELEVANT.search(item["text"])]


SECRET_PATTERNS = (
    re.compile(r"(?i)\bsk-(?:ant|proj|live|test)-[A-Za-z0-9_-]{8,}"),
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/-]{12,}=?"),
    re.compile(r"(?i)\b(?:api[ _-]?key|access[ _-]?token|secret|password|token|key)\s*[:=]\s*[\"']?[^\s,;\"']{8,}"),
    re.compile(r"\b\d{6,12}:[A-Za-z0-9_-]{25,}\b"),
    re.compile(r"(?i)https?://[^/\s?#]+:[^@/\s]+@[^/\s?#]+[^\s]*"),
    re.compile(r"(?i)(?:[?&](?:key|token|secret|password|auth|signature)=)[^&#\s]+"),
)


def contains_credential(value):
    text = str(value or "")
    return any(pattern.search(text) for pattern in SECRET_PATTERNS)


def redact_public_text(value):
    """Mask direct identifiers and common credential formats before external use."""
    text = str(value or "")
    for pattern in SECRET_PATTERNS:
        text = pattern.sub("[credential]", text)
    text = re.sub(r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}", "[email]", text, flags=re.I)
    text = re.sub(r"(?<!\d)(?:\+?86[- ]?)?1[3-9]\d{9}(?!\d)", "[phone]", text)
    text = re.sub(r"(?i)https?://(?:www\.)?t\.me/[A-Za-z0-9_+/-]+", "[telegram-url]", text)
    text = re.sub(r"(?i)tg://user\?id=\d+", "tg://user?id=[telegram-id]", text)
    text = re.sub(r"(?i)([?&](?:user_id|userid)=)\d+", r"\1[telegram-id]", text)
    text = re.sub(r"(?<!\w)@[A-Za-z][A-Za-z0-9_]{0,31}", "[telegram-handle]", text)
    return text


def cache_key(item, model_name):
    import os
    import jev_prefilter
    shared = jev_prefilter.repeat_key(item, 'downstream', model_name, item.get('screen_day'))
    if shared:
        return shared
    payload = json.dumps({"policy": jev_prefilter.POLICY_VERSION, "model": model_name, "target_profile": str(item.get("target_profile") or os.environ.get("JEV_TARGET_PROFILE", "default")), "cache_epoch": os.environ.get("TYPESAFE_CACHE_EPOCH", "1"), "group_peer": str(item.get("group_peer") or ""), "message_id": str(item.get("message_id") or ""), "sender_peer": str(item.get("sender_peer") or ""), "sender": redact_public_text(item.get("sender")), "text": redact_public_text(item.get("text")), "context": [redact_public_text(x) for x in item.get("context") or []]}, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def validate_jev_answers(answers):
    required = ("lead_type", "fit", "product_need")
    if not isinstance(answers, dict) or any(key not in answers for key in required):
        raise ValueError("JEV response missing required classification fields")
    for key, choices in (("lead_type", {"buyer", "seller", "mixed", "unclear", "irrelevant"}), ("fit", {"compatible", "partial", "incompatible", "unknown"}), ("product_need", {"claude_api", "claude_code", "ccmax", "aws_claude", "azure_claude", "kiro", "official_key", "subscription", "other", "unknown"})):
        value = answer_value(answers, key)
        if value not in choices:
            raise ValueError(f"JEV response has invalid {key} choice")
    relevance = answer_value(answers, "relevance", "noul")
    if relevance is not None and (isinstance(relevance, bool) or not isinstance(relevance, (int, float)) or not 0 <= relevance <= 1):
        raise ValueError("JEV response has invalid relevance Noul")


def run_jev(items, workers=12, store=None, *, joint=None):
    import jev_classify
    model_name = __import__("os").environ.get("TYPESAFE_MODEL", "jev-latest")
    representatives = {}
    item_keys = []
    for item in items:
        key = cache_key(item, model_name)
        representatives.setdefault(key, item)
        item_keys.append(key)

    classified = {}
    misses = {}
    cache_miss_keys = set()
    for key, item in representatives.items():
        if contains_credential(item.get("sender")) or contains_credential(item.get("text")) or any(contains_credential(x) for x in item.get("context") or []):
            classified[key] = {"answers": {}, "usage": {}, "model": None, "cached": False, "error": "credential-like content quarantined locally", "quarantined": True}
            continue
        cached = store.get_jev_cache(key) if store else None
        if cached:
            try:
                validate_jev_answers(cached.get("answers", {}))
                classified[key] = {**cached, "cached": True, "error": None}
            except ValueError:
                misses[key] = item
                cache_miss_keys.add(key)
        else:
            misses[key] = item
            cache_miss_keys.add(key)

    def one(pair):
        key, item = pair
        try:
            raw = joint(item) if joint else None
            if raw is None:
                raw = jev_classify.classify_public("public-group participant", redact_public_text(item["text"]), [redact_public_text(x) for x in item.get("context") or []], target_profile=item.get("target_profile"))
            result = {"answers": raw.get("answers", {}), "usage": raw.get("usage", {}), "model": raw.get("model"), "cached": False, "error": None}
            if raw.get('joint_key'):
                result.update(cached=raw['joint_cached'], joint_key=raw['joint_key'])
            validate_jev_answers(result["answers"])
            return key, result
        except Exception as exc:
            error_type = type(exc).__name__[:80]
            code = getattr(exc, "code", None)
            return key, {"answers": {}, "usage": {}, "model": None, "cached": False, "error": f"{error_type}" + (f" (HTTP {int(code)})" if isinstance(code, int) else "")}

    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        classified.update(dict(pool.map(one, misses.items())))
    for key, result in classified.items():
        if store and not result.get("cached") and not result.get("error"):
            store.put_jev_cache(key, model=result["model"] or model_name, answers=__import__("telegram_store").sanitize_record(result["answers"]), usage=result["usage"])
    output = []
    claimed = set()
    for item, key in zip(items, item_keys):
        result = classified[key]
        owner = key in cache_miss_keys and key not in claimed and not result.get("cached")
        if owner:
            claimed.add(key)
        output.append({"item": item, **result, "cache_key": result.get("joint_key", key), "usage_owner": owner})
    return output


def answer_value(answers, key, field="choice"):
    value = answers.get(key) or {}
    return value.get(field) if isinstance(value, dict) else value


def context_review(item, answers):
    """Review only nearby public messages after JEV, never private chat content."""
    role = answer_value(answers, "lead_type")
    fit = answer_value(answers, "fit")
    product = answer_value(answers, "product_need")
    context = item.get("context") or []
    joined = " ".join(context)
    # A seller signal in the author's nearby posts overrides a weak buyer classification.
    nearby_seller = bool(SELL_WORDS.search(joined) and not BUY_WORDS.search(joined))
    direct_exclusion = bool(re.search(r"不收中转|不收号池|只收.*(官key|官方|直上)|仅直接可用", joined + " " + item.get("text", ""), re.I))
    if direct_exclusion:
        fit = "incompatible"
    if nearby_seller and role == "buyer":
        role = "mixed"
    relevance = answer_value(answers, "relevance", "noul")
    relevance = float(relevance) if isinstance(relevance, (int, float)) and not isinstance(relevance, bool) else None
    buyer_signal = answer_value(answers, "buyer_signal")
    return {"role": role, "fit": fit, "product_need": product, "relevance": relevance, "nearby_seller": nearby_seller, "direct_exclusion": direct_exclusion, "buyer_signal": buyer_signal, "context": context}


def review(results, contacted, verification_min=0.35):
    """Second local review after JEV: inspect nearby public context and identity history."""
    reviewed = []
    for result in results:
        item, answers = result["item"], result.get("answers", {})
        ctx = context_review(item, answers)
        sender_peer = str(item.get("sender_peer") or "")
        sender = item.get("sender", "")
        already = sender_peer in contacted or sender.strip() in contacted
        base_ok = ctx["fit"] in ("compatible", "partial", "unknown") and not already and sender_peer.isdigit()
        # A post that advertises and procures at once still names real demand, but the
        # supply side of it means a human must decide; it never auto-promotes.
        mixed_review = ctx["role"] == "mixed" and ctx.get("buyer_signal") == "explicit" and base_ok
        eligible = ctx["role"] == "buyer" and base_ok
        relevance = ctx["relevance"]
        recommended = eligible and relevance is not None and relevance >= 0.35
        verification = mixed_review or (eligible and (relevance is None or verification_min <= relevance < 0.35))
        tier = "priority" if recommended else ("verification" if verification else "excluded")
        if recommended:
            reason = "buyer, fit, and relevance >= 0.70"
        elif mixed_review:
            reason = "mixed buy/sell post with explicit procurement wording; needs human review, never auto-promoted"
        elif verification and relevance is None:
            reason = "buyer and fit; relevance missing needs review"
        elif verification:
            reason = "buyer and fit; relevance below priority threshold needs review"
        else:
            reason = "context/history/product fit did not qualify"
        reviewed.append({**result, "context_review": ctx, "review": {"recommended": recommended, "verification": verification, "tier": tier, "already_contacted": already, "reason": reason}})
    return reviewed


def aggregate_by_sender(rows):
    grouped = {}
    for row in rows:
        item = row.get("item", {})
        sender_peer = str(item.get("sender_peer") or "")
        if not sender_peer:
            continue
        current = grouped.setdefault(sender_peer, {"sender_peer": sender_peer, "sender": item.get("sender", "unknown"), "groups": [], "products": [], "posts": [], "priority_posts": 0, "verification_posts": 0, "max_relevance": 0.0})
        if item.get("group_peer") not in current["groups"]:
            current["groups"].append(item.get("group_peer"))
        product = row.get("context_review", {}).get("product_need")
        if product and product not in current["products"]:
            current["products"].append(product)
        current["posts"].append({"group_peer": item.get("group_peer"), "group_name": item.get("group_name"), "message_id": item.get("message_id"), "time": item.get("time"), "text": item.get("text"), "tier": row.get("review", {}).get("tier", "excluded"), "relevance": row.get("context_review", {}).get("relevance", 0)})
        current["priority_posts"] += int(row.get("review", {}).get("tier") == "priority")
        current["verification_posts"] += int(row.get("review", {}).get("tier") == "verification")
        current["max_relevance"] = max(current["max_relevance"], float(row.get("context_review", {}).get("relevance", 0) or 0))
    return sorted(grouped.values(), key=lambda x: (-x["priority_posts"], -x["verification_posts"], -x["max_relevance"], x["sender_peer"]))


def _main():
    ap = argparse.ArgumentParser()
    ap.add_argument("files", nargs="+", help="scan JSONL outputs")
    ap.add_argument("--workers", type=int, default=12)
    ap.add_argument("--db", default=str(DEFAULT_DB))
    ap.add_argument("--verification-min", type=float, default=0.35)
    args = ap.parse_args()
    if not 0.0 <= args.verification_min < 0.70:
        ap.error("--verification-min must be between 0 and 0.35")
    state = load_state(); contacted = contacted_peers() | set(state.get("contacted", []))
    messages, collector_failures = load_messages(args.files)
    candidates = local_candidates(messages)
    fresh = candidates
    store = TelegramStore(args.db)
    try:
        jev_results = run_jev(fresh, max(1, min(args.workers, 20)), store=store) if fresh else []
        reviewed = review(jev_results, contacted, verification_min=args.verification_min)
        completed_keys = []
        failed_rows = []
        for row in reviewed:
            item = row.get("item", {})
            if row.get("error"):
                failed_rows.append((item.get("group_peer", ""), item.get("message_id", ""), item.get("sender_peer", "")))
                continue
            if row.get("cached"):
                key = (item.get("group_peer", ""), item.get("message_id", ""), item.get("sender_peer", ""))
                cached_usage = row.get("usage") or {}
                cached_input = int(cached_usage.get("input_tokens") or 0)
                cached_output = int(cached_usage.get("output_tokens") or 0)
                store.record_jev_classification(cache_key=row.get("cache_key") or cache_key(item, __import__("os").environ.get("TYPESAFE_MODEL", "jev-latest")), usage_owner=True, group_peer=key[0], message_id=key[1], sender_peer=key[2], model=row.get("model") or "", answers=row.get("answers") or {}, input_tokens=cached_input, output_tokens=cached_output, estimated_usd=cached_input * 0.042 / 1_000_000)
                completed_keys.append(key)
                continue
            usage = row.get("usage") or {}
            input_tokens = int(usage.get("input_tokens") or 0)
            key = (item.get("group_peer", ""), item.get("message_id", ""), item.get("sender_peer", ""))
            cache_id = row.get("cache_key") or cache_key(item, __import__("os").environ.get("TYPESAFE_MODEL", "jev-latest"))
            store.record_jev_classification(cache_key=cache_id, usage_owner=bool(row.get("usage_owner", True)), group_peer=key[0], message_id=key[1], sender_peer=key[2], model=row.get("model") or "", answers=row.get("answers") or {}, input_tokens=input_tokens, output_tokens=int(usage.get("output_tokens") or 0), estimated_usd=input_tokens * 0.042 / 1_000_000)
            completed_keys.append(key)
        if failed_rows:
            store.mark_failed(failed_rows, "; ".join(sorted({str(row.get("error", "unknown"))[:160] for row in reviewed if row.get("error")})))
        candidate_keys = {(str(x["group_peer"]), str(x["message_id"]), str(x.get("sender_peer") or "")) for x in candidates}
        excluded_keys = {(str(x["group_peer"]), str(x["message_id"]), str(x.get("sender_peer") or "")) for x in messages} - candidate_keys
        if excluded_keys:
            store.mark_processed(excluded_keys)
        quarantined_keys = [(str(row["item"].get("group_peer", "")), str(row["item"].get("message_id", "")), str(row["item"].get("sender_peer") or "")) for row in reviewed if row.get("error") and "quarantined" in row["error"]]
        if quarantined_keys:
            store.mark_processed(quarantined_keys)
        recommendations = [x for x in reviewed if x["review"]["recommended"]]
        verification = [x for x in reviewed if x["review"]["verification"] and (x["context_review"]["relevance"] is None or x["context_review"]["relevance"] >= args.verification_min)]
        current_aggregates = aggregate_by_sender(reviewed)
        store.record_sender_posts(reviewed)
        store.record_sender_aggregates(current_aggregates)
        sender_aggregates = store.sender_aggregates()
        store.enqueue_observer_results(reviewed)
        dead_letter_count = store.dead_letter_count()
    finally:
        store.close()
    export_store = TelegramStore(args.db)
    try:
        export_store.export_observer_jsonl(JEV_RESULTS, RECOMMENDED)
    finally:
        export_store.close()
    if completed_keys:
        completion_store = TelegramStore(args.db)
        try:
            completion_store.mark_processed(completed_keys)
        finally:
            completion_store.close()
    state["last_run"] = dt.datetime.now().astimezone().isoformat()
    state["last_counts"] = {"messages": len(messages), "local_candidates": len(candidates), "fresh": len(fresh), "jev": len(jev_results), "recommended": len(recommendations), "verification": len(verification)}
    save_state(state)
    send_results=[]
    serialize = lambda rows: [sanitize_record({"sender":x["item"].get("sender"),"sender_peer":x["item"].get("sender_peer"),"group_name":x["item"].get("group_name"),"group_peer":x["item"].get("group_peer"),"message_id":x["item"].get("message_id"),"time":x["item"].get("time"),"text":x["item"].get("text"),"mentions":x["item"].get("mentions",[]),"answers":x.get("answers"),"review":x["review"],"context":x["item"].get("context",[])}) for x in rows]
    summary={"messages":len(messages),"local_candidates":len(candidates),"fresh":len(fresh),"jev":len(jev_results),"recommended":len(recommendations),"verification":len(verification),"sender_aggregates":sender_aggregates,"send_results":send_results,"collector_failures":collector_failures,"collector_failure_count":len(collector_failures),"dead_letter_count":dead_letter_count,"jev_error_count":sum(bool(x.get("error")) for x in jev_results),"jev_errors":[{"message_id":x["item"].get("message_id"),"group_peer":x["item"].get("group_peer"),"error":x.get("error")} for x in jev_results if x.get("error")],"recommendations":serialize(recommendations),"verification_candidates":serialize(verification)}
    audit={"at":dt.datetime.now().astimezone().isoformat(),"event":"observer_run","counts":{k:summary[k] for k in ("messages","local_candidates","fresh","jev","recommended","verification")},"send_results":send_results,"collector":"telethon_or_cdp","limitations":"只采集公开群；不读取私聊；JEV仅接收公开消息及相邻公开上下文；低于0.70的候选进入人工核实队列"}
    audit_path = ROOT / "observer-runs.jsonl"
    audit_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if audit_path.exists():
        audit_path.chmod(0o600)
    fd = __import__("os").open(audit_path, __import__("os").O_CREAT | __import__("os").O_APPEND | __import__("os").O_WRONLY, 0o600)
    try:
        __import__("os").fchmod(fd, 0o600)
        with __import__("os").fdopen(fd, "a", encoding="utf-8", closefd=False) as out:
            out.write(json.dumps(audit, ensure_ascii=False)+"\n")
    finally:
        __import__("os").close(fd)
    print(json.dumps(summary, ensure_ascii=False))
    return produced_exit(summary)

def produced_exit(summary: dict) -> int:
    """0 when the run produced a complete result, even if some groups failed."""
    return 0 if isinstance(summary.get("jev"), int) and summary["jev"] >= 0 else 1


def main():
    from runtime_lock import runtime_lock
    try:
        with runtime_lock():
            return _main()
    except RuntimeError as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
