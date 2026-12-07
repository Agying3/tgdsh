#!/usr/bin/env python3
"""Windows-friendly, single-client Telethon resident runtime.

The runtime owns the Telegram client.  It listens only to the verified operator
chat, periodically scans configured groups with the same client, and uses the
existing command/outbox protocol for idempotent replies.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import sqlite3
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from review_notify import NotificationOutbox
from telegram_store import TelegramStore
from telethon_collector import fetch_message_page, load_groups, load_local_env, parse_proxy

SCAN_INTERVAL_SECONDS = 17 * 60
FLUSH_INTERVAL_SECONDS = 5
PIPELINE_INTERVAL_SECONDS = 10
DSH_BATCH_LIMIT = 10
DSH_RETRY_SECONDS = 60
ALLOWED_COMMANDS = {"targets", "scan", "review", "report", "status", "notify", "help", "mark_contacted"}
ALLOWED_PEER = "7378507277"
ALLOWED_USERNAME = "Agying3"
DESTINATION = "@" + ALLOWED_USERNAME
SENDABLE_SCOPES = ("__ack__", "__cmd__", "__lead__")


def _command_api():
    """Load command_entry only when a runtime actually handles a message."""
    from command_entry import CommandStore, handle, parse, queue_ack, queue_reply, should_ack
    return CommandStore, handle, parse, queue_ack, queue_reply, should_ack


def _app_root() -> Path:
    return Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "DSHTargetBot"


@dataclass
class RuntimeConfig:
    root: Path
    interval_seconds: int = SCAN_INTERVAL_SECONDS
    scan_limit: int = 200
    groups_file: Path | None = None
    database: Path | None = None
    audit_database: Path | None = None
    outbox: Path | None = None
    state_database: Path | None = None
    session: Path | None = None
    lock_file: Path | None = None
    pid_file: Path | None = None
    stop_file: Path | None = None
    log_file: Path | None = None

    def __post_init__(self) -> None:
        self.root = Path(self.root)
        data = self.root / "data"
        self.groups_file = self.groups_file or Path(__file__).with_name("groups.json")
        self.database = self.database or data / "telegram-observation.sqlite3"
        self.audit_database = self.audit_database or data / "command-entry.sqlite3"
        self.outbox = self.outbox or data / "private-notify.sqlite3"
        self.state_database = self.state_database or data / "runtime-state.sqlite3"
        self.session = self.session or data / "telethon"
        self.lock_file = self.lock_file or self.root / "runtime.lock"
        self.pid_file = self.pid_file or self.root / "runtime.pid"
        self.stop_file = self.stop_file or self.root / "runtime.stop"
        self.log_file = self.log_file or self.root / "runtime.log"

    def as_dict(self) -> dict[str, Any]:
        return {k: str(v) if isinstance(v, Path) else v for k, v in self.__dict__.items()}

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "RuntimeConfig":
        value = dict(value)
        root = Path(value.pop("root"))
        for key in ("groups_file", "database", "audit_database", "outbox", "state_database", "session", "lock_file", "pid_file", "stop_file", "log_file"):
            if value.get(key) is not None:
                value[key] = Path(value[key])
        return cls(root=root, **value)


class AlreadyRunning(RuntimeError):
    pass


class SingleInstance:
    """Atomic lock-file ownership that works on Windows and recovers stale locks."""

    def __init__(self, lock_file: Path, pid_file: Path):
        self.lock_file, self.pid_file = Path(lock_file), Path(pid_file)
        self.owned = False

    @staticmethod
    def process_alive(pid: int | None) -> bool:
        if not pid:
            return False
        try:
            os.kill(pid, 0)
            return True
        except (OSError, ValueError):
            return False

    def acquire(self) -> None:
        self.lock_file.parent.mkdir(parents=True, exist_ok=True)
        for _ in range(2):
            try:
                fd = os.open(self.lock_file, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(fd, f"{os.getpid()}\n".encode("ascii"))
                os.close(fd)
                self.pid_file.write_text(f"{os.getpid()}\n", encoding="ascii")
                self.owned = True
                return
            except FileExistsError:
                try:
                    pid = int(self.pid_file.read_text(encoding="ascii").strip())
                except (OSError, ValueError):
                    pid = None
                if self.process_alive(pid):
                    raise AlreadyRunning(f"runtime already running (pid {pid})")
                self.lock_file.unlink(missing_ok=True)
        raise AlreadyRunning("runtime lock could not be acquired")

    def release(self) -> None:
        if not self.owned:
            return
        self.pid_file.unlink(missing_ok=True)
        self.lock_file.unlink(missing_ok=True)
        self.owned = False

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, *_args):
        self.release()


class RuntimeState:
    def __init__(self, path: Path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, isolation_level=None)
        self.db.execute("CREATE TABLE IF NOT EXISTS runtime_offsets (name TEXT PRIMARY KEY, value TEXT NOT NULL)")

    def get_int(self, name: str, default: int = 0) -> int:
        row = self.db.execute("SELECT value FROM runtime_offsets WHERE name=?", (name,)).fetchone()
        try:
            return int(row[0]) if row else default
        except (TypeError, ValueError):
            return default

    def set_int(self, name: str, value: int) -> None:
        self.db.execute("INSERT INTO runtime_offsets(name,value) VALUES(?,?) ON CONFLICT(name) DO UPDATE SET value=excluded.value", (name, str(int(value))))

    def close(self) -> None:
        self.db.close()


def _message_text(message: Any) -> str:
    return str(getattr(message, "raw_text", None) or getattr(message, "message", None) or "")


def _message_peer(message: Any, event: Any = None) -> str:
    peer = getattr(event, "sender_id", None) if event is not None else None
    peer = peer if peer is not None else getattr(message, "sender_id", None)
    return str(peer or "")


class TelethonRuntime:
    def __init__(self, config: RuntimeConfig, client: Any = None, logger: Callable[[str], None] | None = None,
                 dsh_adapter: Any = None):
        self.config = config
        self.client = client
        self.dsh_adapter = dsh_adapter
        self.log = logger or (lambda message: print(message, flush=True))
        self.stop_event = asyncio.Event()
        self.state = RuntimeState(config.state_database)
        command_store, *_ = _command_api()
        self.command_store = command_store(str(config.audit_database))
        self.store = TelegramStore(str(config.database))
        self._handler_installed = False
        self._pipeline_lock = threading.Lock()
        self._operator_lock = asyncio.Lock()

    def close(self) -> None:
        self.command_store.close()
        self.store.close()
        self.state.close()

    def request_stop(self) -> None:
        self.stop_event.set()
        if self.client is not None:
            disconnect = getattr(self.client, "disconnect", None)
            if disconnect:
                result = disconnect()
                if asyncio.iscoroutine(result):
                    asyncio.create_task(result)

    async def _on_event(self, event: Any) -> None:
        message = getattr(event, "message", event)
        if getattr(message, "out", False) or getattr(event, "is_private", True) is False:
            return
        if _message_peer(message, event) != ALLOWED_PEER:
            return
        await self.process_operator_message(message)

    async def process_operator_message(self, message: Any, *, advance_cursor: bool = False) -> dict[str, Any]:
        async with self._operator_lock:
            return await self._process_operator_message(message, advance_cursor=advance_cursor)

    async def _process_operator_message(self, message: Any, *, advance_cursor: bool = False) -> dict[str, Any]:
        message_id = str(getattr(message, "id", ""))
        if not message_id:
            return {"accepted": False, "reason": "missing_message_id"}
        if self.command_store.has_incoming(ALLOWED_PEER, message_id):
            if advance_cursor:
                self.state.set_int("operator_last_message_id", int(message_id))
            return {"accepted": False, "first_time": False, "reason": "duplicate", "message_id": message_id}
        text = _message_text(message)
        _, handle, parse, queue_ack, queue_reply, should_ack = _command_api()
        intent = parse(text)
        result = handle(text, ALLOWED_PEER, message_id, str(self.config.database), False, self.command_store)
        accepted = intent.kind in ALLOWED_COMMANDS and result.get("intent") not in ("unrelated", "rejected")
        if accepted and result.get("first_time") and result.get("reply"):
            if should_ack(result):
                queue_ack(message_id, outbox=str(self.config.outbox))
            queue_reply(self.command_store, message_id, str(result["reply"]), outbox=str(self.config.outbox))
        if advance_cursor:
            self.state.set_int("operator_last_message_id", int(message_id))
        return {**result, "accepted": accepted, "message_id": message_id}

    async def catch_up_operator(self) -> int:
        entity = await self.client.get_entity(ALLOWED_PEER)
        cursor = self.state.get_int("operator_last_message_id")
        kwargs = {"limit": self.config.scan_limit}
        if cursor:
            kwargs.update(min_id=cursor, reverse=True)
        messages = [message async for message in self.client.iter_messages(entity, **kwargs)]
        if not cursor:
            messages.reverse()
        count = 0
        for message in messages:
            if not getattr(message, "out", False) and _message_peer(message) == ALLOWED_PEER:
                await self.process_operator_message(message, advance_cursor=True)
                count += 1
            else:
                self.state.set_int("operator_last_message_id", int(getattr(message, "id", 0)))
        return count

    def recover_review_queue(self) -> int:
        from dsh_review import ReviewQueue
        queue = ReviewQueue(str(self.config.database))
        try:
            return queue.recover_running()
        finally:
            queue.close()

    async def scan_once(self) -> dict[str, int]:
        groups = load_groups(Path(self.config.groups_file))
        scanned = fresh = failed = 0
        for group in groups:
            peer, handle_name = group["peer"], group["handle"]
            try:
                entity = await self.client.get_entity(handle_name)
                resolved = str(getattr(entity, "id", ""))
                normalized = resolved.removeprefix("100")
                if normalized != peer.lstrip("-") and resolved != peer.lstrip("-"):
                    raise ValueError("peer mismatch")
                cursor = self.store.group_cursor(peer)
                messages = await fetch_message_page(self.client, entity, cursor, self.config.scan_limit)
                rows = []
                for message in messages:
                    sender = await message.get_sender() if hasattr(message, "get_sender") else None
                    sender_peer = str(getattr(sender, "id", "") or "")
                    name = " ".join(filter(None, [getattr(sender, "first_name", ""), getattr(sender, "last_name", "")])).strip() or "unknown"
                    rows.append({"group_peer": peer, "group_name": getattr(entity, "title", "") or group.get("name", ""), "message_id": str(message.id), "sender_peer": sender_peer, "sender": name, "time": getattr(getattr(message, "date", None), "isoformat", lambda: "")(), "text": _message_text(message)[:1200], "mentions": [], "context": [], "source_file": "telethon-runtime"})
                inserted = self.store.insert_messages(rows)
                latest = max([cursor] + [int(r["message_id"]) for r in rows])
                self.store.upsert_group(peer, handle=handle_name, group_name=rows[-1]["group_name"] if rows else group.get("name", ""), status="ok", message_count=len(rows), last_message_id=str(latest), success=True)
                scanned += 1
                fresh += inserted
            except Exception as exc:
                failed += 1
                self.store.upsert_group(peer, handle=handle_name, group_name=group.get("name", ""), status="error", success=False)
                self.log(f"group scan failed peer={peer}: {type(exc).__name__}")
        return {"groups": scanned, "fresh": fresh, "failed": failed}

    def process_pending_pipeline(self) -> dict[str, Any]:
        """Classify durable messages, queue DSH work, and reconcile verified leads.

        All DB handles in this method are opened in the worker thread. JEV work is
        synchronous internally, so the async runtime calls this method via to_thread.
        """
        if not self._pipeline_lock.acquire(blocking=False):
            return {"status": "busy"}
        try:
            import observer
            import review_round
            from dsh_review import ReviewQueue, default_adapter

            groups = load_groups(Path(self.config.groups_file))
            group_names = {group["peer"]: group.get("name", "") for group in groups}
            store = TelegramStore(str(self.config.database))
            classified = failed = quarantined = excluded = 0
            try:
                pending = []
                for group in groups:
                    pending.extend(store.pending_messages(group["peer"], self.config.scan_limit))
                messages = [{**row, "group_name": group_names.get(str(row.get("group_peer")), ""),
                             "message_id": str(row.get("message_id", "")),
                             "sender_peer": str(row.get("sender_peer") or ""),
                             "time": row.get("time") or "", "text": row.get("text") or "",
                             "context": row.get("context") or []} for row in pending]
                candidates = observer.local_candidates([row for row in messages if row["text"].strip()])
                candidate_keys = {(str(row["group_peer"]), str(row["message_id"]), str(row["sender_peer"]))
                                  for row in candidates}
                excluded_keys = {(str(row["group_peer"]), str(row["message_id"]), str(row["sender_peer"]))
                                 for row in messages} - candidate_keys
                if excluded_keys:
                    excluded = store.mark_processed(excluded_keys)

                results = observer.run_jev(candidates, workers=4, store=store) if candidates else []
                reviewable = []
                failed_keys = []
                for result in results:
                    item = result.get("item", {})
                    key = (str(item.get("group_peer", "")), str(item.get("message_id", "")),
                           str(item.get("sender_peer") or ""))
                    error = result.get("error")
                    if error:
                        if result.get("quarantined"):
                            quarantined += store.mark_processed([key])
                        else:
                            failed_keys.append(key)
                        continue
                    usage = result.get("usage") or {}
                    input_tokens = int(usage.get("input_tokens") or 0)
                    output_tokens = int(usage.get("output_tokens") or 0)
                    cache_id = result.get("cache_key") or observer.cache_key(item, os.environ.get("TYPESAFE_MODEL", "jev-latest"))
                    store.record_jev_classification(
                        cache_key=cache_id, usage_owner=bool(result.get("usage_owner", True)),
                        group_peer=key[0], message_id=key[1], sender_peer=key[2],
                        model=result.get("model") or "", answers=result.get("answers") or {},
                        input_tokens=input_tokens, output_tokens=output_tokens,
                        estimated_usd=input_tokens * 0.042 / 1_000_000,
                    )
                    reviewable.append(result)
                    classified += 1
                if failed_keys:
                    error_summary = "; ".join(sorted({str(row.get("error") or "jev_error")[:160]
                                                        for row in results if row.get("error")}))
                    failed = store.mark_failed(failed_keys, error_summary or "jev_error")
                # Successful JEV results are durable before source rows are completed.
                if reviewable:
                    store.mark_processed((str(row["item"].get("group_peer", "")),
                                          str(row["item"].get("message_id", "")),
                                          str(row["item"].get("sender_peer") or "")) for row in reviewable)
            finally:
                store.close()

            review_conn = review_round.connect(str(self.config.database))
            queue = ReviewQueue(str(self.config.database))
            try:
                enqueued = review_round.queue_candidates(review_conn, queue)
                adapter = self.dsh_adapter if self.dsh_adapter is not None else default_adapter()
                status = queue.status()
                retry_state = RuntimeState(Path(self.config.state_database))
                try:
                    now = int(time.time())
                    last_dsh_attempt = retry_state.get_int("dsh_last_attempt", 0)
                    if not status["pending"]:
                        dsh_results = []
                    elif now - last_dsh_attempt < DSH_RETRY_SECONDS:
                        dsh_results = [{"status": "retry_wait", "pending": True,
                                        "retry_in": DSH_RETRY_SECONDS - (now - last_dsh_attempt)}]
                    else:
                        retry_state.set_int("dsh_last_attempt", now)
                        dsh_results = queue.run(adapter, limit=DSH_BATCH_LIMIT)
                finally:
                    retry_state.close()
                status = queue.status()
                # Reconcile all completed, verified leads every pass. The outbox key
                # is unique, covering a crash between review completion and enqueue.
                outbox = NotificationOutbox(str(self.config.outbox))
                queued_leads = 0
                try:
                    rows = queue.db.execute("""SELECT q.group_peer,q.message_id,q.sender_peer,
                            q.purchase_intent_score,m.sender,m.message_time,m.text,g.group_name,
                            r.reason,r.evidence
                        FROM review_queue q
                        JOIN llm_reviews r ON r.group_peer=q.group_peer AND r.message_id=q.message_id
                            AND r.sender_peer=q.sender_peer
                        LEFT JOIN messages m ON m.group_peer=q.group_peer AND m.message_id=q.message_id
                            AND COALESCE(m.sender_peer,'')=q.sender_peer
                        LEFT JOIN groups g ON g.group_peer=q.group_peer
                        WHERE q.status='completed' AND q.purchase_intent_score > 0.5
                            AND r.purchase_intent_score > 0.5 AND r.decision='lead' AND r.ccmax_fit='yes'
                        ORDER BY r.reviewed_at,q.group_peer,q.message_id""").fetchall()
                    for row in rows:
                        key = f"lead:{row['group_peer']}:{row['message_id']}:{row['sender_peer']}"
                        title = str(row["group_name"] or row["group_peer"])
                        excerpt = str(row["evidence"] or row["text"] or "")[:180]
                        payload = (f"已复核新目标：{row['sender'] or '未知用户'}\n群组：{title}\n"
                                   f"采购意向：{float(row['purchase_intent_score']):.2f}\n"
                                   f"判断：{row['reason']}\n原文依据：{excerpt}")[:3800]
                        if outbox.enqueue(DESTINATION, "__lead__", key, payload):
                            queued_leads += 1
                finally:
                    outbox.close()
                dsh_result_states = {result.get("status") for result in dsh_results}
                dsh_state = ("unavailable" if "unavailable" in dsh_result_states else
                             "deferred" if "deferred" in dsh_result_states else
                             "pending" if status["pending"] or status["running"] else "idle")
                pipeline_status = "pending" if failed or status["pending"] or status["running"] else "idle"
                return {"status": pipeline_status, "dsh_status": dsh_state,
                        "jev_classified": classified, "jev_failed": failed,
                        "jev_quarantined": quarantined, "locally_excluded": excluded,
                        "dsh_enqueued": enqueued, "dsh_results": dsh_results,
                        "dsh_queue": status, "leads_queued": queued_leads}
            finally:
                queue.close()
                review_conn.close()
        finally:
            self._pipeline_lock.release()

    async def process_pending_async(self) -> dict[str, Any]:
        return await asyncio.to_thread(self.process_pending_pipeline)

    async def deliver_pending(self) -> int:
        box = NotificationOutbox(str(self.config.outbox))
        sent = 0
        try:
            marks = ",".join("?" for _ in SENDABLE_SCOPES)
            rows = list(box.db.execute(f"SELECT * FROM private_notification_outbox WHERE destination=? AND group_peer IN ({marks}) AND status='pending' ORDER BY created_at,rowid", (DESTINATION, *SENDABLE_SCOPES)))
            for row in rows:
                key = (DESTINATION, row["group_peer"], row["message_id"])
                box.db.execute("BEGIN IMMEDIATE")
                current = box.db.execute("SELECT status FROM private_notification_outbox WHERE destination=? AND group_peer=? AND message_id=?", key).fetchone()
                if not current or current[0] != "pending":
                    box.db.execute("ROLLBACK")
                    continue
                box.db.execute("UPDATE private_notification_outbox SET status='sending',attempt=attempt+1,updated_at=CURRENT_TIMESTAMP WHERE destination=? AND group_peer=? AND message_id=?", key)
                box.db.execute("COMMIT")
                try:
                    remote = await self.client.send_message(ALLOWED_PEER, row["payload"])
                    box._finish(key, "sent", None, str(getattr(remote, "id", remote))[:128])
                    sent += 1
                except Exception as exc:
                    box._finish(key, "unknown", type(exc).__name__[:80], None)
        finally:
            box.close()
        return sent

    async def _stop_watcher(self) -> None:
        while not self.stop_event.is_set():
            if Path(self.config.stop_file).exists():
                self.request_stop()
                return
            await asyncio.sleep(1)

    async def _scan_loop(self) -> None:
        while not self.stop_event.is_set():
            await asyncio.sleep(self.config.interval_seconds)
            if not self.stop_event.is_set():
                await self.scan_once()

    async def _flush_loop(self) -> None:
        while not self.stop_event.is_set():
            await self.deliver_pending()
            await asyncio.sleep(FLUSH_INTERVAL_SECONDS)

    async def _pipeline_loop(self) -> None:
        while not self.stop_event.is_set():
            try:
                result = await self.process_pending_async()
                if result.get("status") != "busy":
                    self.log("pipeline: " + json.dumps(result, ensure_ascii=False, default=str)[:1200])
            except Exception as exc:
                self.log(f"pipeline failed and remains recoverable: {type(exc).__name__}")
            await asyncio.sleep(PIPELINE_INTERVAL_SECONDS)

    async def _operator_catchup_loop(self) -> None:
        while not self.stop_event.is_set():
            await asyncio.sleep(30)
            if not self.stop_event.is_set():
                try:
                    await self.catch_up_operator()
                except Exception as exc:
                    self.log(f"operator catch-up failed: {type(exc).__name__}")

    async def run(self) -> None:
        if self.client is None:
            self.client = self.create_client()
        tasks = []
        try:
            self.install_handler()
            await self.client.start()
            recovered = self.recover_review_queue()
            if recovered:
                self.log(f"recovered interrupted DSH reviews: {recovered}")
            await self.catch_up_operator()
            await self.scan_once()
            await self.process_pending_async()
            tasks = [asyncio.create_task(self._stop_watcher()), asyncio.create_task(self._scan_loop()),
                     asyncio.create_task(self._flush_loop()), asyncio.create_task(self._pipeline_loop()),
                     asyncio.create_task(self._operator_catchup_loop())]
            while not self.stop_event.is_set():
                try:
                    await self.client.run_until_disconnected()
                except Exception as exc:
                    self.log(f"telegram disconnected: {type(exc).__name__}")
                if self.stop_event.is_set():
                    break
                await asyncio.sleep(2)
                await self.client.connect()
                await self.catch_up_operator()
        finally:
            self.stop_event.set()
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            with contextlib.suppress(Exception):
                await self.client.disconnect()
            self.close()

    def install_handler(self) -> None:
        if self._handler_installed:
            return
        try:
            from telethon import events
        except ImportError:
            return
        self.client.add_event_handler(self._on_event, events.NewMessage(incoming=True))
        self._handler_installed = True

    def create_client(self):
        from telethon import TelegramClient
        load_local_env()
        api_id, api_hash = os.environ.get("TELEGRAM_API_ID", ""), os.environ.get("TELEGRAM_API_HASH", "")
        if not api_id or not api_hash:
            raise ValueError("TELEGRAM_API_ID and TELEGRAM_API_HASH are required")
        self.config.session.parent.mkdir(parents=True, exist_ok=True)
        proxy = parse_proxy(os.environ["TELEGRAM_PROXY"]) if os.environ.get("TELEGRAM_PROXY") else None
        return TelegramClient(str(self.config.session), int(api_id), api_hash, proxy=proxy)


def init_config(path: Path) -> RuntimeConfig:
    config = RuntimeConfig(_app_root())
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(config.as_dict(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return config


def load_config(path: Path) -> RuntimeConfig:
    return RuntimeConfig.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("init", "run", "start", "stop", "status"))
    parser.add_argument("--config", type=Path, default=_app_root() / "config.json")
    args = parser.parse_args(argv)
    if args.mode == "init":
        print(init_config(args.config).root)
        return 0
    config = load_config(args.config)
    config.root.mkdir(parents=True, exist_ok=True)
    if args.mode == "status":
        pid = None
        with contextlib.suppress(OSError, ValueError):
            pid = int(config.pid_file.read_text(encoding="ascii"))
        print(json.dumps({"running": SingleInstance.process_alive(pid), "pid": pid, "stop_requested": config.stop_file.exists(), "config": str(args.config)}, ensure_ascii=False))
        return 0
    if args.mode == "stop":
        config.stop_file.write_text("stop\n", encoding="ascii")
        return 0
    if args.mode == "start":
        old_pid = None
        with contextlib.suppress(OSError, ValueError):
            old_pid = int(config.pid_file.read_text(encoding="ascii").strip())
        if SingleInstance.process_alive(old_pid):
            print(json.dumps({"running": True, "pid": old_pid}))
            return 3
        config.stop_file.unlink(missing_ok=True)
        import subprocess
        flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
        Path(config.log_file).parent.mkdir(parents=True, exist_ok=True)
        log = Path(config.log_file).open("a", encoding="utf-8")
        subprocess.Popen([sys.executable, str(Path(__file__)), "run", "--config", str(args.config)],
                         cwd=str(Path(__file__).parent), stdin=subprocess.DEVNULL,
                         stdout=log, stderr=subprocess.STDOUT, creationflags=flags, close_fds=True)
        log.close()
        return 0
    with SingleInstance(config.lock_file, config.pid_file):
        config.stop_file.unlink(missing_ok=True)
        asyncio.run(TelethonRuntime(config).run())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
