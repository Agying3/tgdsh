#!/usr/bin/env python3
"""Restricted gotd/cli read adapter.

The external executable is invoked with an argument array and ``shell=False``.
Only folders/chats/history/watch are admitted; protocol decoding stays here so
business code never receives arbitrary CLI output or commands.
"""
from __future__ import annotations

import json
import logging
import subprocess
import threading
import time
import gotd_folders
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable

from telegram_store import TelegramStore

READ_OPERATIONS = frozenset(("folders", "chats", "history", "watch"))
DEFAULT_LIMIT = 200
# pythonw has no console to inherit. Redirecting pipes alone still lets Windows
# flash a new console for every history fetch, notification or watch restart.
BACKGROUND_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_LOG = logging.getLogger(__name__)


class TgCliProtocolError(RuntimeError):
    pass


@dataclass(frozen=True)
class GroupSpec:
    peer: str
    name: str = ""
    enabled: bool = True
    identity: tuple[str, str] | None = None


@dataclass(frozen=True)
class BatchResult:
    items: list[dict[str, Any]]
    report: list[dict[str, Any]]


def group_spec(row):
    ident = str(row.get('id') or '')
    kind = row.get('type')
    if (ident or kind) and (not ident.isdigit() or kind not in ('chat','channel')):
        raise ValueError('invalid group identity')
    return GroupSpec(row['peer'].strip(), str(row.get('name') or ''), identity=(kind,ident) if ident else None)


def load_groups(path: str | Path) -> list[GroupSpec]:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    values = raw if isinstance(raw, list) else raw.get("groups", [])
    result: list[GroupSpec] = []
    seen: set[str] = set()
    for value in values:
        if not isinstance(value, dict) or value.get("enabled", True) is False:
            continue
        peer = str(value.get("peer") or "").strip()
        if not peer or peer in seen:
            continue
        seen.add(peer)
        result.append(group_spec(value))
    return result


def build_argv(executable: str | Path, operation: str, *, peer: str | None = None, limit: int = DEFAULT_LIMIT, prefix: list[str] | None = None) -> list[str]:
    if operation not in READ_OPERATIONS:
        raise ValueError(f"operation is not read-only: {operation}")
    if operation == "history" and not peer:
        raise ValueError(f"{operation} requires a configured peer")
    # v0.12.1 uses a global output selector and positional peers. Keep this
    # exact wire shape isolated here because releases may change it.
    allowed_prefix = []
    values = list(prefix or [])
    index = 0
    while index < len(values):
        flag = values[index]
        if flag not in ("--config", "--proxy") or index + 1 >= len(values):
            raise ValueError("prefix accepts only configured --config/--proxy pairs")
        allowed_prefix.extend((flag, str(values[index + 1])))
        index += 2
    argv = [str(executable), *allowed_prefix, "--output", "json"]
    if operation == "folders":
        return argv + ["folders", "list"]
    if operation == "chats":
        return argv + ["chats", "list"]
    argv += [operation]
    if peer:
        argv.append(str(peer))
    if operation == "history":
        if int(limit) < 1:
            raise ValueError("limit must be positive")
        argv += ["--limit", str(int(limit))]
    return argv


def parse_jsonl(output: str) -> list[dict[str, Any]]:
    def expand(value: Any) -> list[Any]:
        if isinstance(value, dict):
            data = value.get("data")
            if isinstance(data, dict):
                value = data
            for key in ("messages", "chats", "folders", "items"):
                if isinstance(value.get(key), list):
                    return value[key]
                if key in value and value[key] is None:
                    return []
            return [value]
        if isinstance(value, list):
            return value
        return [value]

    text = str(output or "").strip()
    if not text:
        return []
    try:
        document = json.loads(text)
    except json.JSONDecodeError:
        document = None
    if document is not None:
        values = expand(document)
        if not all(isinstance(item, dict) for item in values):
            raise TgCliProtocolError("JSON response contains a non-object item")
        return values

    rows: list[dict[str, Any]] = []
    for line_no, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError as exc:
            raise TgCliProtocolError(f"invalid JSONL at line {line_no}") from exc
        values = expand(value)
        for item in values:
            if not isinstance(item, dict):
                raise TgCliProtocolError(f"JSONL item at line {line_no} is not an object")
            rows.append(item)
    return rows


def _first(row: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in row and row[key] not in (None, ""):
            return row[key]
    return None


def normalize_message(row: dict[str, Any], group: GroupSpec) -> dict[str, Any]:
    message_id = _first(row, "message_id", "messageId", "mid", "id")
    text = _first(row, "text", "message", "body")
    if not str(message_id or "").isdigit() or not isinstance(text, str) or not text.strip():
        raise TgCliProtocolError("history item lacks message id or text")
    sender_obj = row.get("from") if isinstance(row.get("from"), dict) else {}
    sender = _first(row, "sender", "sender_name", "author") or _first(sender_obj, "name", "username") or "unknown"
    sender_peer = _first(row, "sender_peer", "senderPeer", "sender_id", "senderId") or _first(sender_obj, "id") or ""
    when = _first(row, "time", "date", "timestamp") or ""
    return {
        "group_peer": group.peer, "group_name": group.name,
        "message_id": str(message_id), "sender_peer": str(sender_peer),
        "sender": str(sender), "time": str(when),
        "sender_username": str(row.get("sender_username") or sender_obj.get("username") or "")
        if sender_obj.get("type", "user") == "user" and str(sender_obj.get("id", sender_peer)) == str(sender_peer) else "",
        "text": text.strip()[:1200], "mentions": [], "context": [],
        "identity_weak": not bool(str(sender_peer).strip()),
        "source_file": "gotd-cli",
    }


class TgCliProcess:
    def __init__(self, executable: str | Path = "tg.exe", *, runner: Callable[..., Any] | None = None,
                 popen: Callable[..., Any] | None = None, prefix: list[str] | None = None):
        self.executable = str(executable)
        self.runner = runner or subprocess.run
        self.popen = popen or subprocess.Popen
        self.prefix = list(prefix or [])

    def read(self, operation: str, *, peer: str | None = None, limit: int = DEFAULT_LIMIT,
             expected_peer: tuple[str, str] | None = None) -> list[dict[str, Any]]:
        if operation == "watch":
            raise ValueError("watch is a live stream; use open_watch() or watch_service()")
        argv = build_argv(self.executable, operation, peer=peer, limit=limit, prefix=self.prefix)
        try:
            completed = self.runner(argv, capture_output=True, encoding="utf-8", check=True,
                                    shell=False, timeout=30, creationflags=BACKGROUND_FLAGS)
        except subprocess.CalledProcessError as exc:
            stderr = (exc.stderr or "").casefold()
            if "auth_key_duplicated" in stderr or "not authorized" in stderr:
                raise TgCliProtocolError("Telegram login required") from exc
            raise TgCliProtocolError(f"tg.exe {operation} failed with exit {exc.returncode}") from exc
        output = getattr(completed, "stdout", completed)
        if expected_peer is not None:
            try:
                response = json.loads(output)
                data = response.get("data", response)
                actual = data["peer"]
                if data.get("messages") is not None and (actual.get("type"), str(actual.get("id"))) != expected_peer:
                    raise TgCliProtocolError("history peer does not match verified chat")
                if "messages" not in data:
                    raise TgCliProtocolError("history response omitted messages")
            except (AttributeError, KeyError, TypeError, ValueError) as exc:
                raise TgCliProtocolError("history response could not verify the peer") from exc
        return parse_jsonl(output)

    def folder_directory(self):
        argv = build_argv(self.executable, 'folders', prefix=self.prefix)
        argv.insert(-2, '--debug-invoker')
        try:
            response = self.runner(argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                   encoding='utf-8', check=True, shell=False, timeout=30,
                                   creationflags=BACKGROUND_FLAGS)
            return gotd_folders.parse_directory(response.stdout)
        except (subprocess.SubprocessError, OSError, ValueError, TypeError, KeyError, AttributeError):
            raise TgCliProtocolError('folder directory unavailable') from None

    def open_watch(self, peer: str | None = None):
        argv = build_argv(self.executable, "watch", peer=peer, prefix=self.prefix)
        return self.popen(argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          text=True, encoding="utf-8", errors="replace", bufsize=1, shell=False,
                          creationflags=BACKGROUND_FLAGS)


class GotdCollector:
    def __init__(self, executable: str | Path = "tg.exe", *, process: TgCliProcess | None = None, prefix: list[str] | None = None):
        self.process = process or TgCliProcess(executable, prefix=prefix)

    def discover(self, *, directory=False) -> dict[str, Any]:
        if directory:
            return {"folders": self.process.folder_directory(), "chats": self.process.read("chats"),
                    "membershipKnown": True}
        return {"folders": self.process.read("folders"), "chats": self.process.read("chats")}

    def watch(self, peer: str):
        return self.process.open_watch(peer)

    def watch_service(self, groups: Iterable[GroupSpec], on_message: Callable[[dict[str, Any]], None],
                      *, on_status: Callable[[str, str, str | None], None] | None = None,
                      on_thread_exit: Callable[[], None] | None = None,
                      operator_id: str = "", on_operator_activity: Callable[[], None] | None = None,
                      on_operator_message: Callable[[dict[str, Any]], None] | None = None,
                      reconnect_delay: float = 1.0) -> "GotdWatchService":
        mapping = resolve_groups(groups, self.process.read("chats"))
        watcher = GotdWatchService(self.process, mapping, on_message, on_status=on_status,
                                on_thread_exit=on_thread_exit, operator_id=operator_id,
                                on_operator_activity=on_operator_activity,
                                reconnect_delay=reconnect_delay)
        watcher.on_operator_message = on_operator_message or (lambda message: None)
        return watcher

    def collect_batch(self, groups: Iterable[GroupSpec], db_path: str | Path, *, limit: int = DEFAULT_LIMIT,
                      discover: bool = True, verify_groups: bool = False) -> BatchResult:
        groups = list(groups)
        resolved, targets = {}, {}
        if verify_groups:
            chats = self.process.read("chats")
            resolved = {group.peer: key for key, group in resolve_groups(groups, chats).items()}
            targets = {peer_key(c['peer']): c['peer'].get('username') or 'id:' + str(c['peer']['id'])
                       for c in chats if peer_key(c.get('peer'))}
        elif discover:
            self.discover()
        store = TelegramStore(db_path)
        items: list[dict[str, Any]] = []
        report: list[dict[str, Any]] = []
        try:
            for group in groups:
                cursor = store.group_cursor(group.peer)
                try:
                    if verify_groups and group.peer not in resolved:
                        report.append({"peer": group.peer, "status": "failed", "error": "group_identity_not_resolved",
                                       "cursor": cursor})
                        continue
                    target = targets[resolved[group.peer]] if verify_groups else group.peer
                    raw = self.process.read("history", peer=target, limit=limit, expected_peer=resolved.get(group.peer))
                    normalized = [
                        normalize_message(row, group)
                        for row in raw
                        if str(_first(row, "text", "message", "body") or "").strip()
                    ]
                    fresh = sorted((m for m in normalized if int(m["message_id"]) > cursor),
                                   key=lambda m: int(m["message_id"]))
                    if fresh:
                        store.insert_messages(fresh)
                        store.upsert_group(group.peer, group_name=group.name, status="ok",
                                           message_count=len(fresh), last_message_id=fresh[-1]["message_id"],
                                           last_message_time=fresh[-1]["time"], success=True)
                    report.append({"peer": group.peer, "status": "ok", "messages": len(fresh),
                                   "cursor": cursor, "newest_mid": fresh[-1]["message_id"] if fresh else cursor})
                    items.extend(fresh)
                except Exception as exc:
                    report.append({"peer": group.peer, "status": "failed", "error": type(exc).__name__,
                                   "cursor": cursor})
            return BatchResult(items, report)
        finally:
            store.close()


def collect_from_config(config_path: str | Path, db_path: str | Path, *, executable: str | Path = "tg.exe", limit: int = DEFAULT_LIMIT) -> BatchResult:
    """Convenience boundary for a configured read-only batch."""
    return GotdCollector(executable).collect_batch(load_groups(config_path), db_path, limit=limit)


def peer_key(peer: Any) -> tuple[str, str] | None:
    if not isinstance(peer, dict) or peer.get("type") not in ("chat", "channel"):
        return None
    identifier = str(peer.get("id") or "")
    if not identifier.isascii() or not identifier.isdigit() or int(identifier) <= 0:
        return None
    return peer["type"], identifier


def resolve_groups(groups: Iterable[GroupSpec], chats: list[dict]) -> dict[tuple[str, str], GroupSpec]:
    aliases = {}
    for row in chats:
        peer = row.get("peer")
        key = peer_key(peer)
        if key is None or row.get('forbidden') or row.get('left') or peer.get('forbidden') or peer.get('left'):
            continue
        aliases.setdefault(f"id:{key[1]}", set()).add(key)
        username = peer.get("username")
        if isinstance(username, str) and username:
            aliases.setdefault(username.lstrip("@").casefold(), set()).add(key)
    mapping = {}
    for group in groups:
        # {意图：兼容本机旧配置的裸用户名，继续用原配置值写入游标和去重键。}
        alias = group.peer.casefold().removeprefix("@")
        keys = aliases.get(alias, set())
        if group.identity:
            keys = {group.identity} & aliases.get(f"id:{group.identity[1]}", set())
        if len(keys) == 1:
            mapping.setdefault(next(iter(keys)), group)
    return mapping


class GotdWatchService:
    """Multiplex a single gotd watch process across verified groups."""

    def __init__(self, process, groups, on_message, *, on_status=None,
                 on_thread_exit=None, operator_id="", on_operator_activity=None, reconnect_delay=1.0):
        self.process = process
        self.groups = groups
        self.on_message = on_message
        self.on_status = on_status or (lambda peer, status, error: None)
        self.on_thread_exit = on_thread_exit or (lambda: None)
        self.operator_id = operator_id
        self.on_operator_activity = on_operator_activity or (lambda: None)
        self.on_operator_message = lambda message: None
        self.reconnect_delay = max(0.1, float(reconnect_delay))
        self.stop_event = threading.Event()
        self.lock = threading.RLock()
        self.proc = None
        self.thread = None
        self.interrupted = None

    def start(self):
        if self.thread is not None:
            raise RuntimeError("watch service already started")
        self.thread = threading.Thread(target=self._run, name="gotd-watch", daemon=True)
        self.thread.start()

    def _status(self, status, error=None):
        for group in self.groups.values():
            self.on_status(group.peer, status, error)

    def _read_events(self, proc):
        seen = set()
        for line in proc.stdout:
            for event in parse_jsonl(line):
                peer = event.get("peer")
                message = event.get("message")
                if not isinstance(peer, dict) or not isinstance(message, dict):
                    continue
                has_text = bool(str(message.get("text") or "").strip())
                has_media = bool(message.get("media") or message.get("document") or message.get("photo"))
                if message.get("out") is not False or not (has_text or has_media):
                    continue
                # The first version analyzes text only; media-only messages are
                # intentionally outside the pipeline, not malformed events.
                if not has_text:
                    continue
                if self.operator_id and peer.get("type") == "user" and str(peer.get("id")) == self.operator_id:
                    self.on_operator_activity()
                    self.on_operator_message({**message, "from": message.get("from") or peer})
                    continue
                group = self.groups.get(peer_key(peer))
                if group is None:
                    continue
                try:
                    item = normalize_message(message, group)
                except TgCliProtocolError as exc:
                    self.on_status(group.peer, "event_rejected", str(exc))
                    seen.discard(peer_key(peer))
                    continue
                if peer_key(peer) not in seen:
                    self.on_status(group.peer, "watching", None)
                    seen.add(peer_key(peer))
                self.on_message(item)
        return bool(seen)

    def _run(self):
        delay = self.reconnect_delay
        try:
            while not self.stop_event.is_set():
                proc = None
                started = time.monotonic()
                try:
                    with self.lock:
                        if self.stop_event.is_set():
                            break
                        proc = self.proc = self.process.open_watch()
                        self._status("connecting")
                    seen = self._read_events(proc)
                    code = proc.wait()
                    if not self.stop_event.is_set() and self.interrupted is not proc:
                        _LOG.warning("Telegram watch exited unexpectedly (exit=%d)", code)
                        self._status("disconnected", f"exit_{code}")
                    if seen or self.interrupted is proc or time.monotonic() - started > 10:
                        delay = self.reconnect_delay
                except Exception as exc:
                    if not self.stop_event.is_set() and (proc is None or self.interrupted is not proc):
                        # Exception text can contain the full CLI arguments or message data.
                        _LOG.warning("Telegram watch unavailable (%s)", type(exc).__name__)
                        self._status("unavailable", type(exc).__name__)
                finally:
                    if proc is not None:
                        with self.lock:
                            self._terminate(proc)
                            proc.stdout.close()
                            self.proc = None
                            self.interrupted = None
                if self.stop_event.wait(delay):
                    break
                delay = min(delay * 2, 60.0)
        finally:
            self.on_thread_exit()

    @staticmethod
    def _terminate(proc):
        if proc is None or proc.poll() is not None:
            return
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=3)

    @contextmanager
    def exclusive(self):
        # {意图：gotd CLI 每条命令各自连接。先停止 watch 再执行其他命令，防止共享登录被服务器作废。}
        with self.lock:
            self.interrupted = self.proc
            self._terminate(self.proc)
            yield

    def stop(self):
        self.stop_event.set()
        with self.lock:
            self._terminate(self.proc)
        if self.thread is not None:
            self.thread.join()

