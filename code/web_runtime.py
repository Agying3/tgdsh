#!/usr/bin/env python3
"""Windows-oriented Telegram Web runner; only the operator chat can receive messages."""
from __future__ import annotations

import argparse
import importlib
import json
import os
import sqlite3
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import command_entry as commands
import observer
import review_round
import gotd_collector
from dsh_review import DSHSessionAdapter, DSHUnavailable, ReviewQueue, default_adapter
from review_notify import NotificationOutbox
from telegram_store import TelegramStore

SCAN_SECONDS = 17 * 60
POLL_SECONDS = 17


@dataclass
class Config:
    data: Path
    groups: Path
    cdp: str = "http://127.0.0.1:9333"
    scroll: int = 3
    interval: int = SCAN_SECONDS
    threshold: float = 0.50
    context: int = 20
    target_profile: str = "default"
    message_limit: int = 200

    @property
    def database(self): return self.data / "telegram-observation.sqlite3"
    @property
    def outbox(self): return self.data / "private-notify.sqlite3"
    @property
    def audit(self): return self.data / "command-entry.sqlite3"
    @property
    def lock(self): return self.data / "web-runtime.lock"
    @property
    def stop(self): return self.data / "web-runtime.stop"
    @property
    def status_file(self): return self.data / "web-runtime-status.json"


def default_groups_file(data: Path | None = None) -> Path:
    if data is None:
        local = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        data = local / "DSHTargetBot"
    return (Path(data) / "gotd-cli" / "groups.json").resolve()


def load_runtime_settings(data: Path, groups: Path) -> dict:
    """Read optional local settings without copying or contacting Telegram."""
    values = {}
    for path in (data / "gotd-cli" / "runtime.json", data / "runtime.json", data.parent / "gotd-cli" / "runtime.json", groups):
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(raw, dict):
            values.update({k: raw[k] for k in ("interval", "threshold", "context", "target_profile", "scroll", "message_limit", "jev_endpoint", "jev_model", "review_endpoint", "review_model", "review_profile", "review_adapter_module") if k in raw})
    return values


class InstanceLock:
    """OS-held file lock survives stale lock files and is released by a process crash."""
    def __init__(self, path):
        self.path = path
        self.handle = None

    def acquire(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = open(self.path, "a+b")
        try:
            if os.name == "nt":
                import msvcrt
                handle.seek(0, 2)
                if handle.tell() == 0:
                    handle.write(b"0"); handle.flush()
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.close()
            return False
        self.handle = handle
        return True

    def release(self):
        if self.handle is not None:
            self.handle.close()
            self.handle = None


def status(config):
    lock = InstanceLock(config.lock)
    if lock.acquire():
        lock.release()
        running = False
    else:
        running = True
    try:
        details = json.loads(config.status_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        details = {}
    paused = False
    if config.audit.exists():
        store = commands.CommandStore(str(config.audit))
        try: paused = store.scans_paused()
        finally: store.close()
    return {**details, "running": running, "scans_paused": paused,
            "collection_status": "paused" if paused else "active",
            "operator_enabled": commands.entry_enabled(config.data / "command-entry.enabled"),
            "stop_requested": running and config.stop.exists()}


def write_status(config, **values):
    tmp = config.status_file.with_suffix(".tmp")
    tmp.write_text(json.dumps(values, ensure_ascii=False), encoding="utf-8")
    tmp.replace(config.status_file)


def _default_collect(config):
    groups = gotd_collector.load_groups(config.groups)
    if not groups:
        raise RuntimeError("no enabled groups configured")
    result = gotd_collector.GotdCollector().collect_batch(
        groups, config.database, limit=max(1, config.message_limit), discover=True
    )
    return result.items, result.report


class DirectModelAdapter(DSHSessionAdapter):
    """Boundary for an injected model; map its generic target_fit to legacy ccmax_fit.

    # @ADR-0001：采集仅走 gotd/cli 只读边界；复核模型保持可替换且不扩大 Telegram 能力。
    """
    name = "direct-model"

    def __init__(self, model):
        self.model = model
        self.interface_verified = bool(getattr(model, "interface_verified", True))

    def __getattr__(self, name):
        return getattr(self.model, name)

    @property
    def available(self):
        return bool(self.interface_verified and callable(getattr(self.model, "review", None)))

    def review(self, candidate):
        raw = self.model.review(candidate)
        if isinstance(raw, dict) and "ccmax_fit" not in raw and "target_fit" in raw:
            raw = {**raw, "ccmax_fit": raw.get("target_fit")}
        return raw


class ThresholdAdapter(DSHSessionAdapter):
    def __init__(self, adapter, threshold):
        self.adapter, self.threshold = adapter, float(threshold)
        self.name = getattr(adapter, "name", "model")
        self.interface_verified = bool(getattr(adapter, "interface_verified", False))

    @property
    def available(self):
        return bool(getattr(self.adapter, "available", False))

    def review(self, candidate):
        if float(candidate.get("purchase_intent_score") or 0) <= self.threshold:
            raise DSHUnavailable("candidate is below configured review threshold")
        return self.adapter.review(candidate)


def _enqueue_leads(database, outbox):
    """Store the sender dedupe marker and outbox record in the same transaction."""
    db = sqlite3.connect(database)
    db.row_factory = sqlite3.Row
    try:
        rows = db.execute("""SELECT q.group_peer,q.message_id,q.sender_peer,m.sender,m.text,
                   m.message_time,g.group_name,r.purchase_intent_score,r.decision,r.ccmax_fit,r.reason,r.evidence
            FROM review_queue q JOIN llm_reviews r ON r.group_peer=q.group_peer
             AND r.message_id=q.message_id AND r.sender_peer=q.sender_peer
            JOIN messages m ON m.group_peer=q.group_peer AND m.message_id=q.message_id
             AND m.sender_peer=q.sender_peer
            LEFT JOIN groups g ON g.group_peer=q.group_peer
            WHERE q.status='completed' AND r.decision='lead' AND r.ccmax_fit='yes'
             AND r.purchase_intent_score>0.5 AND q.sender_peer GLOB '[0-9]*'
            ORDER BY r.purchase_intent_score DESC""").fetchall()
    finally:
        db.close()
    box = NotificationOutbox(str(outbox))
    try:
        box.db.execute("CREATE TABLE IF NOT EXISTS web_reported_senders(sender_peer TEXT PRIMARY KEY, message_id TEXT NOT NULL)")
        created = 0
        for row in rows:
            peer = str(row["sender_peer"])
            if not peer.isdecimal():
                continue
            key = f"lead:{row['group_peer']}:{row['message_id']}"
            payload = (f"复核目标：{row['sender']}\n群名：{row['group_name'] or '(未记录)'}（{row['group_peer']}）\n"
                       f"时间：{row['message_time'] or '(未记录)'} · 消息 {row['message_id']}\n"
                       f"JEV purchase_intent_score：{row['purchase_intent_score']:.2f}\n"
                       f"原文摘录：{row['text'][:1200]}\nDSH decision：{row['decision']}\n"
                       f"适配度：{row['ccmax_fit']}\n理由：{row['reason'][:500]}\n原文证据：{row['evidence'][:500]}")
            box.db.execute("BEGIN IMMEDIATE")
            try:
                marker = box.db.execute("INSERT OR IGNORE INTO web_reported_senders VALUES(?,?)", (peer, key))
                if marker.rowcount:
                    created += int(box.enqueue(commands.DESTINATION, commands.LEAD_SCOPE, key, payload))
                box.db.execute("COMMIT")
            except BaseException:
                box.db.execute("ROLLBACK")
                raise
        return created
    finally:
        box.close()


class WebRuntime:
    def __init__(self, config, *, collector=None, jev=None, adapter=None, poll=None, flush=None):
        self.config = config
        self.collector = collector or _default_collect
        self.jev = jev or observer.run_jev
        self.adapter = DirectModelAdapter(adapter) if adapter is not None else default_adapter()
        if not callable(getattr(self.adapter, "review", None)):
            raise TypeError("adapter must supply review(candidate)")
        self.poll = poll or commands.poll_once
        self.flush = flush or commands.flush_replies
        self.operator_enabled = False

    def prepare(self):
        self.config.data.mkdir(parents=True, exist_ok=True)
        commands.LEAD_STATES = str(self.config.data / "lead-states.sqlite3")
        commands.GROUP_NAMES = str(self.config.data / "group-names.json")
        commands.ENABLE_MARKER = self.config.data / "command-entry.enabled"
        if commands.entry_enabled(commands.ENABLE_MARKER):
            self.operator_enabled = True
        else:
            gate = commands.enable_entry(commands.ENABLE_MARKER)
            self.operator_enabled = bool(gate.get("enabled") and commands.entry_enabled(commands.ENABLE_MARKER))
        store = TelegramStore(str(self.config.database))
        store.close()
        queue = ReviewQueue(self.config.database)
        try:
            recovered = queue.recover_running()
        finally:
            queue.close()
        box = NotificationOutbox(self.config.outbox)
        try:
            box.recover_interrupted()
        finally:
            box.close()
        audit = commands.CommandStore(str(self.config.audit))
        try:
            audit.db.execute("UPDATE pending_instructions SET status='queued' WHERE status='running'")
            audit.db.commit()
        finally:
            audit.close()
        return recovered

    def review_pending(self, enqueue_candidates=False):
        conn = review_round.connect(str(self.config.database))
        queue = ReviewQueue(self.config.database)
        try:
            added = review_round.queue_candidates(conn, queue) if enqueue_candidates else 0
            if self.config.context != 20:
                for row in queue.db.execute("SELECT group_peer,message_id,sender_peer,payload_json FROM review_queue WHERE status='pending'").fetchall():
                    payload = json.loads(row["payload_json"])
                    count = max(0, int(self.config.context))
                    payload["context_before"] = payload.get("context_before", [])[-count:] if count else []
                    payload["context_after"] = payload.get("context_after", [])[:count]
                    queue.db.execute("UPDATE review_queue SET payload_json=? WHERE group_peer=? AND message_id=? AND sender_peer=?",
                                     (json.dumps(payload, ensure_ascii=False), row["group_peer"], row["message_id"], row["sender_peer"]))
            processed = []
            review_error = None
            if queue.status()["pending"]:
                try:
                    if callable(getattr(self.adapter, "start", None)) and not self.adapter.available:
                        self.adapter.start()
                except Exception as exc:
                    review_error = type(exc).__name__
                active = self.adapter if getattr(self.adapter, "interface_verified", False) and getattr(self.adapter, "available", False) else default_adapter()
                processed = queue.run(ThresholdAdapter(active, self.config.threshold))
            counts = queue.status()
        finally:
            queue.close(); conn.close()
        notified = _enqueue_leads(self.config.database, self.config.outbox)
        return {"enqueued": added, "reviewed": sum(r.get("status") == "completed" for r in processed), "queue": counts,
                "lead_notifications": notified, "flushed": len(self.flush(self.config.cdp, str(self.config.outbox), send=True, dry_run=False)) if self.operator_enabled else 0,
                "review_error": review_error,
                "review_adapter": "available" if getattr(self.adapter, "available", False) else "unavailable_unconfigured_or_unverified"}

    def scan(self):
        control = commands.CommandStore(str(self.config.audit))
        try:
            if control.scans_paused():
                return {"paused": True, "stored": 0, "groups": 0, "queue": {"pending": 0},
                        "lead_notifications": 0, "review_adapter": "not_run_paused"}
        finally:
            control.close()
        try:
            if not callable(self.jev):
                raise RuntimeError("JEV is not configured")
            items, report = self.collector(self.config)
            collector_error = "all_groups_failed" if report and all(r.get("status") == "failed" for r in report) else None
        except Exception as exc:
            items, report = [], []
            collector_error = type(exc).__name__
        store = TelegramStore(str(self.config.database))
        try:
            stored = store.insert_messages(items)
            peers = [row[0] for row in store.conn.execute("SELECT DISTINCT group_peer FROM messages WHERE processed=0 AND dead_letter=0")]
            pending = [item for peer in peers for item in store.pending_messages(peer, 300)]
            for item in pending:
                item["target_profile"] = self.config.target_profile
            results = self.jev(pending, workers=4, store=store) if pending else []
            for result in results:
                item = result["item"]
                key = (str(item["group_peer"]), str(item["message_id"]), str(item.get("sender_peer") or ""))
                if result.get("error"):
                    store.mark_failed([key], str(result["error"]))
                    continue
                usage = result.get("usage") or {}
                store.record_jev_classification(cache_key=result["cache_key"], usage_owner=bool(result.get("usage_owner", True)),
                    group_peer=key[0], message_id=key[1], sender_peer=key[2], model=result.get("model") or "",
                    answers=result.get("answers") or {}, input_tokens=int(usage.get("input_tokens") or 0),
                    output_tokens=int(usage.get("output_tokens") or 0))
                store.mark_processed([key])
        finally:
            store.close()
        return {"stored": stored, "groups": len(report), "collector_error": collector_error,
                **self.review_pending(enqueue_candidates=True)}

    def report(self):
        conn = sqlite3.connect(self.config.database)
        try:
            completed = {(str(g), str(m), str(s)) for g, m, s in conn.execute(
                "SELECT group_peer,message_id,sender_peer FROM review_queue WHERE status='completed'")}
        finally:
            conn.close()
        rows = [r for r in commands.candidate_rows(str(self.config.database), limit=200)
                if float(r.get("purchase_intent_score") or 0) > 0.5
                and (str(r.get("group_peer")), str(r.get("message_id")), str(r.get("sender_peer"))) in completed]
        return commands.render_targets(rows)

    def consume_instructions(self):
        store = commands.CommandStore(str(self.config.audit))
        scanned = False
        paused = store.scans_paused()
        try:
            entries = store.db.execute("SELECT id,peer,message_id,intent FROM pending_instructions WHERE status='queued' ORDER BY id").fetchall()
            for entry in entries:
                ident, peer, mid, intent = entry
                if str(peer) != commands.ALLOWED_PEER or intent not in ("scan", "review", "report", "pause_scan", "resume_scan"):
                    store.db.execute("UPDATE pending_instructions SET status='failed',updated_at=CURRENT_TIMESTAMP WHERE id=?", (ident,))
                    store.db.commit()
                    continue
                store.db.execute("UPDATE pending_instructions SET status='running',updated_at=CURRENT_TIMESTAMP WHERE id=? AND status='queued'", (ident,))
                store.db.commit()
                try:
                    if intent == "pause_scan":
                        store.set_scans_paused(True)
                        paused = True
                        result = "群扫描和分析已暂停；运营私聊监听继续。可发“启动采集”恢复。"
                    elif intent == "resume_scan":
                        store.set_scans_paused(False)
                        paused = False
                        result = "群扫描和分析已恢复；运营私聊监听继续。"
                    elif intent == "scan" and paused:
                        raise RuntimeError("采集已暂停，请先发送“启动采集”")
                    elif intent == "scan":
                        data = self.scan()
                        scanned = True
                        result = f"扫描完成：新增 {data['stored']} 条，待复核 {data['queue']['pending']} 条。"
                        if data.get("collector_error"):
                            result = f"采集不可用（{data['collector_error']}）；已处理本地待处理消息。待复核 {data['queue']['pending']} 条。"
                    elif intent == "review" and paused:
                        raise RuntimeError("分析已暂停，请先发送“启动采集”")
                    elif intent == "review":
                        data = self.review_pending()
                        result = f"复核处理 {data['reviewed']} 条，待复核 {data['queue']['pending']} 条；复核模型 {data['review_adapter']}。"
                    else:
                        result = self.report()
                    box = NotificationOutbox(self.config.outbox)
                    try:
                        box.enqueue(commands.DESTINATION, commands.REPLY_SCOPE, f"cmd:{commands.ALLOWED_PEER}:{mid}:result", result)
                    finally:
                        box.close()
                    store.db.execute("UPDATE pending_instructions SET status='completed',updated_at=CURRENT_TIMESTAMP WHERE id=?", (ident,))
                except Exception as exc:
                    store.db.execute("UPDATE pending_instructions SET status='failed',updated_at=CURRENT_TIMESTAMP WHERE id=?", (ident,))
                    box = NotificationOutbox(self.config.outbox)
                    try:
                        box.enqueue(commands.DESTINATION, commands.REPLY_SCOPE, f"cmd:{commands.ALLOWED_PEER}:{mid}:result",
                                    f"{intent} 执行失败（{type(exc).__name__}），请检查状态。")
                    finally:
                        box.close()
                store.db.commit()
        finally:
            store.close()
        return {"scanned": scanned, "paused": paused}

    def poll_operator(self):
        if not self.operator_enabled:
            return {"identity_ok": False, "disabled": "command_entry_offline_gate_failed"}
        store = commands.CommandStore(str(self.config.audit))
        try:
            result = self.poll(self.config.cdp, store, str(self.config.database), False)
            if not result.get("identity_ok"):
                return result
            for item in result.get("results", []):
                if not item.get("allowed") or not item.get("first_time"):
                    continue
                mid = str(item.get("message_id") or "")
                if not mid:
                    continue
                if commands.should_ack(item):
                    commands.queue_ack(mid, outbox=str(self.config.outbox))
                if item.get("reply"):
                    commands.queue_reply(store, mid, item["reply"], outbox=str(self.config.outbox))
            return result
        finally:
            store.close()


def run(config, adapter=None):
    lock = InstanceLock(config.lock)
    if not lock.acquire():
        raise RuntimeError("another web runtime is running")
    try:
        runtime = WebRuntime(config, adapter=adapter)
        config.stop.unlink(missing_ok=True)
        recovered = runtime.prepare()
        next_scan = next_poll = time.monotonic()
        state = {"pid": os.getpid(), "recovered": recovered, "review_adapter": "unavailable_unconfigured_or_unverified"}
        state["operator_enabled"] = bool(getattr(runtime, "operator_enabled", False))
        control = commands.CommandStore(str(config.audit))
        try:
            state["scans_paused"] = control.scans_paused()
        finally:
            control.close()
        while not config.stop.exists():
            now = time.monotonic()
            if now >= next_scan and not state["scans_paused"]:
                try:
                    state["scan"] = runtime.scan()
                    state["review_adapter"] = state["scan"].get("review_adapter", state["review_adapter"])
                    state.pop("scan_error", None)
                except Exception as exc:
                    state["scan_error"] = type(exc).__name__
                next_scan = time.monotonic() + max(1, int(config.interval))
                write_status(config, **state)
            if time.monotonic() >= next_poll:
                next_poll = time.monotonic() + POLL_SECONDS
                try:
                    result = runtime.poll_operator()
                    state["operator_identity_ok"] = bool(result.get("identity_ok"))
                    control_result = runtime.consume_instructions() if runtime.operator_enabled else {"scanned": False, "paused": state["scans_paused"]}
                    state["scans_paused"] = control_result["paused"]
                    if control_result["scanned"]:
                        next_scan = time.monotonic() + SCAN_SECONDS
                    if result.get("identity_ok") and runtime.operator_enabled:
                        runtime.flush(config.cdp, str(config.outbox), send=True, dry_run=False)
                    state.pop("poll_error", None)
                except Exception as exc:
                    state["poll_error"] = type(exc).__name__
                write_status(config, **state)
            time.sleep(min(1.0, max(0.01, min(next_scan, next_poll) - time.monotonic())))
    finally:
        lock.release()


def main():
    local_app_data = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local").resolve()
    product_data = local_app_data / "DSHTargetBot"
    default_data = product_data / "web-runtime"
    bundled_groups = default_groups_file(product_data)
    ap = argparse.ArgumentParser(description="Telegram Web runtime")
    ap.add_argument("mode", choices=("run", "stop", "status"))
    ap.add_argument("--data-dir", type=Path, default=default_data)
    ap.add_argument("--groups", type=Path, default=bundled_groups)
    ap.add_argument("--cdp", default="http://127.0.0.1:9333")
    ap.add_argument("--scroll", type=int, default=3)
    ap.add_argument("--interval", type=int)
    ap.add_argument("--threshold", type=float)
    ap.add_argument("--context", type=int)
    ap.add_argument("--target-profile")
    args = ap.parse_args()
    data_dir = args.data_dir.resolve()
    try:
        data_dir.relative_to(product_data)
    except ValueError:
        ap.error("--data-dir must be inside this user's %LOCALAPPDATA%\\DSHTargetBot directory")
    cdp = urlsplit(args.cdp)
    if cdp.scheme != "http" or cdp.hostname not in ("127.0.0.1", "localhost") or cdp.username or cdp.password:
        ap.error("--cdp must use a local loopback HTTP endpoint")
    if args.scroll < 0:
        ap.error("--scroll must be non-negative")
    settings = load_runtime_settings(product_data, args.groups.resolve())
    interval = args.interval if args.interval is not None else int(settings.get("interval", SCAN_SECONDS))
    threshold = args.threshold if args.threshold is not None else float(settings.get("threshold", 0.50))
    context = args.context if args.context is not None else int(settings.get("context", 20))
    target_profile = args.target_profile or str(settings.get("target_profile", "default"))
    message_limit = int(settings.get("message_limit", 200))
    if interval < 1 or threshold < 0.50 or threshold >= 1 or context < 0 or message_limit < 1:
        ap.error("interval must be positive, threshold in [0.50,1), context non-negative")
    config = Config(data_dir, args.groups.resolve(), args.cdp, args.scroll, interval, threshold, context, target_profile, message_limit)
    try:
        config.groups.relative_to(product_data)
    except ValueError:
        ap.error("--groups must be inside this user's %LOCALAPPDATA%\\DSHTargetBot directory")
    if args.mode == "run" and not config.groups.is_file():
        ap.error(f"groups configuration not found: {config.groups}")
    if args.mode == "run":
        required = {
            "JEV endpoint": settings.get("jev_endpoint"),
            "JEV model": settings.get("jev_model"),
            "target profile": target_profile if target_profile != "default" else settings.get("target_profile"),
            "new TYPESAFE_API_KEY environment variable": os.environ.get("TYPESAFE_API_KEY"),
            "review endpoint": settings.get("review_endpoint"),
            "review model": settings.get("review_model"),
            "review profile": settings.get("review_profile"),
            "review adapter module": settings.get("review_adapter_module"),
        }
        missing = [name for name, value in required.items() if not str(value or "").strip()]
        if missing:
            ap.error("runtime is fail-closed; missing local configuration: " + ", ".join(missing))
        import jev_classify
        jev_classify.URL = str(settings["jev_endpoint"])
        os.environ["TYPESAFE_MODEL"] = str(settings["jev_model"])
        module = importlib.import_module(str(settings["review_adapter_module"]))
        factory = getattr(module, "create_adapter", None)
        if not callable(factory):
            ap.error("review adapter module must export create_adapter(endpoint, model, profile)")
        try:
            review_model = factory(endpoint=settings["review_endpoint"], model=settings["review_model"], profile=settings["review_profile"])
        except Exception as exc:
            ap.error(f"review adapter initialization failed: {type(exc).__name__}")
        if not callable(getattr(review_model, "review", None)):
            ap.error("review adapter must implement review(candidate)")
    if args.mode == "status":
        print(json.dumps(status(config), ensure_ascii=False))
        return 0
    if args.mode == "stop":
        current = status(config)
        if current["running"]:
            config.stop.touch()
        print(json.dumps({"stop_requested": current["running"]}))
        return 0
    run(config, adapter=review_model)
    return 0


if __name__ == "__main__":
    sys.exit(main())
