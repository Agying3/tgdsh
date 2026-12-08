#!/usr/bin/env python3
"""Restricted gotd/cli read adapter.

The external executable is invoked with an argument array and ``shell=False``.
Only folders/chats/history/watch are admitted; protocol decoding stays here so
business code never receives arbitrary CLI output or commands.
"""
from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable

from telegram_store import TelegramStore

READ_OPERATIONS = frozenset(("folders", "chats", "history", "watch"))
DEFAULT_LIMIT = 200


class TgCliProtocolError(RuntimeError):
    pass


@dataclass(frozen=True)
class GroupSpec:
    peer: str
    name: str = ""
    enabled: bool = True


@dataclass(frozen=True)
class BatchResult:
    items: list[dict[str, Any]]
    report: list[dict[str, Any]]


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
        result.append(GroupSpec(peer, str(value.get("name") or "")))
    return result


def build_argv(executable: str | Path, operation: str, *, peer: str | None = None, limit: int = DEFAULT_LIMIT) -> list[str]:
    if operation not in READ_OPERATIONS:
        raise ValueError(f"operation is not read-only: {operation}")
    if operation in {"history", "watch"} and not peer:
        raise ValueError(f"{operation} requires a configured peer")
    # v0.12.1 uses a global output selector and positional peers. Keep this
    # exact wire shape isolated here because releases may change it.
    argv = [str(executable), "--output", "json"]
    if operation == "folders":
        return argv + ["folders", "list"]
    if operation == "chats":
        return argv + ["chats", "list"]
    if not peer:
        raise ValueError(f"{operation} requires a configured peer")
    argv += [operation, str(peer)]
    if operation == "history":
        if int(limit) < 1:
            raise ValueError("limit must be positive")
        argv += ["--limit", str(int(limit))]
    return argv


def parse_jsonl(output: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for line_no, line in enumerate(str(output or "").splitlines(), 1):
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError as exc:
            raise TgCliProtocolError(f"invalid JSONL at line {line_no}") from exc
        if isinstance(value, list):
            values = value
        else:
            values = [value]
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
    if message_id in (None, "") or not isinstance(text, str) or not text.strip():
        raise TgCliProtocolError("history item lacks message id or text")
    sender_obj = row.get("from") if isinstance(row.get("from"), dict) else {}
    sender = _first(row, "sender", "sender_name", "author") or _first(sender_obj, "name", "username") or "unknown"
    sender_peer = _first(row, "sender_peer", "senderPeer", "sender_id", "senderId") or _first(sender_obj, "id") or ""
    when = _first(row, "time", "date", "timestamp") or ""
    return {
        "group_peer": group.peer, "group_name": group.name,
        "message_id": str(message_id), "sender_peer": str(sender_peer),
        "sender": str(sender), "time": str(when),
        "text": text.strip()[:1200], "mentions": [], "context": [],
        "identity_weak": not bool(str(sender_peer).strip()),
        "source_file": "gotd-cli",
    }


class TgCliProcess:
    def __init__(self, executable: str | Path = "tg.exe", *, runner: Callable[..., Any] | None = None):
        self.executable = str(executable)
        self.runner = runner or subprocess.run

    def read(self, operation: str, *, peer: str | None = None, limit: int = DEFAULT_LIMIT) -> list[dict[str, Any]]:
        argv = build_argv(self.executable, operation, peer=peer, limit=limit)
        try:
            completed = self.runner(argv, capture_output=True, text=True, check=True, shell=False)
        except subprocess.CalledProcessError as exc:
            raise TgCliProtocolError(f"tg.exe {operation} failed with exit {exc.returncode}") from exc
        output = getattr(completed, "stdout", completed)
        return parse_jsonl(output)


class GotdCollector:
    def __init__(self, executable: str | Path = "tg.exe", *, process: TgCliProcess | None = None):
        self.process = process or TgCliProcess(executable)

    def discover(self) -> dict[str, list[dict[str, Any]]]:
        return {"folders": self.process.read("folders"), "chats": self.process.read("chats")}

    def watch(self, peer: str) -> list[dict[str, Any]]:
        return self.process.read("watch", peer=peer)

    def collect_batch(self, groups: Iterable[GroupSpec], db_path: str | Path, *, limit: int = DEFAULT_LIMIT, discover: bool = True) -> BatchResult:
        groups = list(groups)
        if discover:
            self.discover()
        store = TelegramStore(db_path)
        items: list[dict[str, Any]] = []
        report: list[dict[str, Any]] = []
        try:
            for group in groups:
                cursor = store.group_cursor(group.peer)
                try:
                    raw = self.process.read("history", peer=group.peer, limit=limit)
                    normalized = [normalize_message(row, group) for row in raw]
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

