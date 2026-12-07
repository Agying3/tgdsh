#!/usr/bin/env python3
"""Time-boxed polling window for the operator command entry.

For at most one hour this loop reuses a single read-only Telegram Web CDP copy
(127.0.0.1:9333, headless, the existing scan profile), polls the verified private
chat, and flushes queued replies only when something new is waiting.

Deliberate limits:
  * one instance at a time (flock + pid file); a second start refuses and prints the pid;
  * the window is computed from the start time and never extended;
  * on exit it closes the scan browser and removes the lock, pid and stop files;
  * no crontab, no systemd timer, no keepalive ping, no attempt to defeat Instabox
    idle pause: if the machine stops, the loop is simply gone.
  * messages only ever go to peer 7378507277; group scopes are not flushable and
    `__round__` summaries are never touched.
"""
from __future__ import annotations

import argparse
import errno
import fcntl
import json
import os
import random
import subprocess
import sys
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
WINDOW_SECONDS = 60 * 60
INTERVAL = (15, 20)
LOCK = HERE / "poll-loop.lock"
PIDFILE = HERE / "poll-loop.pid"
STOPFILE = HERE / "poll-loop.stop"
LOG = HERE / "poll-loop.log"
DB = HERE / "telegram-observation.sqlite3"
OUTBOX = HERE / "private-notify.sqlite3"
SCOPE_LABEL = "__ack__/__cmd__/__lead__"


def now_stamp() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S%z")


def log_line(message: str, log_path: Path | str = LOG) -> None:
    with open(log_path, "a", encoding="utf-8") as fh:
        fh.write(f"[{now_stamp()}] {message}\n")
        fh.flush()


# --------------------------------------------------------------------------- lock

def acquire_lock(lock_path: Path | str = LOCK, pidfile: Path | str = PIDFILE):
    """Return (handle, None) on success or (None, existing_pid) when another instance holds it."""
    fh = open(lock_path, "a+")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        if exc.errno not in (errno.EACCES, errno.EAGAIN):
            raise
        fh.close()
        try:
            pid = Path(pidfile).read_text().strip()
        except OSError:
            pid = "unknown"
        return None, pid
    Path(pidfile).write_text(f"{os.getpid()}\n")
    return fh, None


def release_lock(fh, pidfile: Path | str = PIDFILE) -> None:
    try:
        fcntl.flock(fh, fcntl.LOCK_UN)
    except OSError:
        pass
    fh.close()
    for path in (pidfile, STOPFILE):
        try:
            Path(path).unlink()
        except OSError:
            pass


def read_pid(pidfile: Path | str = PIDFILE) -> int | None:
    try:
        return int(Path(pidfile).read_text().strip())
    except (OSError, ValueError):
        return None


def pid_alive(pid: int | None) -> bool:
    return bool(pid) and Path(f"/proc/{pid}").exists()


# --------------------------------------------------------------------------- subprocess steps

def pending_count(outbox: Path | str = OUTBOX) -> int:
    """Queued rows the loop is allowed to send (ack / reply / lead scopes, pending only)."""
    import sqlite3

    path = str(outbox)
    if not Path(path).exists():
        return 0
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
    try:
        row = conn.execute(
            "SELECT COUNT(*) FROM private_notification_outbox"
            " WHERE group_peer IN ('__ack__','__cmd__','__lead__') AND status='pending'"
        ).fetchone()
        return int(row[0])
    finally:
        conn.close()


def run_step(args: list[str], timeout: int = 240) -> dict:
    cmd = ["bash", args[0], *args[1:]] if args[0].endswith(".sh") else [sys.executable, *args]
    proc = subprocess.run(cmd, cwd=str(HERE), capture_output=True, text=True, timeout=timeout)
    return {"code": proc.returncode, "out": proc.stdout, "err": proc.stderr}


def default_poll() -> dict:
    res = run_step(["command_entry.py", "poll"])
    try:
        report = json.loads(res["out"] or "{}")
    except ValueError:
        report = {}
    return {"code": res["code"], "report": report, "err": res["err"]}


def default_flush() -> dict:
    res = run_step(["command_entry.py", "flush", "--send"])
    try:
        items = json.loads(res["out"] or "[]")
    except ValueError:
        items = []
    return {"code": res["code"], "items": items, "err": res["err"]}


def ensure_browser(log_fn=log_line) -> None:
    res = run_step(["./start_scan_browser.sh"], timeout=120)
    log_fn(f"browser ensure: {res['out'].strip() or res['err'].strip()}")


def stop_browser(log_fn=log_line) -> None:
    out = subprocess.run(["bash", "-c",
                          "ss -ltnp 2>/dev/null | grep ':9333' | grep -o 'pid=[0-9]*' | cut -d= -f2 | head -1"],
                         capture_output=True, text=True).stdout.strip()
    if out:
        try:
            os.kill(int(out), 15)
            log_fn(f"browser stopped (pid {out})")
        except (ProcessLookupError, ValueError):
            log_fn("browser already gone")
    else:
        log_fn("browser not running at exit")


# --------------------------------------------------------------------------- window

def run_window(*, max_seconds: int = WINDOW_SECONDS, clock=time.time, sleep=time.sleep,
               poll=default_poll, flush=default_flush, pending=pending_count,
               browser_start=ensure_browser, browser_stop=stop_browser,
               log_fn=log_line, stop_file: Path | str = STOPFILE,
               interval: tuple[int, int] = INTERVAL, jitter=random.uniform,
               scan=None, scan_interval_seconds: int = 0) -> dict:
    """Poll until the window closes, flushing only when something is queued."""
    started = clock()
    deadline = started + max_seconds
    rounds = sent = 0
    summary = {"started": started, "deadline": deadline, "rounds": 0, "sent": 0, "stopped": "window"}
    browser_start(log_fn=log_fn)
    next_scan = clock()
    scans = 0
    try:
        while clock() < deadline:
            if Path(stop_file).exists():
                summary["stopped"] = "stop-flag"
                break
            if scan is not None and scan_interval_seconds > 0 and clock() >= next_scan:
                scans += 1
                try:
                    result = scan()
                    log_fn(f"auto-scan #{scans}: {json.dumps(result, ensure_ascii=False)[:400]}")
                except Exception:
                    log_fn("auto-scan error: " + traceback.format_exc().replace("\n", " | ")[:900])
                next_scan = clock() + scan_interval_seconds
            rounds += 1
            try:
                report = poll()
                if report.get("code") not in (0, None):
                    log_fn(f"poll failed code={report.get('code')} err={str(report.get('err'))[:300]}")
                    browser_start(log_fn=log_fn)
                    report = poll()
                results = (report.get("report") or {}).get("results") or []
                incoming = (report.get("report") or {}).get("incoming")
                queued = pending()
                fresh = [r for r in results if r.get("first_time")]
                log_fn(f"poll #{rounds}: incoming={incoming} handled={len(results)} new={len(fresh)}"
                       f" intents={[r.get('intent') for r in fresh]} pending={queued}")
                if queued > 0:
                    out = flush()
                    for item in out.get("items") or []:
                        row = item.get("row") or {}
                        if row.get("status") == "sent":
                            sent += 1
                            log_fn(f"sent {item.get('scope')} {item.get('message_id')}"
                                   f" remote_id={row.get('remote_id')} len={len(row.get('payload') or '')}")
                        elif row.get("status"):
                            log_fn(f"not sent {item.get('message_id')} status={row.get('status')}"
                                   f" error={row.get('last_error')}")
                    if out.get("err"):
                        log_fn(f"flush stderr: {out['err'].strip()[:400]}")
            except Exception:
                log_fn("error: " + traceback.format_exc().replace("\n", " | ")[:1200])
            remaining = deadline - clock()
            if remaining <= 0:
                break
            sleep(min(jitter(*interval), remaining))
    finally:
        summary.update({"rounds": rounds, "sent": sent, "ended": clock(), "scans": scans})
        log_fn(f"window closed: stopped={summary['stopped']} rounds={rounds} sent={sent}")
        browser_stop(log_fn=log_fn)
    return summary


# --------------------------------------------------------------------------- cli

def cmd_start(args) -> int:
    fh, existing = acquire_lock(args.lock, args.pidfile)
    if fh is None:
        print(f"already running: pid {existing} (lock {args.lock})")
        return 3
    if Path(args.stop_file).exists():
        Path(args.stop_file).unlink()
    log_line(f"=== window start pid={os.getpid()} max={args.max_seconds}s interval={INTERVAL}", args.log)
    scan_fn = None
    if args.auto_scan_minutes > 0:
        from auto_scan import scan_round

        scan_fn = lambda: scan_round(log=lambda m: log_line(m, args.log),
                                     heartbeat=args.heartbeat == "on",
                                     scan_minutes=args.auto_scan_minutes)
    try:
        summary = run_window(max_seconds=args.max_seconds, log_fn=lambda m: log_line(m, args.log),
                             stop_file=args.stop_file, pending=lambda: pending_count(args.outbox),
                             scan=scan_fn, scan_interval_seconds=max(0, args.auto_scan_minutes) * 60)
    finally:
        release_lock(fh, args.pidfile)
    print(json.dumps({"started": summary["started"], "ended": summary["ended"],
                      "rounds": summary["rounds"], "sent": summary["sent"],
                      "stopped": summary["stopped"], "log": str(args.log)}, ensure_ascii=False))
    return 0


def cmd_status(args) -> int:
    pid = read_pid(args.pidfile)
    info = {"pid": pid, "alive": pid_alive(pid), "lock": str(args.lock), "log": str(args.log),
            "stop_flag": Path(args.stop_file).exists(), "pending": pending_count(args.outbox)}
    if Path(args.log).exists():
        info["log_tail"] = Path(args.log).read_text(encoding="utf-8").splitlines()[-5:]
    print(json.dumps(info, ensure_ascii=False, indent=1))
    return 0


def cmd_stop(args) -> int:
    Path(args.stop_file).write_text(f"{now_stamp()}\n")
    pid = read_pid(args.pidfile)
    print(json.dumps({"stop_flag": str(args.stop_file), "pid": pid, "alive": pid_alive(pid),
                      "note": "flag set; the loop exits at its next check, then clears lock and browser"},
                     ensure_ascii=False))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Time-boxed polling window")
    ap.add_argument("mode", choices=("start", "status", "stop"))
    ap.add_argument("--max-seconds", type=int, default=WINDOW_SECONDS)
    ap.add_argument("--lock", default=str(LOCK))
    ap.add_argument("--pidfile", default=str(PIDFILE))
    ap.add_argument("--stop-file", default=str(STOPFILE))
    ap.add_argument("--log", default=str(LOG))
    ap.add_argument("--outbox", default=str(OUTBOX))
    ap.add_argument("--heartbeat", choices=("on", "off"), default="on",
                    help="send one summary line to the operator after every scan (default on)")
    ap.add_argument("--auto-scan-minutes", type=int, default=12,
                    help="run a full scan+push round every N minutes; 0 disables scanning")
    args = ap.parse_args()
    return {"start": cmd_start, "status": cmd_status, "stop": cmd_stop}[args.mode](args)


if __name__ == "__main__":
    raise SystemExit(main())
