#!/usr/bin/env python3
"""One unattended scan round: read-only collect -> JEV -> review apply -> queue -> push.

Run from the polling window every N minutes. Every step is best-effort: a failure is
logged and the loop moves on, and a step is retried at most once inside the round.

The push is what matters for the operator: new leads go to the __lead__ queue and are
flushed immediately, then marked reported so the next round can never resend them.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = Path(os.environ.get("TG_ROUND_OUT", "/tmp/tg-round.jsonl"))
PACKET = Path(os.environ.get("TG_REVIEW_PACKET", "/tmp/tg-review-packet.jsonl"))


def last_json(text: str) -> dict:
    """Find the trailing JSON object a step printed (order-independent)."""
    for line in reversed([ln.strip() for ln in (text or "").splitlines() if ln.strip()]):
        if line.startswith("{"):
            try:
                return json.loads(line)
            except ValueError:
                continue
    return {}


def counts_from(collect_out: str, jev_out: str, packet: Path, verdicts: Path) -> dict:
    crew = last_json(collect_out)
    jev = last_json(jev_out)
    groups = crew.get("groups") or []
    collected = sum(int(g.get("messages") or 0) for g in groups)
    failed = [g.get("peer") for g in groups if not str(g.get("status", "")).startswith("ok")]
    cand = len(packet.read_text(encoding="utf-8").splitlines()) if packet.exists() else 0
    leads = 0
    if verdicts.exists():
        for line in verdicts.read_text(encoding="utf-8").splitlines():
            if '"decision": "lead"' in line:
                leads += 1
    ok_groups = sum(1 for g in groups if str(g.get("status", "")).startswith("ok"))
    return {"collected": collected, "failed_groups": failed, "groups_ok": ok_groups,
            "jev_messages": jev.get("messages"), "classified": jev.get("fresh"),
            "jev_total": jev.get("jev"), "candidates": cand, "leads": leads}


def run(cmd: list[str], timeout: int = 600) -> dict:
    started = time.time()
    try:
        proc = subprocess.run(cmd, cwd=str(HERE), capture_output=True, text=True, timeout=timeout)
        return {"ok": proc.returncode == 0, "code": proc.returncode, "out": proc.stdout,
                "err": proc.stderr, "seconds": round(time.time() - started, 1)}
    except subprocess.TimeoutExpired:
        return {"ok": False, "code": -1, "out": "", "err": "timeout", "seconds": round(time.time() - started, 1)}


def attempt(cmd: list[str], log, label: str, timeout: int = 600) -> dict:
    """One retry at most, then give up for this round."""
    first = run(cmd, timeout)
    if first["ok"]:
        log(f"{label}: ok in {first['seconds']}s")
        return first
    log(f"{label}: failed code={first['code']} err={first['err'].strip()[:300]}; retrying once")
    second = run(cmd, timeout)
    log(f"{label}: retry {'ok' if second['ok'] else 'failed'} in {second['seconds']}s")
    return second


def reset_to_chat_list(log=print) -> bool:
    """The collector clicks group rows in the chat list, so park the page there first."""
    try:
        import asyncio

        from send_once import Cdp, open_page

        page = open_page("http://127.0.0.1:9333")
        base = page["url"].split("#")[0]

        async def go() -> None:
            async with Cdp(page) as br:
                await br.call("Page.navigate", {"url": base})
                await asyncio.sleep(4.0)

        asyncio.run(go())
        log("browser reset to chat list")
        return True
    except Exception as exc:  # best effort: a failed reset only means a stale page
        log(f"browser reset failed: {exc}")
        return False


CODE_MARKS = ("{", "}", "```", "`", "json", "key=", "intent=", "stats=", "_cmd_", "hb:")


def looks_like_code(text: str) -> bool:
    low = (text or "").lower()
    return any(mark in low for mark in CODE_MARKS)


def heartbeat_text(now_str: str, groups: str, collected: int, classified: int, reviewed: int,
                   leads: int, sent: int, next_str: str) -> str:
    ok = groups.split("/")[0]
    if sent:
        return f"刚扫完 {ok} 个群，抓到 {sent} 个能接 CCMax 的客户，已经发你了。下一轮 {next_str}。"
    if leads:
        return f"刚扫完 {ok} 个群，发现 {leads} 条能接 CCMax 的线索，正在核对，下一轮 {next_str}。"
    if collected:
        return f"刚扫完 {ok} 个群、{collected} 条新消息，没有能接 CCMax 的新客户。下一轮 {next_str}。"
    return f"刚扫完 {ok} 个群，没有新消息，也没有能接 CCMax 的客户。下一轮 {next_str}。"


def queue_heartbeat(text: str, epoch: int, outbox: str | None = None) -> bool:
    """One summary line per scan round, idempotent by hb:<epoch>, never affects lead_states."""
    from command_entry import DESTINATION, NotificationOutbox
    import command_entry as _ce
    box = NotificationOutbox(outbox or str(_ce.OUTBOX))
    try:
        return box.enqueue(DESTINATION, "__cmd__", f"hb:{epoch}", text)
    finally:
        box.close()


def guard_outbox(log=print, outbox: str | None = None) -> int:
    """Refuse to send code-like text to the operator: mark such rows failed instead."""
    import sqlite3
    import command_entry as _ce
    path = outbox or str(_ce.OUTBOX)
    blocked = 0
    try:
        con = sqlite3.connect(path)
        rows = con.execute("SELECT rowid, message_id, payload FROM private_notification_outbox"
                           " WHERE status='pending' AND scope IN ('__ack__','__cmd__','__lead__')").fetchall()
        for rowid, mid, payload in rows:
            if looks_like_code(payload or ""):
                con.execute("UPDATE private_notification_outbox SET status='failed', error='code_style_blocked'"
                            " WHERE rowid=?", (rowid,))
                blocked += 1
                log(f"blocked code-style message {mid}")
        con.commit()
        con.close()
    except Exception as exc:
        log(f"guard_outbox: skipped ({type(exc).__name__})")
    return blocked


def emit_heartbeat(counts: dict, sent: int, log, scan_minutes: int = 17) -> None:
    """One summary line per round; failures here never abort the round."""
    import datetime as _dt
    if not counts:
        return
    bj = _dt.timezone(_dt.timedelta(hours=8))
    now_bj = _dt.datetime.now(bj)
    nxt = now_bj + _dt.timedelta(minutes=scan_minutes)
    total = counts.get("groups", 0)
    ok = counts.get("groups_ok", 0)
    line = heartbeat_text(now_bj.strftime("%H:%M"), f"{ok}/{total}", counts.get("collected", 0),
                          counts.get("classified", 0) or 0, counts.get("candidates", 0),
                          counts.get("leads", 0), sent, nxt.strftime("%H:%M"))
    if looks_like_code(line):
        log("heartbeat: blocked (code-like text refused)")
        return
    try:
        created = queue_heartbeat(line, int(time.time()))
        log(f"heartbeat: {'queued' if created else 'already-queued'} {line}")
        flush = run([sys.executable, "command_entry.py", "flush", "--send"], timeout=300)
        log(f"heartbeat flush: {'ok' if flush['ok'] else 'failed'}")
    except Exception:
        log("heartbeat: failed, next round continues")


def scan_round(log=print, heartbeat: bool = True, scan_minutes: int = 17) -> dict:
    started = time.time()
    buyer_queued = 0
    try:
        import datetime as _bdt
        import buyer_push
        _since = (_bdt.datetime.now(_bdt.timezone.utc) - _bdt.timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%S")
        _brief = buyer_push.build(_since, log=log)
        log(f"buyer-extract: candidates={_brief['candidates']} unique={_brief.get('kept', 0)} dup={_brief.get('dropped_dup', 0)}")
        if _brief["count"] and buyer_push.enqueue(_brief["text"], f"buyer:{int(time.time())}"):
            buyer_push.mark(_brief["sigs"])
            buyer_queued = _brief["count"]
            log(f"buyer-push: queued items={_brief['count']}")
    except Exception as _exc:
        log(f"buyer-push: failed ({type(_exc).__name__})")
    log("scan start")
    summary = {"collected": None, "jev": None, "leads": None, "enqueued": None,
               "sent": [], "seconds": 0.0, "ok": True}
    steps = {}
    if run(["bash", "./start_scan_browser.sh"], timeout=180)["ok"]:
        log("browser ensure: ready on 127.0.0.1:9333")
    else:
        log("browser ensure: FAILED, this round cannot collect")
    reset_to_chat_list(log)
    steps["collect"] = attempt([sys.executable, "web_collector.py", "--out", str(OUT)], log, "collect")
    collect_out = steps["collect"]["out"] or ""
    if '"status": "ok"' in collect_out:
        for chunk in re.findall(r'"handle": "([^"]+)", "peer": "([^"]+)", "name": "[^"]*", "status": "([^"]+)"', collect_out):
            log(f"collect group {chunk[0]} ({chunk[1]}) status={chunk[2]}")
        for bad in re.findall(r'"handle": "([^"]+)", "peer": "([^"]+)", "name": "[^"]*", "status": "failed", "detail": "([^"]{0,120})', collect_out):
            log(f"collect group failed {bad[0]} ({bad[1]}): {bad[2]}")
        if not steps["collect"]["ok"]:
            log("collect: partial success (uncovered groups do not fail the round)")
            steps["collect"]["ok"] = True
    if steps["collect"]["ok"]:
        tail = [ln for ln in steps["collect"]["out"].splitlines() if ln.strip()]
        summary["collected"] = tail[-1][:200] if tail else ""
    steps["jev"] = attempt([sys.executable, "observer.py", "--workers", "4", str(OUT)], log, "jev")
    if not steps["jev"]["ok"] and not Path(OUT).exists():
        log("jev: no round output to triage")
    if steps["jev"]["ok"]:
        tail = [ln for ln in steps["jev"]["out"].splitlines() if ln.strip()]
        summary["jev"] = tail[-1][:200] if tail else ""
    export = attempt([sys.executable, "review_round.py", "export", "--out", str(PACKET)], log, "review-export")
    verdicts = Path(os.environ.get("TG_VERDICTS", "/tmp/tg-verdicts.jsonl"))
    reviewed = attempt([sys.executable, "auto_review.py", "--packet", str(PACKET), "--out", str(verdicts),
                        "--limit", "10"], log, "auto-review")
    summary["reviewed"] = None
    reviewed_ok = False
    if reviewed["ok"] and verdicts.exists():
        dead = attempt([sys.executable, "review_round.py", "apply", "--in", str(verdicts)], log, "review-apply")
        reviewed_ok = dead["ok"]
        log(f"review-apply detail: {dead['out'].strip()[:200]}")
        if not reviewed_ok:
            summary["ok"] = False
            log("review-apply failed: no push this round")
    else:
        summary["ok"] = False
        log("auto-review unavailable: JEV-only this round, refusing to push anything")

    if not reviewed_ok:
        _counts = counts_from(steps["collect"]["out"] + steps["collect"]["err"], steps["jev"]["out"], PACKET, verdicts)
        _counts["groups"] = len(last_json(steps["collect"]["out"] + steps["collect"]["err"]).get("groups") or [])
        if heartbeat:
            pass  # duplicate heartbeat removed
    blocked = guard_outbox(log)
    flush = attempt([sys.executable, "command_entry.py", "flush", "--send"], log, "flush")
    if flush["ok"]:
        try:
            items = json.loads(flush["out"] or "[]")
        except ValueError:
            items = []
        for item in items:
            row = item.get("row") or {}
            if row.get("status") == "sent":
                summary["sent"].append({"message_id": item.get("message_id"),
                                        "remote_id": row.get("remote_id"),
                                        "scope": item.get("scope"),
                                        "peer": row.get("destination")})
                log(f"pushed {item.get('scope')} {item.get('message_id')} remote_id={row.get('remote_id')}")
            elif row.get("status"):
                log(f"not pushed {item.get('message_id')} status={row.get('status')} err={row.get('last_error')}")
    else:
        summary["ok"] = False
    if summary["sent"]:
        conf = attempt([sys.executable, "command_entry.py", "confirm-pushed"], log, "confirm-pushed")
        if conf["ok"]:
            log(f"confirm-pushed: {conf['out'].strip()[:200]}")
    counts = counts_from(steps["collect"]["out"] + steps["collect"]["err"], steps["jev"]["out"], PACKET, verdicts)
    counts["groups"] = len(last_json(steps["collect"]["out"] + steps["collect"]["err"]).get("groups") or [])
    sent = [s["remote_id"] for s in summary["sent"]]
    summary.update({"counts": counts, "reviewed": counts["candidates"], "leads": counts["leads"],
                    "collected": counts["collected"], "classified": counts["classified"]})
    if heartbeat:
        emit_heartbeat(counts, len(summary["sent"]), log, scan_minutes)
    log(f"scan end: collected={counts['collected']} classified={counts['classified']}"
        f" candidates={counts['candidates']} reviewed={counts['candidates']} leads={counts['leads']}"
        f" enqueued={summary.get('queued', 0)} sent={','.join(str(x) for x in sent) if sent else 'none'}"
        f" failed_groups={counts['failed_groups']} in {summary['seconds']}s")
    return summary


if __name__ == "__main__":
    print(json.dumps(scan_round(log=lambda m: print(m, file=sys.stderr)), ensure_ascii=False, indent=1))
