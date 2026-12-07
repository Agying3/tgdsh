#!/usr/bin/env python3
"""Read-only incremental collector for configured public Telegram groups."""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import os
import sys
from pathlib import Path
from typing import Any

from telegram_store import DEFAULT_DB, TelegramStore

ROOT = Path(__file__).resolve().parent
DEFAULT_GROUPS = ROOT / "groups.json"
DEFAULT_SESSION = Path.home() / ".local" / "state" / "telegram-observation" / "telethon"
DEFAULT_ENV_FILE = Path.home() / ".config" / "telegram-observation" / "env"


def load_local_env(path: Path = DEFAULT_ENV_FILE) -> None:
    """Load simple KEY=VALUE entries from a private, user-owned config file."""
    if not path.exists():
        return
    metadata = path.lstat()
    owner_mismatch = hasattr(os, "getuid") and metadata.st_uid != os.getuid()
    mode_open = os.name != "nt" and bool(metadata.st_mode & 0o077)
    if path.is_symlink() or owner_mismatch or mode_open:
        raise PermissionError("Telegram env file must be user-owned and mode 0600")
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        key, separator, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        if not separator or key not in {"TELEGRAM_API_ID", "TELEGRAM_API_HASH", "TELEGRAM_PROXY"}:
            raise ValueError("Telegram env file contains an invalid entry")
        if value[:1] == value[-1:] and value[:1] in {"'", '"'} and len(value) >= 2:
            value = value[1:-1]
        os.environ.setdefault(key, value)


def error_label(exc: BaseException) -> str:
    code = getattr(exc, "code", None)
    return f"{type(exc).__name__}" + (f" (HTTP {int(code)})" if isinstance(code, int) else "")


def load_groups(path: Path) -> list[dict[str, Any]]:
    obj = json.loads(path.read_text(encoding="utf-8"))
    groups = obj if isinstance(obj, list) else obj.get("groups", [])
    result = []
    seen = set()
    for item in groups:
        peer = item.get("peer")
        handle = item.get("username") or item.get("handle")
        if not peer or not handle or item.get("status") in {"disabled", "left", "private"}:
            continue
        peer = str(peer)
        if peer in seen:
            continue
        seen.add(peer)
        result.append({"peer": peer, "handle": "@" + str(handle).lstrip("@"), "name": item.get("name", "")})
    return result


def to_iso(value: dt.datetime | None) -> str | None:
    return value.astimezone().isoformat() if value else None


async def fetch_message_page(client, entity, cursor: int, limit: int):
    """Fetch a bounded oldest-to-newest page after cursor; bootstrap from latest history."""
    if cursor > 0:
        iterator = client.iter_messages(entity, limit=limit, min_id=cursor, reverse=True)
    else:
        iterator = client.iter_messages(entity, limit=limit)
    messages = []
    async for message in iterator:
        if message:
            messages.append(message)
    if cursor == 0:
        messages.reverse()
    return messages


def parse_proxy(proxy_url: str):
    from urllib.parse import urlparse
    try:
        from python_socks import ProxyType
    except ImportError:
        class ProxyType:
            SOCKS5 = "socks5"
            SOCKS4 = "socks4"
            HTTP = "http"

    parsed = urlparse(proxy_url)
    proxy_type = {"socks5": ProxyType.SOCKS5, "socks4": ProxyType.SOCKS4, "http": ProxyType.HTTP}.get(parsed.scheme)
    if proxy_type is None or not parsed.hostname or not parsed.port:
        raise ValueError("TELEGRAM_PROXY must be an http://, socks4://, or socks5:// URL with host and port")
    return (proxy_type, parsed.hostname, parsed.port, parsed.username, parsed.password, True)


async def collect(args: argparse.Namespace) -> int:
    try:
        from telethon import TelegramClient
    except ImportError:
        print("Telethon missing. Install with: python3 -m pip install --user telethon", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"Telethon initialization failed: {error_label(exc)}", file=sys.stderr)
        return 2

    try:
        load_local_env()
    except (OSError, ValueError, PermissionError) as exc:
        print(f"Telegram env configuration error: {exc}", file=sys.stderr)
        return 2
    api_id = os.environ.get("TELEGRAM_API_ID", "").strip()
    api_hash = os.environ.get("TELEGRAM_API_HASH", "").strip()
    if not api_id or not api_hash:
        print("Set TELEGRAM_API_ID and TELEGRAM_API_HASH in the environment. Values are never written to disk.", file=sys.stderr)
        return 2

    try:
        groups = load_groups(Path(args.groups))
    except Exception as exc:
        print(f"Group configuration error: {error_label(exc)}", file=sys.stderr)
        return 2
    if not groups:
        print("No groups with public handles and peer IDs in groups config.", file=sys.stderr)
        return 2

    session = Path(args.session)
    session.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        session.parent.chmod(0o700)
    except OSError:
        pass
    proxy = None
    proxy_url = os.environ.get("TELEGRAM_PROXY", "").strip()
    if proxy_url:
        try:
            proxy = parse_proxy(proxy_url)
        except ImportError:
            print("Proxy configured but python-socks is missing; install python-socks[asyncio]", file=sys.stderr)
            return 2
        except Exception as exc:
            print(f"Proxy configuration error: {error_label(exc)}", file=sys.stderr)
            return 2
    session_file = Path(str(session) + ".session")
    session_fd = os.open(session_file, os.O_CREAT | os.O_RDWR, 0o600)
    os.fchmod(session_fd, 0o600)
    os.close(session_fd)
    client = TelegramClient(str(session), int(api_id), api_hash, proxy=proxy)
    store = TelegramStore(args.db)
    started = dt.datetime.now().astimezone().isoformat()
    run_id = store.start_run("telethon", started)
    state_path = ROOT / "observer-state.json"
    if state_path.exists():
        try:
            observer_state = json.loads(state_path.read_text(encoding="utf-8"))
            store.seed_contacts(observer_state.get("contacted", []))
        except (OSError, json.JSONDecodeError):
            pass
    total_messages = 0
    fresh_total = 0
    successful_groups = 0
    failures = []
    try:
        # First interactive authorization is performed by the user in this terminal.
        try:
            await client.start()
        except Exception as exc:
            store.finish_run(run_id, status="failed", finished_at=dt.datetime.now().astimezone().isoformat(), groups_seen=0, messages_seen=0, fresh_messages=0, details={"fatal": error_label(exc)})
            print(f"Telegram startup/login failed: {error_label(exc)}", file=sys.stderr)
            return 2
        if session.exists():
            session.chmod(0o600)
        for group in groups:
            peer, handle = group["peer"], group["handle"]
            group_output = None
            try:
                entity = await client.get_entity(handle)
                resolved_peer = str(getattr(entity, "id", ""))
                # Telethon's marked peer has a -100 prefix for channels; compare normalized IDs.
                expected = peer.lstrip("-")
                normalized = resolved_peer.removeprefix("100")
                if normalized != expected and resolved_peer != expected:
                    raise ValueError(f"peer mismatch for configured group {peer}")
                group_name = getattr(entity, "title", "") or group["name"]
                cursor = store.group_cursor(peer)
                raw = store.pending_messages(peer, args.limit)
                raw.sort(key=lambda item: int(item["message_id"]))
                pending_count = len(raw)
                new_msgs = []
                scanned_ids = [int(item["message_id"]) for item in raw]
                if pending_count < args.limit:
                    page_limit = args.limit - pending_count
                    new_msgs = await fetch_message_page(client, entity, cursor, page_limit)
                    scanned_ids.extend(int(msg.id) for msg in new_msgs)
                    for msg in new_msgs:
                        sender = await msg.get_sender()
                        sender_peer = str(getattr(sender, "id", "") or "") if sender else ""
                        sender_name = " ".join(filter(None, [getattr(sender, "first_name", ""), getattr(sender, "last_name", "")])).strip() if sender else ""
                        username = getattr(sender, "username", None) if sender else None
                        if username:
                            sender_name = f"{sender_name} (@{username})".strip()
                        raw.append({"group_peer": peer, "group_name": group_name, "message_id": str(msg.id), "sender_peer": sender_peer, "sender": sender_name or "unknown", "time": to_iso(msg.date), "text": str(msg.message)[:1200], "mentions": [], "context": [], "source_file": "telethon"})
                inserted = store.insert_messages(raw)
                raw = store.pending_messages(peer, args.limit)
                total_messages += len(raw)
                fresh_total += inserted
                successful_groups += 1
                last = raw[-1] if raw else {}
                latest_id = max(scanned_ids, default=cursor)
                store.upsert_group(peer, handle=handle, group_name=group_name, status="ok" if raw else "ok_empty", message_count=len(raw), last_message_id=str(latest_id) if latest_id > cursor else "", last_message_time=last.get("time", ""), success=True)
                protocol_messages = []
                for item in raw:
                    if store.is_contacted(item.get("sender_peer", ""), item.get("sender", "")):
                        store.mark_processed([(peer, item["message_id"], item.get("sender_peer") or "")])
                        continue
                    protocol_messages.append({
                        "mid": item["message_id"], "text": item["text"], "time": item["time"],
                        "authors": [{"peer": item["sender_peer"], "text": item["sender"]}],
                        "mentions": item["mentions"],
                    })
                group_output = {"handle": handle, "expected_peer": peer, "status": "ok" if raw else "ok_empty", "data": {"head": group_name, "peer": peer, "latest": True, "msgs": protocol_messages}, "fresh": inserted, "pending": len(protocol_messages), "backlog_limited": len(raw) >= args.limit}
            except Exception as exc:
                failures.append({"handle": handle, "peer": peer, "error": error_label(exc)})
                store.upsert_group(peer, handle=handle, group_name=group["name"], status="error", success=False)
                group_output = {"handle": handle, "expected_peer": peer, "status": "error", "error": error_label(exc), "messages": []}
            print(json.dumps(group_output, ensure_ascii=False), flush=True)
        status = "partial" if failures and successful_groups else ("failed" if failures else "ok")
        store.finish_run(run_id, status=status, finished_at=dt.datetime.now().astimezone().isoformat(), groups_seen=successful_groups, messages_seen=total_messages, fresh_messages=fresh_total, details={"failures": failures})
        return 1 if failures else 0
    except Exception as exc:
        store.finish_run(run_id, status="failed", finished_at=dt.datetime.now().astimezone().isoformat(), groups_seen=0, messages_seen=0, fresh_messages=0, details={"fatal": error_label(exc)})
        print(f"Fatal collector error: {error_label(exc)}", file=sys.stderr)
        return 2
    finally:
        store.close()
        await client.disconnect()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--groups", default=str(DEFAULT_GROUPS))
    ap.add_argument("--db", default=str(DEFAULT_DB))
    ap.add_argument("--session", default=str(DEFAULT_SESSION))
    ap.add_argument("--limit", type=int, default=200)
    ap.add_argument("--health", action="store_true", help="print configured group health and exit")
    args = ap.parse_args()
    if args.limit < 1 or args.limit > 5000:
        ap.error("--limit must be between 1 and 5000")
    if args.health:
        store = TelegramStore(args.db)
        known = {row["group_peer"]: row for row in store.health()}
        configured = []
        for group in load_groups(Path(args.groups)):
            row = known.get(group["peer"])
            configured.append(row or {"group_peer": group["peer"], "handle": group["handle"], "group_name": group["name"], "last_success_at": None, "last_message_id": None, "last_message_time": None, "last_message_count": 0, "consecutive_failures": 0, "last_status": "not_scanned"})
        print(json.dumps(configured, ensure_ascii=False, indent=2))
        store.close()
        return 0
    from runtime_lock import runtime_lock
    try:
        with runtime_lock():
            return asyncio.run(collect(args))
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 3
    except Exception as exc:
        print(f"Fatal collector setup error: {type(exc).__name__}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
