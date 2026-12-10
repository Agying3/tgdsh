#!/usr/bin/env python3
"""Windows-oriented Telegram Web runner; only the operator chat can receive messages."""
from __future__ import annotations

import argparse
import importlib
import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import nullcontext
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
RECOVERY_SECONDS = 300
OPERATOR_RECOVERY_SECONDS = 30
WATCH_RETRY_SECONDS = 30
REVIEW_RETRY_SECONDS = 60
QUIET_SECONDS = 2 * 60
MAX_BATCH = 50
REVIEW_SLICE = 5
LIVE_LEAD_SCOPE = "__lead_live__"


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
    tg_executable: Path | None = None
    tg_config: Path | None = None
    tg_proxy: str = ""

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
        data = product_data_dir()
    return (Path(data) / "gotd-cli" / "groups.json").resolve()


def product_data_dir() -> Path:
    """Resolve the private install root, allowing packaged-app redirection overrides."""
    configured = os.environ.get("DSHTARGETBOT_HOME")
    if configured:
        return Path(configured).expanduser().resolve()
    local = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    return (local / "DSHTargetBot").resolve()


def load_runtime_settings(data: Path, groups: Path) -> dict:
    """Read optional local settings without copying or contacting Telegram."""
    values = {}
    for path in (data / "gotd-cli" / "runtime.json", data / "runtime.json", data.parent / "gotd-cli" / "runtime.json", groups):
        try:
            raw = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        if isinstance(raw, dict):
            values.update({k: raw[k] for k in ("interval", "threshold", "context", "target_profile", "scroll", "message_limit", "tg_executable", "tg_config", "tg_proxy", "jev_endpoint", "jev_model", "jev_proxy", "model_review_endpoint", "model_review_model", "model_review_target_profile", "model_review_api_key_env") if k in raw})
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


def _gotd_client(config):
    prefix = []
    if config.tg_config:
        prefix += ["--config", str(config.tg_config)]
    if config.tg_proxy:
        prefix += ["--proxy", config.tg_proxy]
    executable = config.tg_executable or default_tg_executable()
    return gotd_collector.GotdCollector(executable, prefix=prefix)


def read_telegram_folders(config) -> list[dict]:
    """Read visible chat-list folders from the signed-in Telegram Web session."""
    bridge = Path(__file__).with_name("telegram_folder_bridge.mjs")
    result = subprocess.run(["node", str(bridge)], capture_output=True, encoding="utf-8",
                            check=True, shell=False, timeout=20)
    folders = json.loads(result.stdout).get("folders")
    if not isinstance(folders, list):
        raise RuntimeError("Telegram folder bridge returned invalid data")
    return folders


def select_folder_groups(config, folder: dict) -> list[dict]:
    """Atomically replace the monitored group list with readable members of a folder."""
    available = []
    for member in folder.get("members", []):
        if not isinstance(member, dict) or "forbidden" in str(member.get("type") or "").casefold():
            continue
        ident = str(member.get("id") or "").strip()
        if not ident.isdigit():
            continue
        username = str(member.get("username") or "").strip().lstrip("@")
        available.append({"peer": username or f"id:{ident}",
                          "name": str(member.get("name") or ident), "enabled": True})
    if not available:
        raise RuntimeError("selected folder has no readable group chats")
    document = {"folder": str(folder.get("title") or ""), "folder_id": folder.get("id"),
                "groups": available, "interval_seconds": config.interval,
                "threshold": config.threshold, "context_before": config.context,
                "context_after": config.context, "target_profile": config.target_profile}
    config.groups.parent.mkdir(parents=True, exist_ok=True)
    tmp = config.groups.with_suffix(".tmp")
    tmp.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(config.groups)
    return available


def _default_collect(config):
    groups = gotd_collector.load_groups(config.groups)
    if not groups:
        raise RuntimeError("no enabled groups configured")
    result = _gotd_client(config).collect_batch(groups, config.database,
        limit=max(1, config.message_limit), discover=False, verify_groups=True)
    return result.items, result.report


def default_tg_executable() -> Path:
    return product_data_dir() / "gotd-cli" / "tg.exe"


class DirectModelAdapter(DSHSessionAdapter):
    """Boundary for a direct model API; map target_fit to ccmax_fit.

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


class WebRuntime:
    def __init__(self, config, *, collector=None, jev=None, adapter=None, poll=None, flush=None):
        self.config = config
        self.gotd = _gotd_client(config)
        self.collector = collector or _default_collect
        self.jev = jev or observer.run_jev
        self.adapter = DirectModelAdapter(adapter) if adapter is not None else default_adapter()
        if not callable(getattr(self.adapter, "review", None)):
            raise TypeError("adapter must supply review(candidate)")
        self.poll = poll
        self.flush = flush
        self.operator_enabled = False
        self.operator_verified = False
        self.activity = threading.Event()
        self.operator_activity = threading.Event()
        self.watch_status: dict[str, dict[str, str | None]] = {}
        self._watch_status_lock = threading.Lock()
        self._watch_local = threading.local()
        self.watcher = None
        self.enabled_group_peers: set[str] = set()
        self._operator_events: list[dict] = []
        self._operator_events_lock = threading.Lock()

    def _watch_store(self):
        store = getattr(self._watch_local, "store", None)
        if store is None:
            store = TelegramStore(str(self.config.database))
            self._watch_local.store = store
        return store

    def persist_watch_event(self, item):
        """Persist a stream event immediately; only enabled peer IDs are admitted."""
        if str(item.get("group_peer") or "") not in self.enabled_group_peers:
            return False
        inserted = self._watch_store().insert_messages([item])
        if inserted:
            self.activity.set()
            return True
        return False

    def close_watch_store(self):
        store = getattr(self._watch_local, "store", None)
        if store is not None:
            store.close()
            del self._watch_local.store

    def persist_operator_event(self, message: dict) -> None:
        """Queue a private operator message received directly from the live watch stream."""
        with self._operator_events_lock:
            self._operator_events.append(dict(message))
        self.operator_activity.set()
        self.activity.set()

    def _folder_command(self, text: str, message_id: str, store) -> str | None:
        intent = commands.parse(text)
        if intent.kind == "folders":
            folders = read_telegram_folders(self.config)
            visible = [{**folder, "members": [m for m in folder.get("members", [])
                                                 if m.get("type") != "channelForbidden"]}
                       for folder in folders]
            visible = [folder for folder in visible if folder["members"]]
            store.db.execute("INSERT INTO runtime_control(key,value,updated_at) VALUES('folder_choices',?,CURRENT_TIMESTAMP) "
                             "ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at",
                             (json.dumps(visible, ensure_ascii=False),))
            store.db.commit()
            if not visible:
                return "Telegram 没有可监听的群文件夹。"
            rows = ["可用群文件夹（按数字选择）："]
            for index, folder in enumerate(visible, 1):
                total = len(folder.get("members", []))
                rows.append(f"{index}. {folder.get('title') or '未命名'}（可读群 {total} 个）")
            rows.append("选择后会立即切换监听群并补读最近消息。")
            return "\n".join(rows)
        if not text.strip().isdigit():
            return None
        row = store.db.execute("SELECT value, updated_at, "
                               "updated_at >= datetime('now','-10 minutes') AS fresh "
                               "FROM runtime_control WHERE key='folder_choices'").fetchone()
        if not row:
            return None
        if not row["fresh"]:
            return "文件夹列表已过期，请重新发 #群 查看并选择。"
        try:
            choices = json.loads(row[0])
            index = int(text.strip()) - 1
            folder = choices[index]
        except (ValueError, IndexError, TypeError, json.JSONDecodeError):
            return "编号无效，请重新发 #群 查看列表。"
        self.stop_watch()
        try:
            selected = select_folder_groups(self.config, folder)
            result = self.scan(collect_history=True, process=True)
        finally:
            self.start_watch()
        missed = len(folder.get("members", [])) - len(selected)
        detail = f"；{missed} 个受限/不可读取群已跳过" if missed else ""
        return (f"已切换到「{folder.get('title')}」文件夹：监听 {len(selected)} 个群{detail}。"
                f"\n本次补读 {result.get('stored', 0)} 条消息；待复核 {result.get('queue', {}).get('pending', 0)} 条。")

    def telegram_access(self):
        return self.watcher.exclusive() if self.watcher is not None else nullcontext()

    def signal_operator_activity(self):
        self.operator_activity.set()
        self.activity.set()

    def _watch_status(self, peer, status, error):
        with self._watch_status_lock:
            self.watch_status[str(peer)] = {"status": status, "error": error}

    def start_watch(self):
        groups = gotd_collector.load_groups(self.config.groups)
        if not groups:
            raise RuntimeError("no enabled groups configured")
        self.enabled_group_peers = {group.peer for group in groups}
        watcher = self.gotd.watch_service(groups, self.persist_watch_event,
                                          on_status=self._watch_status, on_thread_exit=self.close_watch_store,
                                          operator_id=commands.ALLOWED_PEER if self.operator_enabled else "",
                                          on_operator_activity=self.signal_operator_activity,
                                          on_operator_message=self.persist_operator_event)
        resolved = {group.peer for group in watcher.groups.values()}
        for group in groups:
            if group.peer not in resolved:
                self._watch_status(group.peer, "unavailable", "group_identity_not_resolved")
        if not resolved:
            raise gotd_collector.TgCliProtocolError("no configured group identities resolved")
        self.watcher = watcher
        self.watcher.start()

    def stop_watch(self):
        if self.watcher is not None:
            self.watcher.stop()
            self.watcher = None

    def batch_delay(self):
        """Return seconds until a quiet/max-wait trigger, using the durable queue."""
        conn = sqlite3.connect(str(self.config.database), timeout=5)
        try:
            row = conn.execute("""SELECT
                MIN((julianday('now')-julianday(collected_at))*86400.0),
                MAX((julianday('now')-julianday(collected_at))*86400.0), COUNT(*)
                FROM messages WHERE processed=0 AND dead_letter=0
                AND next_attempt_at<=CURRENT_TIMESTAMP""").fetchone()
        finally:
            conn.close()
        if not row or not row[2]:
            return None
        newest_age, oldest_age = max(0.0, float(row[0] or 0)), max(0.0, float(row[1] or 0))
        # {意图：从已落盘队列计算窗口，进程重启不会重置 2 分钟静默与最长等待计时。}
        return max(0.0, min(QUIET_SECONDS - newest_age, int(self.config.interval) - oldest_age))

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

    def review_pending(self, enqueue_candidates=False, limit=MAX_BATCH):
        conn = review_round.connect(str(self.config.database))
        queue = ReviewQueue(self.config.database)
        try:
            # Only leads completed during this call are eligible for immediate
            # delivery. Old completed reviews must never become a surprise backlog.
            prior_completed = {(str(r[0]), str(r[1]), str(r[2])) for r in queue.db.execute(
                "SELECT group_peer,message_id,sender_peer FROM review_queue WHERE status='completed'")}
            added = review_round.queue_candidates(conn, queue) if enqueue_candidates else 0
            if self.config.context != 20 or queue.status()["pending"]:
                for row in queue.db.execute("SELECT group_peer,message_id,sender_peer,payload_json FROM review_queue WHERE status='pending'").fetchall():
                    payload = json.loads(row["payload_json"])
                    payload["target_profile"] = self.config.target_profile
                    if self.config.context != 20:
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
                processed = queue.run(ThresholdAdapter(active, self.config.threshold), limit=limit)
                review_error = review_error or next(
                    (item["status"] for item in reversed(processed) if item["status"] != "completed"), None)
            counts = queue.status()
            completed_now = {(str(r[0]), str(r[1]), str(r[2])) for r in queue.db.execute(
                "SELECT group_peer,message_id,sender_peer FROM review_queue WHERE status='completed'")
                if (str(r[0]), str(r[1]), str(r[2])) not in prior_completed}
        finally:
            queue.close(); conn.close()
        queued_leads = self._queue_new_leads(completed_now)
        return {"enqueued": added, "reviewed": sum(r.get("status") == "completed" for r in processed), "queue": counts,
                "leads_queued": queued_leads,
                "review_error": review_error,
                "review_adapter": "available" if getattr(self.adapter, "available", False) else "unavailable_unconfigured_or_unverified"}

    def _queue_new_leads(self, completed_keys):
        if not completed_keys:
            return 0
        rows = commands.candidate_rows(str(self.config.database), decisions=("lead",), limit=MAX_BATCH,
                                       confirmed_buyers=True, threshold=self.config.threshold)
        groups = {}
        states = commands.LeadStates()
        already_reported = set()
        try:
            for existing in commands.candidate_rows(str(self.config.database), decisions=("lead", "uncertain"),
                                                     limit=MAX_BATCH * 4, threshold=self.config.threshold):
                if states.status_of(commands.candidate_key(existing)).get("status") in ("reported", "contacted", "ignored"):
                    already_reported.add(str(existing.get("sender_peer") or ""))
            for row in rows:
                triple = (str(row.get("group_peer") or ""), str(row.get("message_id") or ""),
                          str(row.get("sender_peer") or ""))
                if triple not in completed_keys or triple[2] in already_reported:
                    continue
                groups.setdefault(triple[2] or commands.candidate_key(row), []).append(row)
        finally:
            states.close()
        box = NotificationOutbox(str(self.config.outbox))
        queued = 0
        try:
            for identity, hits in groups.items():
                first = hits[0]
                key = f"lead:{first.get('group_peer')}:{first.get('message_id')}"
                payload = commands.render_targets(hits, label="新确认目标")
                queued += int(box.enqueue(commands.DESTINATION, LIVE_LEAD_SCOPE, key, payload))
        finally:
            box.close()
        return queued

    def scan(self, *, collect_history=True, process=True, review_limit=MAX_BATCH):
        control = commands.CommandStore(str(self.config.audit))
        try:
            if control.scans_paused():
                return {"paused": True, "stored": 0, "groups": 0, "queue": {"pending": 0},
                        "review_adapter": "not_run_paused"}
        finally:
            control.close()
        try:
            if collect_history:
                with self.telegram_access():
                    items, report = self.collector(self.config)
                collector_error = "all_groups_failed" if report and all(r.get("status") == "failed" for r in report) else None
            else:
                items, report, collector_error = [], [], None
        except Exception as exc:
            items, report = [], []
            collector_error = type(exc).__name__
        store = TelegramStore(str(self.config.database))
        try:
            inserted = store.insert_messages(items)
            stored = max(inserted, sum(int(r.get("messages") or 0) for r in report if r.get("status") == "ok"))
            pending = store.pending_batch(MAX_BATCH) if process else []
            if pending and not callable(self.jev):
                raise RuntimeError("JEV is not configured")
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
        result = {"stored": stored, "groups": len(report), "collector_error": collector_error,
                  "batch_size": len(pending)}
        if process:
            result.update(self.review_pending(enqueue_candidates=True, limit=review_limit))
        return result

    def report(self):
        candidates = commands.candidate_rows(str(self.config.database), decisions=("lead",), limit=200,
                                             confirmed_buyers=True, threshold=self.config.threshold)
        rows = []
        seen = set()
        for row in candidates:
            sender = str(row.get("sender_peer") or "")
            if not sender.isdecimal() or sender in seen:
                continue
            seen.add(sender)
            rows.append(row)
            if len(rows) == commands.MAX_ITEMS:
                break
        if not rows:
            return "当前没有确认符合条件的求购线索。"
        names = {str(row["group_peer"]): row["group_name"] for row in rows if row.get("group_name")}
        return commands.render_targets(rows, live_names=names, label="确认求购")

    def answer_operator_chat(self, question: str, store: commands.CommandStore) -> str:
        converse = getattr(self.adapter, "converse", None)
        if not callable(converse) or not getattr(self.adapter, "available", False):
            return "我现在无法连接对话模型；你仍可以直接发“目标”“状态”“#群”等指令。"
        from telegram_store import STORE_SECRET_PATTERNS

        question = commands.sanitize_command(question)
        if not question:
            return "我没看到具体内容，再发一次试试？"
        secret_patterns = STORE_SECRET_PATTERNS[:6]
        for pattern in secret_patterns:
            question = pattern.sub("[credential]", question)
        question = question[:1200]
        history = store.recent_chat()
        for turn in history:
            for pattern in secret_patterns:
                turn["content"] = pattern.sub("[credential]", turn["content"])
        status = commands.status_summary(str(self.config.database))
        leads = []
        for row in commands.candidate_rows(
                str(self.config.database), decisions=("lead",), limit=6,
                confirmed_buyers=True, threshold=self.config.threshold):
            lead = {
                "name": row.get("sender") or "未知用户",
                "account_id": str(row.get("sender_peer") or ""),
                "group": row.get("group_name") or "",
                "need": row.get("product") or "",
            }
            for key, value in tuple(lead.items()):
                if key not in ("name", "account_id"):
                    for pattern in secret_patterns:
                        value = pattern.sub("[credential]", str(value))
                    lead[key] = value
            leads.append(lead)
        facts = {"target_profile": self.config.target_profile,
                 "status": status, "recent_confirmed_leads": leads}
        answer = converse(question, history=history, facts=facts)
        if not isinstance(answer, str) or not answer.strip():
            raise ValueError("conversation model returned an empty answer")
        for pattern in secret_patterns:
            answer = pattern.sub("[credential]", answer)
        answer = answer[:2500]
        store.save_chat_turn(question, answer)
        return answer

    def route_operator_message(self, text: str, message_id: str, store):
        from telegram_store import STORE_SECRET_PATTERNS

        text = commands.sanitize_command(text)
        for pattern in STORE_SECRET_PATTERNS[:6]:
            text = pattern.sub("[credential]", text)
        folder_reply = self._folder_command(text, message_id, store)
        result = (commands.handle(text, commands.ALLOWED_PEER, message_id,
                                  str(self.config.database), False, store, report=self.report)
                  if folder_reply is None else
                  {"allowed": True, "first_time": store.record_incoming(
                      commands.ALLOWED_PEER, message_id, commands.parse(text).kind,
                      True, "folder selection", text), "intent": commands.parse(text).kind,
                   "reply": folder_reply})
        if (folder_reply is None and result.get("first_time")
                and result.get("chat_eligible") is True):
            try:
                result["reply"] = self.answer_operator_chat(text, store)
            except Exception as exc:
                result["chat_error"] = type(exc).__name__
                result["reply"] = "我刚才没能组织好回答，请再说一次；查目标和查状态指令仍可用。"
            store.finish(commands.ALLOWED_PEER, message_id, "incoming", "chat_replied")
        return result

    def consume_instructions(self):
        store = commands.CommandStore(str(self.config.audit))
        scanned = False
        paused = store.scans_paused()
        try:
            entries = store.db.execute("SELECT id,peer,message_id,intent FROM pending_instructions WHERE status='queued' ORDER BY id").fetchall()
            for entry in entries:
                ident, peer, mid, intent = entry
                if str(peer) != commands.ALLOWED_PEER or intent not in commands.INSTRUCTION_TEXT:
                    store.db.execute("UPDATE pending_instructions SET status='failed',updated_at=CURRENT_TIMESTAMP WHERE id=?", (ident,))
                    store.db.commit()
                    continue
                store.db.execute("UPDATE pending_instructions SET status='running',updated_at=CURRENT_TIMESTAMP WHERE id=? AND status='queued'", (ident,))
                store.db.commit()
                try:
                    if intent == "pause_scan":
                        store.set_scans_paused(True)
                        self.stop_watch()
                        paused = True
                        result = "群扫描和分析已暂停；运营私聊监听继续。可发“启动采集”恢复。"
                    elif intent == "resume_scan":
                        store.set_scans_paused(False)
                        if self.watcher is None and self.config.groups.is_file():
                            self.start_watch()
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
                    elif intent == "filter_review":
                        if paused:
                            result = "群消息筛选已暂停。\n" + self.report()
                        else:
                            data = self.scan(collect_history=False, review_limit=REVIEW_SLICE)
                            scanned = True
                            result = (f"本轮初筛 {data['batch_size']} 条，复核完成 {data['reviewed']} 条，"
                                      f"待复核 {data['queue']['pending']} 条。\n\n" + self.report())
                    else:
                        result = self.report()
                    commands.queue_reply(store, f"{mid}:result", result, outbox=str(self.config.outbox))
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
        if self.poll is None:
            return self.poll_operator_gotd()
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

    def process_operator_events(self) -> dict:
        with self._operator_events_lock:
            events, self._operator_events = self._operator_events, []
        if not events:
            return {"identity_ok": self.operator_verified, "results": [], "messages": 0}
        self.operator_verified = True
        store = commands.CommandStore(str(self.config.audit))
        results = []
        try:
            for message in sorted(events, key=lambda item: int(str(item.get("id") or 0))):
                message_id = str(message.get("id") or "")
                if not message_id.isdigit() or message.get("out") is not False:
                    continue
                if store.has_incoming(commands.ALLOWED_PEER, message_id):
                    continue
                text = commands.sanitize_command(message.get("text") or "")
                if not text:
                    continue
                result = self.route_operator_message(text, message_id, store)
                result["message_id"] = message_id
                results.append(result)
                if result.get("first_time"):
                    if commands.should_ack(result):
                        commands.queue_ack(message_id, outbox=str(self.config.outbox))
                    if result.get("reply"):
                        commands.queue_reply(store, message_id, result["reply"], outbox=str(self.config.outbox))
                store.db.execute("INSERT INTO runtime_control(key,value,updated_at) VALUES('operator_last_message_id',?,CURRENT_TIMESTAMP) "
                                 "ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at",
                                 (message_id,))
                store.db.commit()
        finally:
            store.close()
        return {"identity_ok": True, "results": results, "messages": len(events), "event_triggered": True}

    @staticmethod
    def _operator_chat_matches(row):
        peer = row.get("peer") if isinstance(row.get("peer"), dict) else row
        return (peer.get("type") == "user"
                and str(peer.get("id") or "") == commands.ALLOWED_PEER
                and str(peer.get("username") or "").lstrip("@").casefold() == commands.ALLOWED_USERNAME.casefold())

    def poll_operator_gotd(self):
        """Read commands after confirming the cached chat identity."""
        stage = "chats"
        self.operator_verified = False
        try:
            with self.telegram_access():
                chats = self.gotd.process.read("chats")
                if not any(self._operator_chat_matches(row) for row in chats):
                    return {"identity_ok": False, "reason": "verified_operator_chat_not_found", "results": []}
                stage = "history"
                messages = self.gotd.process.read("history", peer=f"id:{commands.ALLOWED_PEER}",
                                                  limit=max(50, self.config.message_limit),
                                                  expected_peer=("user", commands.ALLOWED_PEER))
        except Exception as exc:
            return {"identity_ok": False, "reason": f"{stage}:{exc}" if isinstance(exc, gotd_collector.TgCliProtocolError)
                    else f"{stage}:{type(exc).__name__}", "results": []}
        self.operator_verified = True

        store = commands.CommandStore(str(self.config.audit))
        results = []
        try:
            try:
                cursor = store.db.execute(
                    "SELECT value FROM runtime_control WHERE key='operator_last_message_id'"
                ).fetchone()
                last_id = int(cursor[0]) if cursor and str(cursor[0]).isdigit() else None
            except (TypeError, ValueError):
                last_id = None
            numeric_messages = sorted(
                (message for message in messages if str(message.get("id") or "").isdigit()),
                key=lambda message: int(message["id"]))
            if last_id is None:
                newest_id = str(numeric_messages[-1]["id"]) if numeric_messages else "0"
                store.db.execute(
                    "INSERT INTO runtime_control(key,value,updated_at) VALUES('operator_last_message_id',?,CURRENT_TIMESTAMP) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at",
                    (newest_id,))
                store.db.commit()
                return {"identity_ok": True, "results": [], "messages": len(messages), "initialized_cursor": True}
            for message in numeric_messages:
                if int(message["id"]) <= last_id:
                    continue
                sender = message.get("from") if isinstance(message.get("from"), dict) else {}
                # {意图：私聊历史已绑定到核验过的数字 ID，gotd 对部分私聊消息省略 from。}
                if message.get("out") is False and (not sender or str(sender.get("id")) == commands.ALLOWED_PEER):
                    text = commands.sanitize_command(message.get("text") or "")
                    message_id = str(message["id"])
                    if text:
                        result = self.route_operator_message(text, message_id, store)
                        result["message_id"] = message_id
                        results.append(result)
                        if result.get("first_time") and result.get("reply") and result.get("intent") != "filter_review":
                            commands.queue_reply(store, message_id, result["reply"], outbox=str(self.config.outbox))
                last_id = int(message["id"])
                store.db.execute(
                    "INSERT INTO runtime_control(key,value,updated_at) VALUES('operator_last_message_id',?,CURRENT_TIMESTAMP) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at",
                    (str(last_id),))
                store.db.commit()
        finally:
            store.close()
        return {"identity_ok": True, "results": results, "messages": len(messages)}

    def _send_operator_message(self, payload):
        if not self.operator_verified:
            raise RuntimeError("operator chat identity has not been verified")
        argv = [str(self.config.tg_executable)]
        if self.config.tg_config:
            argv.extend(("--config", str(self.config.tg_config)))
        if self.config.tg_proxy:
            argv.extend(("--proxy", self.config.tg_proxy))
        argv.extend(("--output", "json", "send", "--html", "--nowebpage", "--peer",
                     f"id:{commands.ALLOWED_PEER}", "--", payload))
        with self.telegram_access():
            result = self.gotd.process.runner(argv, capture_output=True, encoding="utf-8",
                                              check=True, shell=False, timeout=30)
        rows = gotd_collector.parse_jsonl(getattr(result, "stdout", ""))
        for row in rows:
            for key in ("message_id", "id"):
                if row.get(key) not in (None, ""):
                    return str(row[key])
            nested = row.get("message")
            if isinstance(nested, dict):
                for key in ("message_id", "id"):
                    if nested.get(key) not in (None, ""):
                        return str(nested[key])
        raise RuntimeError("gotd send response omitted the message id")

    def flush_operator(self):
        if not self.operator_enabled or not self.operator_verified:
            return []
        if self.flush is not None:
            return self.flush(self.config.cdp, str(self.config.outbox), send=True, dry_run=False)
        box = NotificationOutbox(str(self.config.outbox))
        flushed = []
        try:
            # {意图：指令回执和本轮新复核的线索即时发送；旧版批量队列不自动回放。}
            rows = list(box.db.execute(
                "SELECT group_peer,message_id FROM private_notification_outbox "
                "WHERE destination=? AND group_peer IN (?,?) AND status='pending' "
                "ORDER BY created_at,rowid LIMIT 20",
                (commands.DESTINATION, commands.REPLY_SCOPE, LIVE_LEAD_SCOPE)))
            if rows:
                with self.telegram_access():
                    for row in rows:
                        if self.config.stop.exists():
                            break
                        delivered = box.send_one(
                            commands.DESTINATION, row["group_peer"], row["message_id"],
                            lambda _destination, payload: self._send_operator_message(payload))
                        if delivered:
                            flushed.append({"scope": row["group_peer"], "message_id": row["message_id"]})
                            if row["group_peer"] == LIVE_LEAD_SCOPE:
                                parts = str(row["message_id"]).split(":")
                                if len(parts) >= 3:
                                    commands._mark_lead_reported(f"{parts[1]}:{parts[2]}")
        finally:
            box.close()
        return flushed

    def service_operator(self, state):
        if not self.operator_enabled or self.config.stop.exists():
            return
        now = time.monotonic()
        event_result = self.process_operator_events()
        if event_result.get("event_triggered"):
            state["operator_identity_ok"] = True
            state["operator_event_triggered"] = True
        elif self.operator_activity.is_set() or now >= self.next_operator_recovery:
            self.operator_activity.clear()
            result = self.poll_operator()
            state["operator_identity_ok"] = bool(result.get("identity_ok"))
            state["operator_identity_error"] = result.get("reason")
            self.next_operator_recovery = time.monotonic() + OPERATOR_RECOVERY_SECONDS
        sent = len(self.flush_operator()) if state.get("operator_identity_ok") else 0
        controls = self.consume_instructions()
        state["scans_paused"] = controls["paused"]
        if state.get("operator_identity_ok"):
            state["operator_sent"] = sent + len(self.flush_operator())


def run(config, adapter=None):
    lock = InstanceLock(config.lock)
    if not lock.acquire():
        raise RuntimeError("another web runtime is running")
    try:
        runtime = WebRuntime(config, adapter=adapter)
        config.stop.unlink(missing_ok=True)
        recovered = runtime.prepare()
        next_poll = next_recovery = time.monotonic()
        next_watch = next_poll
        runtime.next_operator_recovery = next_poll
        next_review = time.monotonic()
        state = {"pid": os.getpid(), "recovered": recovered,
                 "review_adapter": "available" if getattr(getattr(runtime, "adapter", None), "available", False)
                 else "unavailable_unconfigured_or_unverified"}
        state["operator_enabled"] = bool(getattr(runtime, "operator_enabled", False))
        control = commands.CommandStore(str(config.audit))
        try:
            state["scans_paused"] = control.scans_paused()
        finally:
            control.close()
        write_status(config, **state)
        operator_activity = getattr(runtime, "operator_activity", None)
        while not config.stop.exists():
            now = time.monotonic()
            if now >= next_poll or (operator_activity is not None and operator_activity.is_set()):
                next_poll = now + POLL_SECONDS
                try:
                    if hasattr(runtime, "service_operator"):
                        runtime.service_operator(state)
                    else:
                        result = runtime.poll_operator()
                        state["operator_identity_ok"] = bool(result.get("identity_ok"))
                    state.pop("poll_error", None)
                except Exception as exc:
                    state["poll_error"] = type(exc).__name__
                write_status(config, **state)
            if not state["scans_paused"] and not config.stop.exists():
                try:
                    if now >= next_recovery and hasattr(runtime, "telegram_access"):
                        next_recovery = now + RECOVERY_SECONDS
                        state["recovery"] = runtime.scan(process=False)
                    if now >= next_watch and hasattr(runtime, "telegram_access") and runtime.watcher is None:
                        next_watch = now + WATCH_RETRY_SECONDS
                        try:
                            runtime.start_watch()
                            state["watch_started"] = True
                            state.pop("watch_start_error", None)
                        except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
                            state["watch_started"] = False
                            state["watch_start_error"] = type(exc).__name__
                        write_status(config, **state)
                    delay = runtime.batch_delay()
                    if delay is not None and delay <= 0:
                        state["scan"] = runtime.scan(collect_history=False, review_limit=REVIEW_SLICE)
                        state["review_adapter"] = state["scan"].get("review_adapter", state["review_adapter"])
                        next_review = time.monotonic() + REVIEW_RETRY_SECONDS
                        state.pop("scan_error", None)
                    elif now >= next_review and hasattr(runtime, "review_pending"):
                        next_review = now + REVIEW_RETRY_SECONDS
                        result = runtime.review_pending(enqueue_candidates=True, limit=REVIEW_SLICE)
                        state["review"] = result
                        state["review_adapter"] = result["review_adapter"]
                    state["watch_groups"] = dict(runtime.watch_status)
                except Exception as exc:
                    state["scan_error"] = type(exc).__name__
                    if getattr(runtime, "watcher", None) is None:
                        state["watch_started"] = False
                        state["watch_start_error"] = str(exc) if isinstance(exc, gotd_collector.TgCliProtocolError) else type(exc).__name__
            timeout = min(1.0, max(0.01, next_poll - time.monotonic()))
            if not state["scans_paused"]:
                try:
                    delay = runtime.batch_delay()
                    if delay is not None:
                        timeout = min(timeout, max(0.01, delay))
                except Exception:
                    pass
            runtime.activity.clear()
            runtime.activity.wait(timeout)
    finally:
        try:
            runtime.stop_watch()
        except Exception:
            pass
        lock.release()


def main():
    # LocalAppData may be redirected by a packaged desktop app; users can pin
    # the already provisioned private folder through DSHTARGETBOT_HOME.
    product_data = product_data_dir()
    default_data = (product_data / "web-runtime").resolve()
    bundled_groups = default_groups_file(product_data)
    ap = argparse.ArgumentParser(description="Telegram gotd runtime")
    ap.add_argument("mode", choices=("run", "stop", "status"))
    ap.add_argument("--data-dir", type=Path, default=default_data)
    ap.add_argument("--groups", type=Path, default=bundled_groups)
    ap.add_argument("--cdp", default="http://127.0.0.1:9333")
    ap.add_argument("--scroll", type=int, default=3)
    ap.add_argument("--interval", type=int, help="maximum batch wait in seconds (default 1020; cannot exceed 17 minutes)")
    ap.add_argument("--threshold", type=float)
    ap.add_argument("--context", type=int)
    ap.add_argument("--target-profile")
    args = ap.parse_args()
    review_model = None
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
    if interval < 1 or interval > SCAN_SECONDS or threshold < 0.50 or threshold >= 1 or context < 0 or message_limit < 1:
        ap.error("interval must be in [1,1020], threshold in [0.50,1), context non-negative")
    tg_executable = Path(settings.get("tg_executable") or default_tg_executable()).resolve()
    tg_config = Path(settings.get("tg_config") or (product_data / "gotd-cli" / "gotd.cli.yaml")).resolve()
    tg_proxy = str(settings.get("tg_proxy") or "").strip()
    config = Config(data_dir, args.groups.resolve(), args.cdp, args.scroll, interval, threshold, context, target_profile, message_limit, tg_executable, tg_config, tg_proxy)
    try:
        config.groups.relative_to(product_data)
    except ValueError:
        ap.error("--groups must be inside this user's %LOCALAPPDATA%\\DSHTargetBot directory")
    if args.mode == "run" and not config.groups.is_file():
        ap.error(f"groups configuration not found: {config.groups}")
    if args.mode == "run" and not config.tg_executable.is_file():
        ap.error(f"gotd executable not found: {config.tg_executable}")
    if args.mode == "run" and not config.tg_config.is_file():
        ap.error(f"gotd config not found: {config.tg_config}")
    if args.mode == "run":
        required = {
            "JEV endpoint": settings.get("jev_endpoint"),
            "JEV model": settings.get("jev_model"),
            "target profile": target_profile if target_profile != "default" else settings.get("target_profile"),
            "new TYPESAFE_API_KEY environment variable": os.environ.get("TYPESAFE_API_KEY"),
            "model review endpoint": settings.get("model_review_endpoint"),
            "model review model": settings.get("model_review_model"),
            "model review target profile": settings.get("model_review_target_profile") or target_profile,
            "MODEL_REVIEW_API_KEY environment variable": os.environ.get(str(settings.get("model_review_api_key_env") or "MODEL_REVIEW_API_KEY")),
        }
        missing = [name for name, value in required.items() if not str(value or "").strip()]
        if missing:
            ap.error("runtime is fail-closed; missing local configuration: " + ", ".join(missing))
        import jev_classify
        jev_classify.URL = str(settings["jev_endpoint"])
        if not jev_classify.PROXIES and settings.get("jev_proxy"):
            jev_classify.PROXIES = [str(settings["jev_proxy"])]
        os.environ["TYPESAFE_MODEL"] = str(settings["jev_model"])
        try:
            module = importlib.import_module("model_review_adapter")
        except ImportError as exc:
            ap.error(f"model_review_adapter unavailable: {exc}")
        factory = getattr(module, "create_configured_adapter", None)
        if not callable(factory):
            ap.error("model_review_adapter must export create_configured_adapter()")
        try:
            review_model = factory(
                endpoint=str(settings["model_review_endpoint"]),
                model=str(settings["model_review_model"]),
                target_profile=str(settings.get("model_review_target_profile") or target_profile),
                api_key_env=str(settings.get("model_review_api_key_env") or "MODEL_REVIEW_API_KEY"))
        except Exception as exc:
            ap.error(f"review model configuration failed: {type(exc).__name__}")
        if review_model is None or not callable(getattr(review_model, "review", None)):
            ap.error("configured model review adapter must implement review(candidate)")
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
