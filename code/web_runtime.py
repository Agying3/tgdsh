#!/usr/bin/env python3
"""Windows-oriented Telegram Web runner; only the operator chat can receive messages."""
from __future__ import annotations

import argparse
import datetime as dt
import html
import importlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import closing, nullcontext
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit
import urllib.request
import urllib.error

import command_entry as commands
import observer
import jev_prefilter
import jev_joint
import queue_prefilter
import review_round
import gotd_collector
import jev_classify
import upstream_pipeline
import operator_list
import operator_groups
import relay_review
import operator_notifications
from dsh_review import DSHSessionAdapter, ReviewQueue, default_adapter
from review_notify import NotificationOutbox
from telegram_store import TelegramStore, usage_tokens

SCAN_SECONDS = 17 * 60
POLL_SECONDS = 17
POLICY_VERSION = jev_prefilter.POLICY_VERSION
RECOVERY_SECONDS = 300
OPERATOR_RECOVERY_SECONDS = 30
WATCH_RETRY_SECONDS = 30
REVIEW_RETRY_SECONDS = 60
QUIET_SECONDS = 2 * 60
OPERATOR_CHAT_QUIET_SECONDS = 5
OPERATOR_CHAT_RETRY_SECONDS = 60
OPERATOR_CHAT_ALERT_SECONDS = 60 * 60
CONVERSATION_CONTEXT_CHARS = 1_000_000
PROACTIVE_CHECK_SECONDS = 15 * 60
HEALTH_ALERT_DELAY_SECONDS = 60
HEALTH_STALE_SECONDS = 15 * 60
MAX_BATCH = 50
REVIEW_SLICE = 5
# The operator can raise these in the panel after confirming the JEV quota.
# RPM is the provider-facing budget; 4,800 RPM equals 80 requests/second.
JEV_DEFAULT_WORKERS = 40
JEV_MAX_WORKERS = 50
JEV_DEFAULT_RATE_PER_MINUTE = 4800.0
JEV_MAX_RATE_PER_MINUTE = 4800.0
LIVE_LEAD_SCOPE = "__lead_live__"
CURRENT_INFO_HINTS = ("最新", "目前", "现在", "今天", "刚刚", "实时", "价格", "汇率",
                      "政策", "法律", "法规", "版本", "发布", "新闻", "最近", "latest",
                      "current", "today", "price", "exchange rate", "law", "regulation",
                      "release", "news", "as of")


class _SearchResultParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.results = []
        self._capture = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        classes = set((attrs.get("class") or "").split())
        if tag == "a" and "result__a" in classes:
            self._capture = {"title": "", "url": attrs.get("href", "")}
        elif tag in ("a", "div") and "result__snippet" in classes and self.results:
            self._capture = {"snippet": ""}

    def handle_data(self, data):
        if self._capture is not None:
            key = "title" if "title" in self._capture else "snippet"
            self._capture[key] += data

    def handle_endtag(self, tag):
        if self._capture is None:
            return
        if "title" in self._capture and tag == "a":
            if self._capture["title"].strip():
                self.results.append({**self._capture, "title": self._capture["title"].strip()})
            self._capture = None
        elif "snippet" in self._capture and tag in ("a", "div"):
            snippet = self._capture["snippet"].strip()
            if snippet and self.results:
                self.results[-1]["snippet"] = snippet
            self._capture = None


def _unredirect_search_url(value: str) -> str:
    parsed = urlsplit(str(value or ""))
    if parsed.netloc.endswith("duckduckgo.com") and parsed.path.startswith("/l/"):
        target = parse_qs(parsed.query).get("uddg", [""])[0]
        if target.startswith(("https://", "http://")):
            return target
    return str(value or "")


def public_web_search(query: str, *, opener=None) -> list[dict[str, str]]:
    """Fetch brief public search snippets for explicitly time-sensitive questions."""
    from telegram_store import strip_credentials
    clean_query = strip_credentials(str(query or ""))[:240]
    if not clean_query.strip():
        return []
    request = urllib.request.Request(
        "https://html.duckduckgo.com/html/?" + urlencode({"q": clean_query}),
        headers={"User-Agent": "Mozilla/5.0 (compatible; TgdshResearch/1.0)"},
    )
    open_url = opener or urllib.request.urlopen
    with open_url(request, timeout=8) as response:
        raw = response.read(1_000_000)
    parser = _SearchResultParser()
    parser.feed(raw.decode("utf-8", errors="replace"))
    return [{**item, "url": _unredirect_search_url(item.get("url", ""))}
            for item in parser.results[:5]
            if _unredirect_search_url(item.get("url", "")).startswith(("https://", "http://"))]


def render_chat_chunks(text: str, limit: int = 3500) -> list[str]:
    """Render plain assistant text as Telegram HTML and split without cutting code blocks."""
    source = str(text or "")
    segments = []
    cursor = 0
    for match in re.finditer(r"(?m)^\s*```[^\n]*\n([\s\S]*?)^\s*```\s*$", source):
        if match.start() > cursor:
            segments.append(("text", source[cursor:match.start()]))
        segments.append(("code", match.group(1)))
        cursor = match.end()
    if cursor < len(source):
        segments.append(("text", source[cursor:]))
    if not segments:
        segments = [("text", source)]
    rendered = []
    for kind, content in segments:
        raw_lines = content.splitlines() or [""]
        lines = []
        for raw_line in raw_lines:
            if len(raw_line) <= 600:
                lines.append(raw_line)
            else:
                lines.extend(raw_line[index:index + 600] for index in range(0, len(raw_line), 600))
        part = ""
        for line in lines:
            escaped = html.escape(line, quote=False)
            if kind == "text":
                escaped = re.sub(r"`([^`\n]+)`", r"<code>\1</code>", escaped)
            candidate = part + ("\n" if part else "") + escaped
            wrapper_extra = 24 if kind == "code" else 0
            if part and len(candidate) + wrapper_extra > limit:
                rendered.append(f"<pre><code>{part}</code></pre>" if kind == "code" else part)
                part = escaped
            else:
                part = candidate
        if part or not lines:
            rendered.append(f"<pre><code>{part}</code></pre>" if kind == "code" else part)
    chunks, current = [], ""
    for block in rendered:
        candidate = current + ("\n\n" if current else "") + block
        if current and len(candidate) > limit:
            chunks.append(current)
            current = block
        else:
            current = candidate
    if current:
        chunks.append(current)
    if len(chunks) > 1:
        total = len(chunks)
        chunks = [f"第 {index}/{total} 部分\n{chunk}" for index, chunk in enumerate(chunks, 1)]
    return chunks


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
    conversation_context_chars: int = CONVERSATION_CONTEXT_CHARS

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


_RUNTIME_SETTING_KEYS = (
    "interval", "threshold", "context", "target_profile", "scroll", "message_limit",
    "tg_executable", "tg_config", "tg_proxy", "conversation_context_chars",
    "jev_endpoint", "jev_model", "jev_proxy", "jev_workers", "jev_rate_per_minute", "model_review_endpoint",
    "model_review_model", "model_review_fallback_model", "model_review_fallback_endpoint", "model_review_target_profile", "model_review_api_key_env",
)


def jev_limits(settings=None):
    """Return validated runtime JEV concurrency and rate settings.

    Invalid or absent values fall back to a safe, backwards-compatible default;
    the web API rejects invalid values before they are persisted.
    """
    settings = settings or {}
    try:
        workers = int(settings.get("jev_workers", JEV_DEFAULT_WORKERS))
    except (TypeError, ValueError):
        workers = JEV_DEFAULT_WORKERS
    if not 1 <= workers <= JEV_MAX_WORKERS:
        workers = JEV_DEFAULT_WORKERS
    try:
        rate = float(settings.get("jev_rate_per_minute", JEV_DEFAULT_RATE_PER_MINUTE))
    except (TypeError, ValueError):
        rate = JEV_DEFAULT_RATE_PER_MINUTE
    if not 0 < rate <= JEV_MAX_RATE_PER_MINUTE:
        rate = JEV_DEFAULT_RATE_PER_MINUTE
    return {"workers": workers, "rate_per_minute": rate,
            "rate_per_second": rate / 60.0}


def configure_jev_limits(settings=None):
    # @ADR-0007: both analysis lanes must share the process-wide provider quota.
    limits = jev_limits(settings)
    jev_classify.configure_rate_limit(limits["rate_per_minute"])
    return limits


def runtime_settings_path(data: Path, groups: Path) -> Path:
    """Return the private settings file used by the gotd/runtime installation."""
    candidates = (groups.parent / "runtime.json", data / "runtime.json", data.parent / "runtime.json")
    for path in candidates:
        if path.is_file():
            return path
    return candidates[0]


def load_runtime_settings(data: Path, groups: Path) -> dict:
    """Read optional local settings without copying or contacting Telegram."""
    values = {}
    for path in (groups.parent / "runtime.json", data / "gotd-cli" / "runtime.json", data / "runtime.json", data.parent / "gotd-cli" / "runtime.json", groups):
        try:
            raw = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        if isinstance(raw, dict):
            values.update({k: raw[k] for k in _RUNTIME_SETTING_KEYS if k in raw})
    return values


def runtime_secrets_path(product_data: Path) -> Path:
    """Private file for API credentials; it is never returned by the web API."""
    return Path(product_data).expanduser().resolve() / "runtime-secrets.json"


def load_runtime_secrets(product_data: Path) -> dict[str, str]:
    try:
        raw = json.loads(runtime_secrets_path(product_data).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {str(k): str(v) for k, v in raw.items() if isinstance(k, str) and isinstance(v, str) and v.strip()}


def save_runtime_settings(data: Path, groups: Path, updates: dict) -> Path:
    """Atomically merge allowed settings into the private runtime.json."""
    path = runtime_settings_path(data, groups)
    current = load_runtime_settings(data, groups)
    current.update({k: updates[k] for k in _RUNTIME_SETTING_KEYS if k in updates})
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(current, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, path)
    return path


def save_runtime_secrets(product_data: Path, updates: dict[str, str]) -> Path:
    """Atomically save private credentials with restrictive permissions where supported."""
    path = runtime_secrets_path(product_data)
    current = load_runtime_secrets(product_data)
    for key, value in updates.items():
        if value:
            current[key] = value
        elif key in current:
            del current[key]
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(current, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    try:
        os.chmod(temporary, 0o600)
    except OSError:
        pass
    os.replace(temporary, path)
    return path


def resolve_gotd_paths(data: Path, settings: dict) -> tuple[Path, Path]:
    """Resolve the same gotd files for login, startup checks, and the worker.

    Windows packaged apps can keep LocalAppData files in a redirected package
    directory while older settings still name the shell's ordinary LocalAppData
    path. Only that known DSHTargetBot layout is remapped; valid custom paths win.
    """
    product_root = Path(data).expanduser().resolve()
    gotd_root = product_root / "gotd-cli"

    def resolve(name: str, default_name: str) -> Path:
        configured = settings.get(name)
        candidate = Path(configured).expanduser() if configured else gotd_root / default_name
        candidate = candidate.resolve()
        if candidate.is_file():
            return candidate
        expected_parent = ("dshtargetbot", "gotd-cli")
        if (candidate.name.casefold() == default_name.casefold()
                and tuple(part.casefold() for part in candidate.parts[-3:-1]) == expected_parent
                and (gotd_root / default_name).is_file()):
            return (gotd_root / default_name).resolve()
        return candidate

    return resolve("tg_executable", "tg.exe"), resolve("tg_config", "gotd.cli.yaml")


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
    pipelines = {"downstream": True, "upstream": True}
    if config.audit.exists():
        store = commands.CommandStore(str(config.audit))
        try:
            paused = store.scans_paused()
            for lane, key in (("downstream", "downstream_enabled"), ("upstream", "upstream_enabled")):
                row = store.db.execute("SELECT value FROM runtime_control WHERE key=?", (key,)).fetchone()
                if row:
                    pipelines[lane] = str(row[0]).casefold() in {"1", "true", "yes", "on"}
        finally: store.close()
    try:
        upstream = upstream_pipeline.UpstreamPipeline(str(config.database), str(config.outbox))
        try: upstream_state = upstream.status()
        finally: upstream.close()
    except (OSError, sqlite3.Error):
        upstream_state = {"error": "unavailable"}
    health = details.get("health") or {"state": "starting", "issues": []}
    if not running:
        health = {"state": "stopped", "issues": ["运行进程未运行"]}
    else:
        try:
            stale_heartbeat = (details.get("heartbeat_at") is not None and
                               time.time() - float(details["heartbeat_at"]) > HEALTH_STALE_SECONDS)
        except (TypeError, ValueError):
            stale_heartbeat = True
        if stale_heartbeat:
            health = {"state": "stale", "issues": ["运行状态超过 15 分钟未更新，当前筛选情况待查"]}
    return {**details, "health": health, "analysis_pipelines": pipelines,
            "upstream_loaded": bool(running and details.get("upstream_loaded") and health["state"] != "stale"),
            "upstream_queue": upstream_state, "running": running, "scans_paused": paused,
            "collection_status": "paused" if paused else "active",
            "operator_enabled": commands.entry_enabled(config.data / "command-entry.enabled"),
            "stop_requested": running and config.stop.exists()}


def write_status(config, **values):
    tmp = config.status_file.with_suffix(".tmp")
    # Windows 读取状态时可能短暂占用文件，监控写入失败不能让主循环退出。下次心跳重试。
    try:
        tmp.write_text(json.dumps({**values, "heartbeat_at": time.time()}, ensure_ascii=False), encoding="utf-8")
        tmp.replace(config.status_file)
    except OSError:
        return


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
                            check=True, shell=False, timeout=20, creationflags=gotd_collector.BACKGROUND_FLAGS)
    folders = json.loads(result.stdout).get("folders")
    if not isinstance(folders, list):
        raise RuntimeError("Telegram folder bridge returned invalid data")
    return folders


def select_folder_groups(config, folder: dict, *, validate=None) -> list[dict]:
    """Atomically replace the monitored group list with readable members of a folder."""
    old, version = operator_groups.document(config)
    peers = {operator_groups.alias(r['peer']):r for r in old['groups']}
    pinned = {(r.get('type'), str(r.get('id'))):r for r in old['groups'] if r.get('id')}
    available = []
    seen = set()
    for member in folder.get("members", []):
        if not isinstance(member, dict) or "forbidden" in str(member.get("type") or "").casefold():
            continue
        ident = str(member.get("id") or "").strip()
        if not ident.isdigit():
            continue
        username = str(member.get("username") or "").strip().lstrip("@")
        kind = str(member.get('type') or '').casefold()
        if kind not in ('channel','chat') or (kind,ident) in seen:
            continue
        seen.add((kind,ident))
        key = username or 'id:' + ident
        prior = pinned.get((kind,ident)) or peers.get('id:'+ident) or peers.get(operator_groups.alias(key)) or {}
        if prior.get('id') and str(prior['id']) != ident:
            raise ValueError('群标识已变更，请在群聊工作台确认')
        available.append({'peer':prior.get('peer',key), 'id':ident, 'type':kind,
                          'strict_prefilter':prior.get('strict_prefilter',False),
                          'name':str(member.get('name') or ident), 'enabled':True})
    if not available:
        raise RuntimeError("selected folder has no readable group chats")
    document = {**old, "folder": str(folder.get("title") or ""), "folder_id": folder.get("id"),
                "groups": available, "interval_seconds": config.interval,
                "threshold": config.threshold, "context_before": config.context,
                "context_after": config.context, "target_profile": config.target_profile}
    if old.get('follow_folder', {}).get('id') != folder.get('id'):
        document.pop('follow_folder', None)
    elif old.get('follow_folder'):
        for group in available:
            group['follow_managed'] = True
    if validate:
        validate(available)
    operator_groups.publish(config, document, expected=version)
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


class WebRuntime:
    def __init__(self, config, *, collector=None, jev=None, adapter=None, poll=None, flush=None):
        self.config = config
        self.gotd = _gotd_client(config)
        self.collector = collector or _default_collect
        self._drain = queue_prefilter.DrainEstimate()
        self._up_drain = queue_prefilter.DrainEstimate()
        self.jev = jev or observer.run_jev
        self.joint = jev_joint.JointScreen(config.database, config.target_profile) if jev is None else None
        self.adapter = DirectModelAdapter(adapter) if adapter is not None else default_adapter()
        if not callable(getattr(self.adapter, "review", None)):
            raise TypeError("adapter must supply review(candidate)")
        self.poll = poll
        self.flush = flush
        self.operator_enabled = False
        self.operator_verified = False
        self.activity = threading.Event()
        self._upstream_thread = None
        self._upstream_stop = threading.Event()
        self.upstream_busy = False
        self.last_upstream_at = self.last_group_at = None
        self._upstream_error = None
        self.operator_activity = threading.Event()
        self.watch_status: dict[str, dict[str, str | None]] = {}
        self._watch_status_lock = threading.Lock()
        self._watch_local = threading.local()
        self.watcher = None
        self.enabled_group_peers: set[str] = set()
        self._active_groups = None
        self._group_lock = threading.Lock()
        self._failed_version = None
        self._retry_groups = 0
        self._follow = None
        self._next_follow = 0
        self.group_history = {}
        self._operator_events: list[dict] = []
        self._operator_events_lock = threading.Lock()
        self.next_proactive_check = time.monotonic() + PROACTIVE_CHECK_SECONDS
        self.health = {"state": "starting", "issues": [], "result": "starting"}

    def _jev_limits(self):
        # Read before each batch so an admin can tune rate/concurrency without
        # restarting Telegram collection or the web panel.
        settings = load_runtime_settings(self.config.data, self.config.groups)
        return configure_jev_limits(settings)

    def _watch_store(self):
        store = getattr(self._watch_local, "store", None)
        if store is None:
            store = TelegramStore(str(self.config.database))
            self._watch_local.store = store
        return store

    def persist_watch_event(self, item):
        """Persist a stream event immediately; only enabled peer IDs are admitted."""
        with self._group_lock:
            if str(item.get("group_peer") or "") not in self.enabled_group_peers:
                return False
            inserted = self._watch_store().insert_messages([item])
        if inserted:
            self.last_group_at = time.time()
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
        sender = message.get("from")
        if sender and (not isinstance(sender, dict) or str(sender.get("id")) != commands.ALLOWED_PEER
                       or sender.get("type", "user") != "user"):
            return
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
            number = int(text.strip())
            if not 1 <= number <= len(choices):
                return "编号无效，请重新发 #群 查看列表。"
            folder = choices[number - 1]
        except (ValueError, IndexError, TypeError, json.JSONDecodeError):
            return "编号无效，请重新发 #群 查看列表。"
        def verify(rows):
            with self.telegram_access():
                chats = self.gotd.process.read('chats')
                specs = [gotd_collector.group_spec(r) for r in rows]
                if len(gotd_collector.resolve_groups(specs, chats)) != len(rows):
                    raise ValueError('文件夹内有无法核实的群，已保留原监听')
        selected = select_folder_groups(self.config, folder, validate=verify)
        self._apply_groups(operator_groups.selection(self.config))
        result = self.scan(collect_history=True, process=True)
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
            failed = status in {"disconnected", "unavailable"}
            if status == "event_rejected":
                failed = True
            elif status in {"watching", "connecting"}:
                # A freshly opened watch process can be quiet indefinitely when
                # the group has no messages; opening it clears the prior failure.
                failed = False
            self.watch_status[str(peer)] = {"status": status, "error": error, "failed": failed,
                                            "changed_at": time.monotonic()}

    @staticmethod
    def assess_health(state: dict) -> dict:
        """Summarize pipeline health; zero leads is healthy when work completed."""
        issues = []
        if state.get("scans_paused"):
            return {"state": "paused", "issues": [], "pending_review": 0,
                    "latest_batch": 0, "latest_leads": 0}
        critical = False
        if state.get("operator_enabled") and state.get("operator_identity_ok") is False:
            critical = True
            issues.append("运营 Telegram 账号核验失败，私聊收发和告警投递可能不可用")
        if state.get("poll_error"):
            issues.append("运营私聊处理异常")
        if state.get("watch_started") is False:
            issues.append("群实时监听未启动")
            critical = True
        if state.get("watch_worker_alive") is False and state.get("watch_started") is True:
            issues.append("群监听工作线程已退出")
            critical = True
        watch_groups = state.get("watch_groups") or {}
        if isinstance(watch_groups, dict) and watch_groups:
            def group_is_bad(item):
                status = item.get("status")
                if item.get("failed") or status in {"disconnected", "unavailable", "event_rejected"}:
                    return True
                return False
            bad = [peer for peer, item in watch_groups.items() if group_is_bad(item)]
            if bad:
                issues.append(f"群实时监听异常：{len(bad)}/{len(watch_groups)} 个群")
                critical = critical or len(bad) == len(watch_groups)
            rejected = sum(1 for item in watch_groups.values() if item.get("status") == "event_rejected")
            if rejected:
                issues.append(f"{rejected} 个群出现无法解析的新消息，相关消息可能未进入筛选")
        recovery = state.get("recovery") or {}
        if recovery.get("collector_error"):
            issues.append("Telegram 历史补读失败")
            critical = critical or recovery["collector_error"] == "all_groups_failed"
        elif recovery.get("failed_groups"):
            issues.append(f"{recovery['failed_groups']} 个群补读失败")
        if state.get("scan_error"):
            issues.append("群消息筛选流程异常")
        latest_scan = state.get("scan") or {}
        if isinstance(latest_scan, dict) and latest_scan.get("jev_errors") and "jev_backlog" not in state:
            issues.append(f"JEV 初筛失败，{int(latest_scan['jev_errors'])} 条消息已保留待重试")
        backlog = state.get("jev_backlog") or {}
        pending_jev = backlog.get("pending", 0)
        if backlog.get("retrying"):
            issues.append(f"JEV 初筛失败，{backlog['retrying']} 条待重试")
        if backlog.get("exhausted"):
            issues.append(f"JEV 有 {backlog['exhausted']} 条超过重试次数，需排查")
        if backlog.get("stalled"):
            issues.append("部分群消息积压超过两个最长处理周期")
        pipeline_switches = state.get("analysis_pipelines") or {}
        upstream_state = state.get("upstream") or {}
        upstream_failed = upstream_state.get("failed", (upstream_state.get("status") or {}).get("failed", 0))
        if pipeline_switches.get("upstream", True) and (upstream_state.get("error") or state.get("upstream_loaded") is False):
            issues.append("上游筛选进程异常，当前结果可能不完整")
        elif pipeline_switches.get("upstream", True) and upstream_failed:
            issues.append(f"上游筛选有 {upstream_failed} 条处理失败并保留重试")
        review = state.get("review") or state.get("scan") or {}
        pending = (review.get("queue") or {}).get("pending", 0)
        if state.get("review_adapter") not in (None, "available", "disabled"):
            issues.append("模型复核未就绪，JEV 命中的消息无法完成复核")
        elif review.get("review_error"):
            issues.append("模型复核暂不可用或返回异常")
        latest = state.get("scan") or {}
        latest_batch = int(latest.get("batch_size") or 0)
        starting = not state.get("watch_started") or not (recovery or watch_groups)
        severity = "unhealthy" if critical else ("degraded" if issues else ("starting" if starting else "healthy"))
        latest_leads = int(latest.get("leads_queued") or 0)
        if issues:
            result = "incomplete"
        elif starting:
            result = "starting"
        elif pending_jev or pending:
            result = "processing"
        elif latest_batch:
            result = "target_found" if latest_leads else "no_target"
        else:
            result = "waiting_for_messages"
        return {"state": severity, "issues": issues, "pending_review": pending,
                "pending_jev": pending_jev, "latest_batch": latest_batch, "result": result}

    def monitor_health(self, state: dict, *, now: float | None = None) -> dict:
        """Persist health transitions and queue one operator alert per outage/recovery."""
        now = time.time() if now is None else float(now)
        backlog = self._jev_backlog() if state.get("analysis_pipelines", {}).get("downstream", True) else {}
        state["jev_backlog"] = backlog
        snapshot = self.assess_health(state)
        self.health = state["health"] = snapshot
        if snapshot["state"] in {"paused", "starting"}:
            return snapshot
        store = commands.CommandStore(str(self.config.audit))
        try:
            def get(key, default=""):
                row = store.db.execute("SELECT value FROM runtime_control WHERE key=?", (key,)).fetchone()
                return str(row[0]) if row else default

            previous = get("health_last_state", "starting")
            issue_since = get("health_issue_since", "")
            episode = get("health_episode", "")
            alerted = get("health_alerted", "0") == "1"
            current = snapshot["state"]
            if current in {"degraded", "unhealthy"}:
                if previous not in {"degraded", "unhealthy"}:
                    issue_since = str(now)
                    episode = str(int(now * 1000))
                    alerted = False
                if not alerted and issue_since and now - float(issue_since) >= HEALTH_ALERT_DELAY_SECONDS:
                    details = "；".join(snapshot["issues"])
                    message = (f"⚠️ 筛选运行{('严重异常' if current == 'unhealthy' else '部分异常')}：{details}。"
                               f"这段时间的筛选结果可能不完整。待初筛 {snapshot['pending_jev']} 条，"
                               f"待复核 {snapshot['pending_review']} 条。")
                    self._queue_health_notice(f"health:issue:{episode}", message)
                    alerted = True
            elif current == "healthy" and previous in {"degraded", "unhealthy"}:
                if alerted:
                    self._queue_health_notice(
                        f"health:recovered:{episode}",
                        f"✅ 筛选链路已恢复。当前群监听和处理状态正常；待复核 {snapshot['pending_review']} 条。")
                issue_since, episode, alerted = "", "", False
            for key, value in (("health_last_state", current), ("health_issue_since", issue_since),
                               ("health_episode", episode), ("health_alerted", "1" if alerted else "0")):
                store.db.execute("INSERT INTO runtime_control(key,value,updated_at) VALUES(?,?,CURRENT_TIMESTAMP) "
                                 "ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=CURRENT_TIMESTAMP",
                                 (key, value))
            store.db.commit()
        finally:
            store.close()
        return snapshot

    def _queue_health_notice(self, key: str, message: str) -> None:
        box = NotificationOutbox(self.config.outbox)
        try:
            box.enqueue(commands.DESTINATION, commands.REPLY_SCOPE, key, message)
        finally:
            box.close()

    def _jev_backlog(self) -> dict:
        scope, params = queue_prefilter.downstream_scope(self._pipeline_groups('downstream'))
        with closing(sqlite3.connect(str(self.config.database), timeout=5)) as conn:
            row = conn.execute("""SELECT count(*) FILTER (WHERE dead_letter=0),
                count(*) FILTER (WHERE retry_count>0 AND dead_letter=0), count(*) FILTER (WHERE dead_letter=1),
                max((julianday('now')-julianday(collected_at))*86400.0) FILTER (WHERE dead_letter=0),
                count(*) FILTER (WHERE dead_letter=0 AND local_screen=0)
                FROM messages WHERE processed=0""" + scope, params).fetchone()
            skipped, reused = conn.execute("""SELECT count(*) FILTER (WHERE local_screen=2),
                count(*) FILTER (WHERE local_screen=3) FROM messages WHERE local_screen IN (2,3)"""
                + scope, params).fetchone()
            replayed = conn.execute('SELECT count(*) FROM prefilter_replay WHERE replayed=1' + scope, params).fetchone()[0]
        pending, retrying, exhausted, oldest, local = row
        return {"pending": pending, "retrying": retrying, "exhausted": exhausted,
                "stalled": (oldest or 0) > 2 * self.config.interval, "ready": pending - local,
                "local_pending": local, "local_skipped": skipped, "jev_reused": reused, "replayed": replayed,
                **self._drain.update(time.monotonic(), pending, (scope, frozenset(params), replayed, exhausted))}

    def _selection(self):
        if self._active_groups is not None:
            return self._active_groups
        return operator_groups.selection(self.config)

    def _apply_groups(self, candidate):
        _, groups, _ = candidate
        prior = self._active_groups if self._active_groups and self._active_groups[0] else operator_groups.previous(self.config)
        pinned = {operator_groups.alias(g.peer):g.identity for g in prior[1]} if prior else {}
        # @ADR-0007 独占期间只校验、替换单个 watch 的映射。等待线程退出会反过来等待这把锁。
        with self.telegram_access():
            mapping = gotd_collector.resolve_groups(groups, self.gotd.process.read('chats')) if groups else {}
            if len(mapping) != len(groups) or any(
                    pinned.get(operator_groups.alias(g.peer)) not in (None, key) for key,g in mapping.items()):
                raise gotd_collector.TgCliProtocolError('group_identity_not_resolved')
            with self._group_lock:
                self._active_groups = operator_groups.remember(self.config, candidate, mapping)
                self.enabled_group_peers = {g.peer for g in groups}
                if self.watcher is not None:
                    self.watcher.groups = mapping
                with self._watch_status_lock:
                    self.watch_status = {g.peer: {'status':'connecting','failed':False} for g in groups}

    def service_group_controls(self, state):
        try:
            follow = operator_groups.document(self.config)[0].get('follow_folder')
        except (ValueError, OSError):
            follow = None
        queued = operator_groups.refresh_status(self.config).get('status') == 'queued'
        due = follow and not state.get('scans_paused') and (
            follow != self._follow or time.monotonic() >= self._next_follow)
        if queued or due:
            def discover():
                with self.telegram_access():
                    return self.gotd.discover(directory=True)
            refreshed = operator_groups.refresh(self.config, discover, read_telegram_folders)
            # A transient gotd timeout must not suppress folder reconciliation
            # for a full interval. Keep the last valid watch mapping and retry
            # soon, while successful snapshots retain the 15-minute cadence.
            self._next_follow = time.monotonic() + (900 if refreshed.get('status') == 'done' else 30)
            self._follow = follow
        if not follow:
            self._follow = None
        version = None
        try:
            if not self.config.groups.is_file():
                raise ValueError('missing groups')
            candidate = operator_groups.selection(self.config)
            version = candidate[0]
            if not self._active_groups or self._active_groups[0] != version:
                if self._failed_version == version and time.monotonic() < self._retry_groups:
                    return
                self._apply_groups(candidate)
            self._failed_version = None
            result = {'status':'applied','version':version,'groups':len(candidate[1])}
        except Exception as exc:
            if self._active_groups is None:
                previous = operator_groups.previous(self.config)
                self._active_groups = ('', (), frozenset())
                if previous and previous[0] != version:
                    try:
                        self._apply_groups(previous)
                    except (OSError, RuntimeError, subprocess.SubprocessError):
                        pass
            self._failed_version = version
            self._retry_groups = time.monotonic() + WATCH_RETRY_SECONDS
            result = {'status':'failed','version':version,'error':type(exc).__name__}
        state['groups_config_reload'] = result
        state['group_history'] = dict(self.group_history)
        state['group_lanes'] = {lane:sorted(self._pipeline_groups(lane) or ()) for lane in ('upstream','downstream')}

    def start_watch(self):
        candidate = self._selection()
        groups = candidate[1]
        watcher = self.gotd.watch_service(groups, self.persist_watch_event,
                                          on_status=self._watch_status, on_thread_exit=self.close_watch_store,
                                          operator_id=commands.ALLOWED_PEER if self.operator_enabled else "",
                                          on_operator_activity=self.signal_operator_activity,
                                          on_operator_message=self.persist_operator_event)
        resolved = {group.peer for group in watcher.groups.values()}
        if len(resolved) != len(groups):
            raise gotd_collector.TgCliProtocolError("no configured group identities resolved")
        with self._watch_status_lock:
            self.watch_status.clear()
        self._active_groups = candidate
        self.enabled_group_peers = resolved
        watcher.start()
        self.watcher = watcher

    def stop_watch(self):
        if self.watcher is not None:
            self.watcher.stop()
            self.watcher = None

    def batch_delay(self):
        """Return seconds until a quiet/max-wait trigger, using the durable queue."""
        if not self._pipeline_enabled("downstream_enabled", default=True):
            return None
        conn = sqlite3.connect(str(self.config.database), timeout=5)
        try:
            scope, params = queue_prefilter.downstream_scope(self._pipeline_groups('downstream'))
            row = conn.execute("""SELECT
                MIN((julianday('now')-julianday(collected_at))*86400.0),
                MAX((julianday('now')-julianday(collected_at))*86400.0), COUNT(*)
                FROM messages WHERE processed=0 AND dead_letter=0
                AND next_attempt_at<=CURRENT_TIMESTAMP""" + scope, params).fetchone()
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
        if not self._pipeline_enabled("downstream_enabled", default=True):
            return {"enqueued": 0, "reviewed": 0, "queue": {"pending": 0},
                    "leads_queued": 0, "review_error": None, "review_adapter": "disabled"}
        allowed = self._pipeline_groups('downstream')
        conn = review_round.connect(str(self.config.database))
        queue = ReviewQueue(self.config.database, allowed_groups=allowed)
        try:
            queued_leads = self._queue_new_leads(queue)
            added = review_round.queue_candidates(conn, queue, threshold=self.config.threshold, allowed_groups=allowed) if enqueue_candidates else 0
            processed = []
            review_error = None
            if queue.status(threshold=self.config.threshold)["pending"]:
                scope, params = queue_prefilter.downstream_scope(self._pipeline_groups('downstream'))
                queue_prefilter.expire_backlog(queue.db, scope=scope, params=params, reviews_only=True)
                pending_rows = queue.db.execute(
                    "SELECT group_peer,message_id,sender_peer,payload_json FROM review_queue "
                    "WHERE status='pending' AND purchase_intent_score > ?" + scope,
                    (self.config.threshold, *params),
                ).fetchall()
                for row in pending_rows:
                    payload = json.loads(row["payload_json"])
                    payload["target_profile"] = self.config.target_profile
                    if self.config.context != 20:
                        count = max(0, int(self.config.context))
                        payload["context_before"] = payload.get("context_before", [])[-count:] if count else []
                        payload["context_after"] = payload.get("context_after", [])[:count]
                    queue.db.execute("UPDATE review_queue SET payload_json=? WHERE group_peer=? AND message_id=? AND sender_peer=?",
                                     (json.dumps(payload, ensure_ascii=False), row["group_peer"], row["message_id"], row["sender_peer"]))
                try:
                    if callable(getattr(self.adapter, "start", None)) and not self.adapter.available:
                        self.adapter.start()
                except Exception as exc:
                    review_error = type(exc).__name__
                active = self.adapter if getattr(self.adapter, "interface_verified", False) and getattr(self.adapter, "available", False) else default_adapter()
                processed = queue.run(active, limit=limit, threshold=self.config.threshold, notify_live=True)
                review_error = review_error or next(
                    (item["status"] for item in reversed(processed) if item["status"] != "completed"), None)
            counts = queue.status(threshold=self.config.threshold)
            queued_leads += self._queue_new_leads(queue)
        finally:
            queue.close(); conn.close()
        return {"enqueued": added, "reviewed": sum(r.get("status") == "completed" for r in processed), "queue": counts,
                "leads_queued": queued_leads,
                "review_error": review_error,
                "review_adapter": "available" if getattr(self.adapter, "available", False) else "unavailable_unconfigured_or_unverified"}

    def _queue_new_leads(self, queue):
        notification_keys = [tuple(row) for row in queue.db.execute(
            "SELECT group_peer,message_id,sender_peer FROM live_review_notifications")]
        if not notification_keys:
            return 0
        rows = commands.candidate_rows(str(self.config.database), decisions=("lead",), limit=-1,
                                       confirmed_buyers=True, threshold=self.config.threshold,
                                       live_notifications_only=True)
        groups = {}
        states = commands.LeadStates()
        already_reported = set()
        try:
            already_reported.update(operator_list.legacy_peers(queue.db, states, {'reported', 'ignored'}))
            already_reported.update(operator_list.contacted(queue.db, states,
                                    {str(r['sender_peer']): r['sender'] for r in rows}))
            for row in rows:
                triple = (str(row.get("group_peer") or ""), str(row.get("message_id") or ""),
                          str(row.get("sender_peer") or ""))
                if triple[2] in already_reported:
                    continue
                groups.setdefault(triple[2] or commands.candidate_key(row), []).append(row)
        finally:
            states.close()
        box = NotificationOutbox(str(self.config.outbox))
        queued = 0
        try:
            for hits in groups.values():
                first = hits[0]
                key = f"lead:{first.get('group_peer')}:{first.get('message_id')}"
                payload = commands.render_targets(hits, label="新确认目标")
                queued += operator_notifications.record(box, commands.DESTINATION, LIVE_LEAD_SCOPE, key,
                    first.get('sender_peer'), 'down', any(float(h['purchase_intent_score']) >= .8 for h in hits),
                    [(key, payload)])
        finally:
            box.close()
        # Keep the full batch until every idempotent outbox insert succeeds.
        queue.db.execute("BEGIN IMMEDIATE")
        with queue.db:
            queue.db.executemany("DELETE FROM live_review_notifications WHERE group_peer=? AND message_id=? AND sender_peer=?",
                                 notification_keys)
        return queued

    def scan(self, *, collect_history=True, process=True, review_limit=MAX_BATCH):
        control = commands.CommandStore(str(self.config.audit))
        try:
            if control.scans_paused():
                return {"paused": True, "stored": 0, "groups": 0, "queue": {"pending": 0},
                        "review_adapter": "not_run_paused"}
            downstream_enabled = self._pipeline_enabled("downstream_enabled", default=True)
            upstream_enabled = self._pipeline_enabled("upstream_enabled", default=True)
        finally:
            control.close()
        try:
            if collect_history:
                with self.telegram_access():
                    if self.collector is _default_collect:
                        groups = self._selection()[1]
                        result = self.gotd.collect_batch(groups, self.config.database,
                            limit=max(1, self.config.message_limit), discover=False, verify_groups=True) if groups else None
                        items, report = (result.items, result.report) if result else ([], [])
                    else:
                        items, report = self.collector(self.config)
                    for entry in report:
                        if entry.get('peer'):
                            self.group_history[entry['peer']] = {'at':int(time.time()), 'ok':entry.get('status') == 'ok'}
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
            group_filter = self._pipeline_groups("downstream") if downstream_enabled else set()
            skipped, pending = 0, []
            if process and downstream_enabled:
                scope, params = queue_prefilter.downstream_scope(group_filter)
                skipped = queue_prefilter.sweep(store.conn, scope=scope, params=params, strict_peers=self._selection()[2])
                queue_prefilter.expire_backlog(store.conn, scope=scope, params=params)
                pending = store.pending_batch(MAX_BATCH, group_filter, screened=True)
            priority = jev_prefilter.enabled(store.conn, 'downstream') if downstream_enabled else False
            if pending and not callable(self.jev):
                raise RuntimeError("JEV is not configured")
            for item in pending:
                item["target_profile"] = self.config.target_profile
            options = {}
            if pending and self.joint and upstream_enabled:
                up_groups = self._pipeline_groups('upstream')
                options['joint'] = lambda item: self.joint.classify(item, 'downstream', up_groups)
            limits = self._jev_limits()
            results = self.jev(pending, workers=limits["workers"], store=store, **options) if pending else []
            for result in results:
                item = result["item"]
                key = (str(item["group_peer"]), str(item["message_id"]), str(item.get("sender_peer") or ""))
                if result.get("error"):
                    store.mark_failed([key], str(result["error"]))
                    continue
                inputs, outputs = usage_tokens(result.get("usage"))
                store.record_jev_classification(cache_key=result["cache_key"], usage_owner=bool(result.get("usage_owner", True)),
                    group_peer=key[0], message_id=key[1], sender_peer=key[2], model=result.get("model") or "",
                    answers=result.get("answers") or {}, input_tokens=inputs, output_tokens=outputs)
                store.mark_processed([key], reused=not result.get('usage_owner', True))
            if any(r.get('usage_owner') is True and r.get('cached') is False and not r.get('error') for r in results):
                if queue_prefilter.recover_once(store.conn):
                    skipped += queue_prefilter.sweep(store.conn, scope=scope, params=params, strict_peers=self._selection()[2])
        finally:
            store.close()
        result = {"stored": stored, "groups": len(report), "collector_error": collector_error,
                  "failed_groups": sum(1 for row in report if row.get("status") == "failed"),
                  "batch_size": len(pending), "local_skipped": skipped, "priority_mode": priority,
                  "jev_reused": sum(1 for row in results if not row.get('error') and not row.get('usage_owner', True)),
                  "jev_errors": sum(1 for row in results if row.get("error"))}
        if process and upstream_enabled and self._upstream_thread is None:
            result["upstream"] = self.process_upstream_batch()
        if process:
            result.update(self.review_pending(enqueue_candidates=True, limit=review_limit))
        return result

    def _pipeline_enabled(self, key, *, default):
        store = commands.CommandStore(str(self.config.audit))
        try:
            row = store.db.execute("SELECT value FROM runtime_control WHERE key=?", (key,)).fetchone()
            return str(row[0]).casefold() in {"1", "true", "yes", "on"} if row else bool(default)
        finally:
            store.close()

    def _pipeline_groups(self, lane):
        peers = None
        if self._active_groups or self.config.groups.is_file():
            peers = [group.peer for group in self._selection()[1]]
        return operator_groups.lane_scope(self.config, lane, peers)

    def _set_pipeline_enabled(self, key, enabled):
        store = commands.CommandStore(str(self.config.audit))
        try:
            store.db.execute("INSERT INTO runtime_control(key,value,updated_at) VALUES(?,?,CURRENT_TIMESTAMP) "
                             "ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=CURRENT_TIMESTAMP",
                             (key, "1" if enabled else "0"))
            store.db.commit()
        finally:
            store.close()

    def start_upstream_worker(self):
        # @ADR-0006：下游复核可能长时间等待模型，上游独占自己的调度线程，不能靠下游空闲才前进。
        self._upstream_thread = threading.Thread(target=self._upstream_loop, name="upstream", daemon=True)
        self._upstream_thread.start()

    def _upstream_loop(self):
        while not self._upstream_stop.is_set() and not self.config.stop.exists():
            delay = 5
            try:
                control = commands.CommandStore(str(self.config.audit))
                try:
                    paused = control.scans_paused()
                finally:
                    control.close()
                if not paused and self._pipeline_enabled("upstream_enabled", default=True):
                    self.upstream_busy = True
                    try:
                        result = self.process_upstream_batch(limit=MAX_BATCH, scheduled=True)
                        if result["screened"] or result["operator_notes"]["completed"] or result.get("reviewed"):
                            self.last_upstream_at = time.time()
                    finally:
                        self.upstream_busy = False
                    if result["queued"] or result["operator_notes"]["completed"]:
                        self.operator_activity.set()
                        self.activity.set()
                    if result["screened"] > result["failed"]:
                        delay = 0.5
                    elif result["failed"]:
                        delay = REVIEW_RETRY_SECONDS
                self._upstream_error = None
            except Exception as exc:
                self._upstream_error = type(exc).__name__
                delay = 15
            self._upstream_stop.wait(delay)

    def process_upstream_batch(self, limit=MAX_BATCH, *, scheduled=False):
        pipeline = upstream_pipeline.UpstreamPipeline(str(self.config.database), str(self.config.outbox),
                                                       threshold=self.config.threshold,
                                                       allowed_groups=self._pipeline_groups("upstream"), exact_peers=True)
        try:
            review = getattr(self.adapter, "review_upstream", None)
            if not callable(review):
                def review(_candidate):
                    raise RuntimeError("configured review model has no upstream review method")
            operator_notes = pipeline.process_operator_notes(review=review, limit=min(limit, 5))
            items = pipeline.pull_shared_messages(limit, quiet=QUIET_SECONDS if scheduled else 0,
                                                  max_wait=self.config.interval)
            share = self.joint and self._pipeline_enabled('downstream_enabled', default=True)
            down_groups = self._pipeline_groups('downstream') if share else None
            def classify(item):
                if share:
                    result = self.joint.classify(item, 'upstream', down_groups)
                    if result is not None:
                        return result
                return jev_classify.classify_upstream(
                    observer.redact_public_text(item.get("sender") or "public-group participant"),
                    observer.redact_public_text(item["text"]))
            limits = self._jev_limits()
            result = pipeline.process_batch(items, classify=classify, review=review, limit=limit, workers=limits["workers"],
                                           strict_peers=self._selection()[2])
            result["operator_notes"] = operator_notes
            return result
        finally:
            pipeline.close()

    def upstream_status(self):
        pipeline = upstream_pipeline.UpstreamPipeline(str(self.config.database), str(self.config.outbox),
                                                       threshold=self.config.threshold,
                                                       allowed_groups=self._pipeline_groups("upstream"), exact_peers=True)
        try:
            status = pipeline.status()
            status.update(self._up_drain.update(time.monotonic(), status['pending'], pipeline.allowed_groups))
            return status
        finally:
            pipeline.close()

    def health_summary(self) -> str:
        health = self.health
        label = {"healthy": "采集与筛选正常", "degraded": "部分环节异常，结果可能不完整",
                 "unhealthy": "筛选链路严重异常，结果可能不完整", "paused": "群采集已暂停",
                 "starting": "正在核验采集和筛选状态"}[health["state"]]
        lines = [label + "。"]
        if health["issues"]:
            lines.append("；".join(health["issues"]) + "。")
        if health.get("result") == "no_target":
            lines.append("最近一轮筛完，暂无新目标。")
        elif health.get("result") == "processing":
            lines.append(f"待初筛 {health['pending_jev']} 条，待复核 {health['pending_review']} 条。")
        return "\n".join(lines)

    def upstream_summary(self, counts):
        enabled = self._pipeline_enabled("upstream_enabled", default=True)
        control = commands.CommandStore(str(self.config.audit))
        try:
            paused = control.scans_paused()
        finally:
            control.close()
        state = ("已关闭" if not enabled else "已暂停" if paused else "运行异常" if self._upstream_error
                 else "运行中" if self._upstream_thread and self._upstream_thread.is_alive() else "已开启，尚未确认运行")
        return (f"上游{state}。近 24 小时初筛 {counts['screened_24h']} 条，复核 {counts['reviewed_24h']} 条。"
                f"累计明确供货 {counts['suppliers']} 人，待判断 {counts['observing']} 人。"
                f"队列待处理 {counts['pending']} 条，其中失败待重试 {counts['failed']} 条。")

    def upstream_report(self):
        pipeline = upstream_pipeline.UpstreamPipeline(str(self.config.database), str(self.config.outbox),
                                                       threshold=self.config.threshold,
                                                       allowed_groups=self._pipeline_groups("upstream"), exact_peers=True)
        try:
            counts = pipeline.status()
            if not counts["profiles"]:
                return "当前没有上游线索记录。\n" + self.upstream_summary(counts)
            return commands.REPORT_PART_SEPARATOR.join(upstream_pipeline._split_report(pipeline.report()))
        finally:
            pipeline.close()

    def report(self, upstream=False):
        if upstream:
            return self.upstream_report()
        candidates = commands.candidate_rows(str(self.config.database), decisions=("lead",), limit=-1,
                                             confirmed_buyers=True, threshold=self.config.threshold)
        rows = []
        with closing(sqlite3.connect(self.config.database, timeout=10)) as db, closing(commands.LeadStates()) as states:
            seen = operator_list.contacted(db, states, {str(r['sender_peer']): r['sender'] for r in candidates})
        for row in candidates:
            sender = str(row.get("sender_peer") or "")
            if not sender.isdecimal() or sender in seen:
                continue
            seen.add(sender)
            rows.append(row)
            if len(rows) == commands.MAX_ITEMS:
                break
        if not rows:
            message = "当前没有确认符合条件的求购线索。"
            if self.health["state"] in {"degraded", "unhealthy", "paused"} or self.health.get("result") == "processing":
                message += "\n" + self.health_summary()
            return message
        names = {str(row["group_peer"]): row["group_name"] for row in rows if row.get("group_name")}
        message = commands.render_targets(rows, live_names=names, label="确认求购")
        if self.health["state"] in {"degraded", "unhealthy", "paused"}:
            message += "\n" + self.health_summary()
        return message

    def _operator_project_context(self, question: str, store: commands.CommandStore) -> dict:
        context = {}
        try:
            runtime = status(self.config)
            context["runtime_status"] = {
                key: runtime.get(key) for key in (
                    "running", "scans_paused", "analysis_pipelines", "upstream_loaded", "upstream_queue",
                    "health", "collection_status", "operator_enabled",
                    "watch_started", "watch_groups", "review_adapter", "scan_error", "poll_error",
                    "review", "scan", "last_event_at") if key in runtime
            }
        except Exception as exc:
            context["runtime_status"] = {"read_error": type(exc).__name__}
        try:
            result = subprocess.run(["git", "status", "--short", "--branch"], cwd=Path(__file__).resolve().parent.parent,
                                    capture_output=True, text=True, timeout=3, check=False, shell=False,
                                    creationflags=gotd_collector.BACKGROUND_FLAGS)
            context["project_git_status"] = result.stdout[:1500]
        except (OSError, subprocess.TimeoutExpired):
            context["project_git_status"] = "本地版本状态暂不可读"
        lowered = str(question).lower()
        if any(term in lowered for term in ("报错", "故障", "失败", "异常", "日志", "诊断", "为什么没", "无法", "不能用")):
            context["runtime_log_excerpt"] = self._read_operator_diagnostic_logs()
        diagnostics = self._run_explicit_readonly_diagnostics(question)
        if diagnostics:
            context["readonly_diagnostics"] = diagnostics
        if any(term in lowered for term in ("机器人", "tgdsh", "项目", "需求", "代码", "程序", "实现", "技术债", "故障")):
            snippets = []
            for filename in ("需求基线.md", "实现与验收状态.md", "详细设计.md"):
                path = Path(__file__).resolve().parent.parent / "docs" / filename
                try:
                    text = path.read_text(encoding="utf-8")
                except OSError:
                    continue
                snippets.append({"document": filename, "excerpt": text[:3500]})
            context["project_documents"] = snippets
        local_analysis = any(term in lowered for term in ("上游", "下游")) and any(
            term in lowered for term in ("你", "机器人", "筛选", "找到", "运行", "在找", "进度", "线索"))
        if not local_analysis and any(hint in lowered for hint in CURRENT_INFO_HINTS):
            try:
                context["web_research"] = {
                    "verified": True, "checked_at": time.strftime("%Y-%m-%d %H:%M:%S %z"),
                    "results": public_web_search(question),
                    "instruction": "先综合搜索摘要回答；来源链接只在运营者追问时提供。",
                }
                if not context["web_research"]["results"]:
                    context["web_research"]["verified"] = False
            except (OSError, TimeoutError, urllib.error.URLError, ValueError) as exc:
                context["web_research"] = {"verified": False, "error": type(exc).__name__,
                                           "instruction": "未能联网核实，必须明确说明。"}
        return context

    def _read_operator_diagnostic_logs(self) -> list[dict]:
        """Read only bounded error lines from the private runtime log folder."""
        from telegram_store import strip_credentials
        log_dir = (self.config.data / "logs").resolve()
        if not log_dir.is_dir():
            return []
        results = []
        sensitive = re.compile(r"(?i)(error|warning|exception|traceback|failed|timeout|失败|异常|错误|超时|重试)")
        for path in sorted(log_dir.glob("*.log"), key=lambda item: item.stat().st_mtime, reverse=True)[:3]:
            try:
                path.resolve(strict=True).relative_to(log_dir)
                tail = path.read_bytes()[-64_000:].decode("utf-8", errors="replace")
            except (OSError, ValueError):
                continue
            lines = [strip_credentials(line)[:500] for line in tail.splitlines() if sensitive.search(line)]
            if lines:
                results.append({"file": path.name[:100], "lines": lines[-30:]})
        return results

    def _run_explicit_readonly_diagnostics(self, question: str) -> list[dict]:
        """Run only exact, user-requested read-only checks; never parse arbitrary shell text."""
        lowered = str(question or "").casefold()
        requested = []
        if "git status --short --branch" in lowered or "运行 git status" in lowered:
            requested.append(("git status", ["git", "status", "--short", "--branch"]))
        if "git diff --check" in lowered or "检查 diff" in lowered:
            requested.append(("git diff --check", ["git", "diff", "--check"]))
        if "python --version" in lowered or "python 版本" in lowered:
            requested.append(("python --version", [sys.executable, "--version"]))
        root = Path(__file__).resolve().parent.parent
        results = []
        for label, argv in requested:
            try:
                proc = subprocess.run(argv, cwd=root, capture_output=True, text=True,
                                      timeout=5, check=False, shell=False,
                                      creationflags=gotd_collector.BACKGROUND_FLAGS)
                output = (proc.stdout + proc.stderr).strip()
                results.append({"command": label, "exit_code": proc.returncode,
                                "output": output[:2000]})
            except (OSError, subprocess.TimeoutExpired) as exc:
                results.append({"command": label, "error": type(exc).__name__})
        return results

    def _read_operator_attachments(self, message: dict) -> list[dict]:
        from telegram_store import strip_credentials
        media = message.get("media") or message.get("document") or message.get("photo")
        if not media:
            return []
        if isinstance(media, list):
            candidates = media
        elif isinstance(media, dict):
            candidates = media.get("sizes") if isinstance(media.get("sizes"), list) else [media]
        else:
            candidates = [{"file_name": "attachment", "mime_type": "", "unavailable": True}]
        result = []
        total_size = 0
        incoming = (self.config.data / "incoming").resolve()
        incoming.mkdir(parents=True, exist_ok=True)
        for item in candidates[:5]:
            if not isinstance(item, dict):
                continue
            raw_path = next((item.get(key) for key in ("local_path", "file_path", "path")
                             if isinstance(item.get(key), str) and item.get(key)), None)
            name = str(item.get("file_name") or item.get("name") or (Path(raw_path).name if raw_path else "attachment"))
            suffix = Path(name).suffix.casefold()
            if suffix in {".zip", ".rar", ".7z", ".tar", ".gz"}:
                result.append({"kind": "unsupported_archive", "name": strip_credentials(name)[:120]})
                continue
            if not raw_path or item.get("unavailable"):
                result.append({"kind": "unavailable", "name": strip_credentials(name)[:120],
                               "reason": "Telegram CLI did not provide a downloaded local copy"})
                continue
            try:
                path = Path(raw_path).resolve(strict=True)
                path.relative_to(incoming)
                if not path.is_file():
                    raise ValueError("not a regular file")
                size = path.stat().st_size
                if size > 5 * 1024 * 1024 or total_size + size > 8 * 1024 * 1024:
                    result.append({"kind": "too_large", "name": strip_credentials(name)[:120], "size": size})
                    continue
                total_size += size
                mime = str(item.get("mime_type") or item.get("mime") or "").split(";", 1)[0].lower()
                if suffix in {".png", ".jpg", ".jpeg", ".webp", ".gif"} or mime.startswith("image/"):
                    expected = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                                ".webp": "image/webp", ".gif": "image/gif"}
                    mime = expected.get(suffix, mime)
                    if mime not in {"image/png", "image/jpeg", "image/webp", "image/gif"}:
                        result.append({"kind": "unsupported", "name": strip_credentials(name)[:120]})
                        continue
                    import base64
                    result.append({"kind": "image", "name": strip_credentials(name)[:120],
                                   "mime_type": mime, "data": base64.b64encode(path.read_bytes()).decode("ascii")})
                elif suffix in {".txt", ".log", ".py", ".json", ".md", ".yaml", ".yml",
                                ".toml", ".csv", ".ini", ".xml", ".html", ".js", ".ts",
                                ".java", ".go", ".rs", ".ps1", ".sql"} or mime.startswith("text/"):
                    raw = path.read_bytes()
                    text = raw.decode("utf-8-sig", errors="replace")
                    result.append({"kind": "text", "name": strip_credentials(name)[:120],
                                   "content": strip_credentials(text)[:30000]})
                else:
                    result.append({"kind": "unsupported", "name": strip_credentials(name)[:120]})
            except (OSError, ValueError):
                result.append({"kind": "unavailable", "name": strip_credentials(name)[:120],
                               "reason": "file not readable in the private incoming folder"})
        return result

    def answer_operator_chat(self, question: str, store: commands.CommandStore, *,
                             persist: bool = True, history_override: list[dict] | None = None,
                             conversation_summary: str = "", attachments: list[dict] | None = None) -> str:
        attachments = attachments or []
        converse = getattr(self.adapter, "converse", None)
        if not callable(converse) or not getattr(self.adapter, "available", False):
            from dsh_review import DSHUnavailable
            raise DSHUnavailable("operator conversation model unavailable")
        from telegram_store import STORE_SECRET_PATTERNS

        from telegram_store import strip_credentials
        question = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", str(question or ""))
        if not question:
            return "我没看到具体内容，再发一次试试？"
        secret_patterns = STORE_SECRET_PATTERNS[:6]
        for pattern in secret_patterns:
            question = pattern.sub("[credential]", question)
        question = strip_credentials(question)[:20000]
        history = history_override if history_override is not None else store.all_chat_history()
        for turn in history:
            for pattern in secret_patterns:
                turn["content"] = pattern.sub("[credential]", turn["content"])
            turn["content"] = strip_credentials(turn["content"])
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
        memories = store.list_memories()
        facts = {"target_profile": self.config.target_profile,
                 "status": status, "recent_confirmed_leads": leads,
                    "confirmed_memories": [{"category": row["category"], "content": row["content"]}
                                        for row in memories if row.get("status", "active") == "active"],
                 "conversation_summary": conversation_summary,
                 "local_date": time.strftime("%Y-%m-%d")}
        context = self._operator_project_context(question, store)
        facts = {"runtime_status": context.pop("runtime_status", {}), **facts, **context}
        attachment_text = "\n".join(
            f"附件 {item.get('name','')}：\n{item.get('content','')}"
            for item in attachments if item.get("kind") == "text")
        if attachment_text:
            question += "\n\n本轮上传的文本/代码文件内容（只用于当前排查）：\n" + attachment_text
        from telegram_store import sanitize_record
        facts = sanitize_record(facts)
        multimodal = getattr(self.adapter, "converse_with_attachments", None)
        if attachments and callable(multimodal):
            answer = multimodal(question, history=history, facts=facts, attachments=attachments)
        else:
            unavailable = [item for item in attachments if item.get("kind") != "text"]
            if unavailable:
                question += "\n\n附件状态：" + json.dumps(
                    [{"name": item.get("name"), "kind": item.get("kind"), "reason": item.get("reason")}
                     for item in unavailable], ensure_ascii=False)
            answer = converse(question, history=history, facts=facts)
        if not isinstance(answer, str) or not answer.strip():
            raise ValueError("conversation model returned an empty answer")
        for pattern in secret_patterns:
            answer = pattern.sub("[credential]", answer)
        answer = answer[:30000]
        for pattern in secret_patterns:
            answer = pattern.sub("[credential]", answer)
        answer = strip_credentials(answer)
        if persist:
            store.save_chat_turn(question, answer)
        return answer

    def _render_memory_console(self, store: commands.CommandStore) -> str:
        memories = store.list_memories()
        proposals = store.pending_memory()
        lines = ["已确认长期记忆："]
        if memories:
            lines.extend(f"{row['id']}. [{row['category']}] {row['content']}" +
                         ("（待复核）" if row.get("needs_review") else "") for row in memories)
        else:
            lines.append("（暂无）")
        if proposals:
            lines.append("\n待你逐条确认的候选：")
            lines.extend(f"{index}. [{row['category']}] {row['content']}"
                         for index, row in enumerate(proposals, 1))
        lines.append("\n逐条发“确认记忆 编号”或“否决记忆 编号”；修改请发“修改记忆 编号 新内容”。"
                     "已保存记忆可用“保留记忆 编号”“删除记忆 编号”管理。发“#记忆已删除”查看可恢复项。")
        return "\n".join(lines)

    def _handle_memory_message(self, text: str, store: commands.CommandStore) -> str | None:
        body = str(text or "").strip()
        if body in {"#记忆", "记忆", "查看记忆", "列出记忆"}:
            return self._render_memory_console(store)
        if body in {"#记忆已删除", "查看已删除记忆"}:
            rows = [row for row in store.list_memories(include_deleted=True) if row["status"] == "deleted"]
            return ("\n".join(f"{row['id']}. [{row['category']}] {row['content']}"
                               for row in rows) if rows else "没有已删除的记忆。") + (
                                   "\n发“恢复记忆 编号”可恢复。")
        match = re.fullmatch(r"(确认记忆|否决记忆)\s+(\d+)", body)
        if match:
            proposals = store.pending_memory()
            index = int(match.group(2))
            mapped = [int(proposals[index - 1]["id"])] if 1 <= index <= len(proposals) else []
            if not mapped:
                return "没有匹配的候选记忆；发“#记忆”查看当前列表。"
            count = (store.accept_memory_proposals(mapped) if match.group(1) == "确认记忆"
                     else store.reject_memory_proposals(mapped))
            return f"已处理 {count} 条记忆。\n\n" + self._render_memory_console(store)
        match = re.fullmatch(r"修改记忆\s+(\d+)\s+(.+)", body, re.S)
        if match:
            proposals = store.pending_memory()
            index, content = int(match.group(1)), match.group(2).strip()
            if 1 <= index <= len(proposals):
                store.create_memory_proposal(proposals[index - 1]["category"], content, [])
                store.reject_memory_proposals([int(proposals[index - 1]["id"])])
                return "已把修改内容列为新候选，旧候选撤下；发“#记忆”后逐条确认。"
            memories = store.list_memories()
            row = next((item for item in memories if int(item["id"]) == index), None)
            if row:
                proposal_id = store.update_memory(index, content)
                return ("修改候选已建立，原记录可恢复；请发“#记忆”逐条确认新内容。"
                        if proposal_id else "没能建立修改候选。")
            return "找不到该编号；发“#记忆”查看当前列表。"
        match = re.fullmatch(r"(保留记忆|删除记忆|恢复记忆)\s+(\d+)", body)
        if match:
            memory_id = int(match.group(2))
            action = match.group(1)
            ok = (store.retain_memory(memory_id) if action == "保留记忆" else
                  store.restore_memory(memory_id) if action == "恢复记忆" else
                  store.delete_memory(memory_id))
            if not ok:
                return "找不到这条有效记忆；发“#记忆”查看当前列表。"
            description = {"保留记忆": "保留并推迟14天后复核",
                           "删除记忆": "软删除（原记录可恢复）",
                           "恢复记忆": "恢复"}[action]
            return f"已将记忆 {memory_id} 标记为{description}。"
        return None

    def route_operator_message(self, text: str, message_id: str, store, *,
                               defer_chat: bool = False, attachments: list[dict] | None = None):
        from telegram_store import STORE_SECRET_PATTERNS

        original_text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", str(text or "")).strip()
        command_text = commands.sanitize_command(original_text)
        text = original_text[:20000]
        request = operator_list.parse(original_text)
        if request:
            first = not store.has_incoming(commands.ALLOWED_PEER, message_id)
            reply = ""
            if first:
                error = None
                try:
                    reply = operator_list.handle(self.config, request, commands.ALLOWED_PEER, message_id)
                except sqlite3.Error as exc:
                    error = type(exc).__name__
                    reply = "名单暂时无法读取，请稍后重发指令。"
                first = store.record_incoming(commands.ALLOWED_PEER, message_id, "operator_list", True,
                                              "operator contact list", original_text)
                store.finish(commands.ALLOWED_PEER, message_id, "incoming", "failed" if error else "handled", error)
            return {"allowed": True, "first_time": first, "intent": "operator_list",
                    "chat_eligible": False, "reply": reply}
        if original_text.startswith("上游补充"):
            first = store.record_incoming(commands.ALLOWED_PEER, message_id, "upstream_note", True,
                                          "operator supplied upstream note", original_text)
            if not first:
                return {"allowed": True, "first_time": False, "intent": "upstream_note",
                        "chat_eligible": False, "reply": "这条补充已处理过，没有重复入队。"}
            match = re.fullmatch(r"上游补充\s+(@[A-Za-z0-9_]{4,32}|[0-9]{1,18}|[^\s@]{1,80})\s+([\s\S]{1,18000})", original_text)
            if not match:
                reply = "请按格式发：上游补充 <名单编号或 @用户名> <转发内容或补充信息>。找不到或无法唯一对应账号时，我会先请你确认。"
            else:
                target, note = match.groups()
                user_verified = bool(re.search(r"(?:我|我们).{0,12}(?:测试过|实测过|验证过)", note))
                pipeline = upstream_pipeline.UpstreamPipeline(str(self.config.database), str(self.config.outbox),
                                                               threshold=self.config.threshold)
                try:
                    queued = pipeline.queue_operator_note(message_id, target, note, user_verified=user_verified)
                finally:
                    pipeline.close()
                if queued["queued"]:
                    reply = ("已收到并排入上游档案更新。未明确写“我测试过/实测过/验证过”的内容按未验证信息保存。"
                             "我不会把它当成用户实测结论。")
                elif queued["reason"] == "already_queued":
                    reply = "这条补充已排队，没有重复保存。"
                else:
                    reply = "无法唯一匹配上游。请发 #list 全部 核对，再发“上游补充 03 补充内容”。"
            store.finish(commands.ALLOWED_PEER, message_id, "incoming", "handled")
            return {"allowed": True, "first_time": True, "intent": "upstream_note",
                    "chat_eligible": False, "reply": reply}
        for pattern in STORE_SECRET_PATTERNS[:6]:
            text = pattern.sub("[credential]", text)
        memory_reply = self._handle_memory_message(command_text, store)
        if memory_reply is not None:
            first = store.record_incoming(commands.ALLOWED_PEER, message_id, "memory", True, "memory operation", command_text)
            return {"allowed": True, "first_time": first, "intent": "memory", "chat_eligible": False,
                    "reply": memory_reply}
        folder_reply = self._folder_command(command_text, message_id, store)
        intent = commands.parse(command_text)
        report = self.upstream_report if intent.kind == "upstream_targets" else self.report
        result = (commands.handle(command_text, commands.ALLOWED_PEER, message_id,
                                  str(self.config.database), False, store, report=report)
                  if folder_reply is None else
                  {"allowed": True, "first_time": store.record_incoming(
                      commands.ALLOWED_PEER, message_id, commands.parse(command_text).kind,
                      True, "folder selection", command_text), "intent": commands.parse(command_text).kind,
                   "reply": folder_reply})
        if result.get("first_time") and result.get("intent") == "status":
            upstream = self.upstream_status()
            downstream_enabled = self._pipeline_enabled("downstream_enabled", default=True)
            pipeline_status = ("我能找 CCmax 上游，发“查上游”看供货、代理和引荐线索。\n"
                               + self.upstream_summary(upstream) + f"\n下游{'开启' if downstream_enabled else '关闭'}。")
            result["reply"] = pipeline_status + "\n" + self.health_summary() + "\n\n" + result["reply"]
        if (folder_reply is None and result.get("first_time")
                and result.get("chat_eligible") is True):
            question = original_text
            for pattern in STORE_SECRET_PATTERNS:
                question = pattern.sub("[credential]", question)
            from telegram_store import strip_credentials
            question = strip_credentials(question)[:20000]
            if defer_chat:
                store.enqueue_operator_chat(commands.ALLOWED_PEER, message_id, question, attachments)
                result["reply"] = "收到，我把你刚才连续发的内容合起来看，稍后回复。"
                store.finish(commands.ALLOWED_PEER, message_id, "incoming", "chat_queued")
            else:
                try:
                    result["reply"] = self.answer_operator_chat(question, store)
                except Exception as exc:
                    result["chat_error"] = type(exc).__name__
                    result["reply"] = "模型暂时没能回答；请稍后重发。"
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
                    if intent in {"enable_upstream", "disable_upstream", "enable_downstream", "disable_downstream"}:
                        key = "upstream_enabled" if "upstream" in intent else "downstream_enabled"
                        enabled = intent.startswith("enable_")
                        self._set_pipeline_enabled(key, enabled)
                        lane = "上游供货筛选" if "upstream" in intent else "下游采购筛选"
                        result = f"已{'开启' if enabled else '关闭'}{lane}。共享群采集继续运行；另一条分析管线不受影响。"
                    elif intent == "pause_scan":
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
                        result = self.report(upstream=intent == "upstream_targets")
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
                text = str(message.get("text") or "")
                attachments = self._read_operator_attachments(message)
                if not text.strip() and not attachments and not (message.get("media") or message.get("document") or message.get("photo")):
                    continue
                result = self.route_operator_message(text, message_id, store, defer_chat=True,
                                                     attachments=attachments)
                result["message_id"] = message_id
                results.append(result)
                if result.get("first_time"):
                    if commands.should_ack(result):
                        commands.queue_ack(message_id, outbox=str(self.config.outbox))
                    if result.get("reply") and result.get("intent") != "unrelated":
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
        # Usernames are mutable and may be absent from cached chat rows. The
        # configured numeric peer ID is the stable Telegram identity boundary.
        return (peer.get("type") == "user"
                and str(peer.get("id") or "") == commands.ALLOWED_PEER)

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
                    text = str(message.get("text") or "")
                    attachments = self._read_operator_attachments(message)
                    message_id = str(message["id"])
                    if text or attachments or message.get("media") or message.get("document") or message.get("photo"):
                        result = self.route_operator_message(text, message_id, store, defer_chat=True,
                                                             attachments=attachments)
                        result["message_id"] = message_id
                        results.append(result)
                        if (result.get("first_time") and result.get("reply")
                                and result.get("intent") not in ("filter_review", "unrelated")):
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
                                              check=True, shell=False, timeout=30,
                                              creationflags=gotd_collector.BACKGROUND_FLAGS)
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
        relay_review.suppress_pending_outbox(self.config.database, self.config.outbox)
        if self.flush is not None:
            return self.flush(self.config.cdp, str(self.config.outbox), send=True, dry_run=False)
        operator_list.recover_replies(self.config)
        box = NotificationOutbox(str(self.config.outbox))
        flushed = []
        try:
            operator_notifications.schedule(box, commands.DESTINATION)
            # {意图：指令回执和本轮新复核的线索即时发送；旧版批量队列不自动回放。}
            rows = list(box.db.execute(
                "SELECT group_peer,message_id FROM private_notification_outbox "
                "WHERE destination=? AND group_peer IN (?,?,?,?) AND status='pending' "
                "ORDER BY created_at,rowid LIMIT 20",
                (commands.DESTINATION, commands.REPLY_SCOPE, LIVE_LEAD_SCOPE, commands.UPSTREAM_SCOPE, operator_notifications.DIGEST)))
            if rows:
                with self.telegram_access():
                    for row in rows:
                        if self.config.stop.exists():
                            break
                        if (row['group_peer'] == LIVE_LEAD_SCOPE and
                                operator_list.suppress_pending(self.config, row['message_id'])):
                            box.db.execute("UPDATE private_notification_outbox SET status='failed',"
                                           "last_error='operator_contacted' WHERE destination=? AND group_peer=? "
                                           "AND message_id=? AND status='pending'",
                                           (commands.DESTINATION, LIVE_LEAD_SCOPE, row['message_id']))
                            continue
                        attempted = box.send_one(
                            commands.DESTINATION, row["group_peer"], row["message_id"],
                            lambda _destination, payload: self._send_operator_message(payload))
                        if attempted and box.get(commands.DESTINATION, row["group_peer"], row["message_id"])["status"] == "sent":
                            flushed.append({"scope": row["group_peer"], "message_id": row["message_id"]})
                            if row["group_peer"] == LIVE_LEAD_SCOPE:
                                parts = str(row["message_id"]).split(":")
                                if len(parts) >= 3:
                                    commands._mark_lead_reported(f"{parts[1]}:{parts[2]}")
        finally:
            box.close()
        return flushed

    def operator_chat_delay(self) -> float | None:
        store = commands.CommandStore(str(self.config.audit))
        try:
            rows = store.db.execute(
                "SELECT status,created_ts,next_attempt_ts FROM pending_operator_chat "
                "WHERE peer=? AND status IN ('queued','retry') ORDER BY created_ts",
                (commands.ALLOWED_PEER,),
            ).fetchall()
        finally:
            store.close()
        if not rows:
            return None
        now = time.time()
        if rows[0]["status"] == "retry" and float(rows[0]["next_attempt_ts"]) > now:
            return float(rows[0]["next_attempt_ts"]) - now
        return max(0.0, max(float(row["created_ts"]) for row in rows) +
                   OPERATOR_CHAT_QUIET_SECONDS - now)

    def process_operator_chat(self) -> dict:
        # @ADR-0004：先持久化再经5秒静默合批，避免同步模型调用丢失运营私聊问题。
        store = commands.CommandStore(str(self.config.audit))
        try:
            batch = store.due_operator_chat(OPERATOR_CHAT_QUIET_SECONDS)
            if not batch:
                queued = store.db.execute(
                    "SELECT message_id FROM pending_operator_chat WHERE peer=? AND status='queued' "
                    "ORDER BY created_ts,message_id LIMIT 1",
                    (commands.ALLOWED_PEER,),
                ).fetchone()
                if queued:
                    box = NotificationOutbox(self.config.outbox)
                    try:
                        box.enqueue(commands.DESTINATION, commands.REPLY_SCOPE,
                                    f"chat-received:{queued['message_id']}",
                                    "收到，我会先合并你连续5秒内发来的消息，再一起回答。")
                    finally:
                        box.close()
                due = store.due_fact_memories()
                if due:
                    entries = "\n".join(f"{item['id']}. {item['content']}" for item in due)
                    reminder_date = time.strftime("%Y-%m-%d")
                    box = NotificationOutbox(self.config.outbox)
                    try:
                        box.enqueue(commands.DESTINATION, commands.REPLY_SCOPE,
                                    f"memory-review:{reminder_date}",
                                    "这些事实记忆已到复核时间，请逐条回复“保留记忆 编号”“修改记忆 编号 新内容”或“删除记忆 编号”。\n" + entries)
                    finally:
                        box.close()
                    store.advance_fact_reminder([int(item["id"]) for item in due])
                failures = store.db.execute(
                    """SELECT MIN(message_id) AS first_id,MIN(first_failed_ts) AS failed_at,
                              MAX(alert_sent) AS alerted,COUNT(*) AS n
                       FROM pending_operator_chat WHERE peer=? AND status='retry' AND first_failed_ts IS NOT NULL""",
                    (commands.ALLOWED_PEER,),
                ).fetchone()
                if failures and failures["failed_at"] and not failures["alerted"] and (
                        time.time() - float(failures["failed_at"]) >= OPERATOR_CHAT_ALERT_SECONDS):
                    box = NotificationOutbox(self.config.outbox)
                    try:
                        box.enqueue(commands.DESTINATION, commands.REPLY_SCOPE,
                                    f"chat-delayed:{failures['first_id']}",
                                    f"私聊问题已重试超过1小时（{failures['n']}条仍待回答）。问题已保留，会继续重试；恢复后我会补答。")
                    finally:
                        box.close()
                    store.db.execute(
                        "UPDATE pending_operator_chat SET alert_sent=1 WHERE peer=? AND status='retry'",
                        (commands.ALLOWED_PEER,))
                    store.db.commit()
                return {"processed": 0, "pending": int(failures["n"] or 0) if failures else 0}

            message_ids = [str(row["message_id"]) for row in batch]
            questions = [str(row["content"]) for row in batch if str(row.get("content") or "").strip()]
            attachments = []
            for row in batch:
                try:
                    attachments.extend(json.loads(row.get("attachment_json") or "[]"))
                except ValueError:
                    continue
            question = "\n".join(questions)
            try:
                box = NotificationOutbox(self.config.outbox)
                try:
                    box.enqueue(commands.DESTINATION, commands.REPLY_SCOPE,
                                f"chat-received:{message_ids[0]}",
                                f"正在处理刚才合并的 {len(questions) or len(message_ids)} 条消息。")
                finally:
                    box.close()
                self.flush_operator()
                context_chars = max(100000, int(self.config.conversation_context_chars))
                history, summary = store.conversation_context(context_chars)
                all_history = store.all_chat_history()
                if sum(len(str(row.get("content") or "")) for row in all_history) > context_chars:
                    old_summary, old_turns, through_id = store.history_for_compaction(
                        threshold=int(context_chars * 0.75))
                    summarize = getattr(self.adapter, "summarize_conversation", None)
                    if old_turns and callable(summarize) and getattr(self.adapter, "available", False):
                        compressed = summarize(old_summary=old_summary, turns=old_turns)
                        store.save_context_summary(compressed, through_id)
                        history, summary = store.conversation_context(context_chars)
                current_history = history
                if attachments:
                    current_history.append({"role": "user", "content":
                        "用户附带了本轮排查材料；具体内容只在本次请求中提供。"})
                answer = self.answer_operator_chat(
                    question or "请查看我刚上传的材料并告诉我需要提供什么信息。",
                    store, persist=False, history_override=current_history,
                    conversation_summary=summary, attachments=attachments)
                proposal_method = getattr(self.adapter, "extract_memory_proposals", None)
                proposals = []
                if callable(proposal_method) and getattr(self.adapter, "available", False):
                    proposal_history = current_history + [
                        {"role": "user", "content": value} for value in questions
                    ] + [{"role": "assistant", "content": answer}]
                    try:
                        proposals = proposal_method(
                            history=proposal_history,
                            existing=[{"category": row["category"], "content": row["content"]}
                                      for row in store.list_memories()])
                    except Exception:
                        proposals = []
                for proposal in proposals:
                    store.create_memory_proposal(
                        proposal.get("category", ""), proposal.get("content", ""), message_ids)
                if proposals:
                    answer += "\n\n我整理了几条可能值得记住的结论，尚未保存。发“#记忆”逐条查看并选择确认或否决。"
                response_key = f"chat:{message_ids[0]}:{message_ids[-1]}"
                commands.queue_reply(store, response_key,
                                     commands.REPORT_PART_SEPARATOR.join(render_chat_chunks(answer)),
                                     outbox=str(self.config.outbox))
                store.complete_operator_chat(message_ids, questions or ["[附件问题]"], answer)
                for message_id in message_ids:
                    store.finish(commands.ALLOWED_PEER, message_id, "incoming", "chat_replied")
                return {"processed": len(message_ids), "pending": 0}
            except Exception as exc:
                failure = store.defer_operator_chat(message_ids, type(exc).__name__,
                                                    OPERATOR_CHAT_RETRY_SECONDS)
                if all(int(row["attempts"] or 0) == 0 for row in batch):
                    box = NotificationOutbox(self.config.outbox)
                    try:
                        box.enqueue(commands.DESTINATION, commands.REPLY_SCOPE,
                                    f"chat-unavailable:{message_ids[0]}",
                                    "模型暂时无法回答，我已保留问题并每分钟自动重试；连接恢复后会补答。")
                    finally:
                        box.close()
                if failure["first_failed_ts"] and not failure["alert_sent"] and (
                        time.time() - float(failure["first_failed_ts"]) >= OPERATOR_CHAT_ALERT_SECONDS):
                    box = NotificationOutbox(self.config.outbox)
                    try:
                        box.enqueue(commands.DESTINATION, commands.REPLY_SCOPE,
                                    f"chat-delayed:{message_ids[0]}",
                                    "私聊问题已重试超过1小时，问题仍保留并会继续重试；恢复后我会补答。")
                    finally:
                        box.close()
                    store.mark_operator_chat_alerted(message_ids)
                return {"processed": 0, "pending": len(batch), "error": type(exc).__name__}
        finally:
            store.close()

    def process_proactive_chat(self, *, now: dt.datetime | None = None) -> dict:
        """Ask the shared model whether one relevant operator-only topic is worth raising."""
        if not self.operator_enabled or not self.operator_verified:
            return {"checked": False, "reason": "operator_not_verified"}
        store = commands.CommandStore(str(self.config.audit))
        try:
            queued = store.proactive_suggestions("queued")
            box = NotificationOutbox(self.config.outbox)
            try:
                for row in queued:
                    base_key = str(row.get("notification_key") or "")
                    delivery_rows = list(box.db.execute(
                        "SELECT status FROM private_notification_outbox WHERE destination=? AND group_peer=? "
                        "AND (message_id=? OR message_id LIKE ?)",
                        (commands.DESTINATION, commands.REPLY_SCOPE,
                         f"cmd:{commands.ALLOWED_PEER}:{base_key}",
                         f"cmd:{commands.ALLOWED_PEER}:{base_key}:part%")))
                    if delivery_rows and all(item["status"] == "sent" for item in delivery_rows):
                        store.mark_proactive_sent(row["notification_key"])
            finally:
                box.close()

            local_now = now or dt.datetime.now(commands.CST)
            today = local_now.strftime("%Y-%m-%d")
            is_quiet = local_now.hour >= 23 or local_now.hour < 8
            if not is_quiet:
                date_row = store.db.execute(
                    "SELECT value FROM runtime_control WHERE key='proactive_digest_date'").fetchone()
                if not date_row or date_row[0] != today:
                    overnight = [row for row in store.proactive_suggestions("proposed")
                                 if str(row["created_at"])[:10] < today]
                    if overnight:
                        summarize = getattr(self.adapter, "summarize_proactive_messages", None)
                        if callable(summarize) and getattr(self.adapter, "available", False):
                            summary = summarize(messages=[row["content"] for row in overnight])
                        else:
                            summary = "昨晚有几条值得继续聊的话题：" + "；".join(
                                row["content"] for row in overnight[:5])
                        if not summary.strip():
                            summary = "昨晚积攒的话题：\n" + "\n".join(
                                f"· {row['content']}" for row in overnight[:20])
                        if summary.strip():
                            key = f"proactive-digest:{today}"
                            chunks = render_chat_chunks(summary)
                            box = NotificationOutbox(self.config.outbox)
                            try:
                                commands.queue_reply(store, key, commands.REPORT_PART_SEPARATOR.join(chunks),
                                                     outbox=str(self.config.outbox))
                            finally:
                                box.close()
                            store.mark_proactive_queued(
                                [int(row["id"]) for row in overnight], key)
                    with store.db:
                        store.db.execute(
                            "INSERT INTO runtime_control(key,value,updated_at) VALUES('proactive_digest_date',?,CURRENT_TIMESTAMP) "
                            "ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at",
                            (today,))
                daytime = [row for row in store.proactive_suggestions("proposed")
                           if str(row["created_at"])[:10] == today]
                for row in daytime:
                    key = f"proactive:{row['id']}"
                    box = NotificationOutbox(self.config.outbox)
                    try:
                        commands.queue_reply(store, key,
                                             commands.REPORT_PART_SEPARATOR.join(
                                                 render_chat_chunks(row["content"])),
                                             outbox=str(self.config.outbox))
                    finally:
                        box.close()
                    store.mark_proactive_queued([int(row["id"])], key)

            method = getattr(self.adapter, "propose_proactive_chat", None)
            if not callable(method) or not getattr(self.adapter, "available", False):
                return {"checked": True, "suggested": False, "reason": "model_unavailable"}
            history, summary = store.conversation_context(
                max(100000, int(self.config.conversation_context_chars)))
            facts = {"local_date": today, "conversation_summary": summary,
                     "confirmed_memories": [{"category": row["category"], "content": row["content"]}
                                            for row in store.list_memories()]}
            facts.update(self._operator_project_context("主动话题", store))
            from telegram_store import sanitize_record
            proposal = method(history=history, facts=sanitize_record(facts)).strip()
            if not proposal:
                return {"checked": True, "suggested": False}
            item_id = store.add_proactive_suggestion(proposal)
            if item_id is None:
                return {"checked": True, "suggested": False}
            if not is_quiet:
                key = f"proactive:{item_id}"
                chunks = render_chat_chunks(proposal)
                box = NotificationOutbox(self.config.outbox)
                try:
                    commands.queue_reply(store, key, commands.REPORT_PART_SEPARATOR.join(chunks),
                                         outbox=str(self.config.outbox))
                finally:
                    box.close()
                store.mark_proactive_queued([item_id], key)
            return {"checked": True, "suggested": True, "queued_for_morning": is_quiet}
        finally:
            store.close()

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
        chat_result = self.process_operator_chat()
        state["operator_chat"] = chat_result
        if time.monotonic() >= self.next_proactive_check:
            self.next_proactive_check = time.monotonic() + PROACTIVE_CHECK_SECONDS
            try:
                state["proactive_chat"] = self.process_proactive_chat()
            except Exception as exc:
                state["proactive_chat"] = {"checked": False, "error": type(exc).__name__}
        sent = len(self.flush_operator()) if state.get("operator_identity_ok") else 0
        controls = self.consume_instructions()
        state["scans_paused"] = controls["paused"]
        if state.get("operator_identity_ok"):
            state["operator_sent"] = sent + len(self.flush_operator())


def run(config, adapter=None):
    lock = InstanceLock(config.lock)
    gate = InstanceLock(config.data / 'directory.lock')
    if not gate.acquire():
        raise RuntimeError("正在刷新 Telegram 目录，请稍后启动")
    try:
        if not lock.acquire():
            raise RuntimeError("another web runtime is running")
    finally:
        gate.release()
    runtime = None
    try:
        config.stop.unlink(missing_ok=True)
        started = time.time()
        write_status(config, pid=os.getpid(), started_at=started, phase="starting", phase_since=started)
        runtime = WebRuntime(config, adapter=adapter)
        recovered = runtime.prepare()
        next_poll = next_recovery = time.monotonic()
        next_watch = next_poll
        runtime.next_operator_recovery = next_poll
        next_review = time.monotonic()
        next_health = time.monotonic()
        state = {"pid": os.getpid(), "recovered": recovered, "started_at": started,
                 "policy_version": POLICY_VERSION,
                 "review_adapter": "available" if getattr(getattr(runtime, "adapter", None), "available", False)
                 else "unavailable_unconfigured_or_unverified"}
        state["operator_enabled"] = bool(getattr(runtime, "operator_enabled", False))
        control = commands.CommandStore(str(config.audit))
        try:
            state["scans_paused"] = control.scans_paused()
        finally:
            control.close()
        if hasattr(runtime, 'service_group_controls'):
            if operator_groups.refresh_status(config).get('status') == 'running':
                operator_groups.refresh_status(config, {'status':'queued','updated_at':int(time.time())})
            runtime.service_group_controls(state)
        if hasattr(runtime, "start_upstream_worker"):
            runtime.start_upstream_worker()
            state["upstream_loaded"] = runtime._upstream_thread.is_alive()
        def checkpoint(phase):
            if state.get("phase") != phase:
                state.update(phase=phase, phase_since=time.time())
            state.update(upstream_busy=getattr(runtime, "upstream_busy", None),
                         last_upstream_at=getattr(runtime, "last_upstream_at", None),
                         last_group_at=getattr(runtime, "last_group_at", None))
            write_status(config, **state)

        checkpoint("idle")
        operator_activity = getattr(runtime, "operator_activity", None)
        next_groups = 0
        while not config.stop.exists():
            now = time.monotonic()
            if now >= next_groups and hasattr(runtime, 'service_group_controls'):
                before = state.get('groups_config_reload')
                try:
                    runtime.service_group_controls(state)
                except Exception as exc:
                    state['groups_config_reload'] = {'status':'failed','error':type(exc).__name__}
                next_groups = time.monotonic() + 3
                if state.get('groups_config_reload') != before:
                    checkpoint('idle')
                now = time.monotonic()
            if (state.get("upstream_busy") != getattr(runtime, "upstream_busy", None) or
                    state.get("last_upstream_at") != getattr(runtime, "last_upstream_at", None) or
                    state.get("last_group_at") != getattr(runtime, "last_group_at", None)):
                checkpoint("idle")
            chat_delay = runtime.operator_chat_delay() if hasattr(runtime, "operator_chat_delay") else None
            chat_due = chat_delay is not None and chat_delay <= 0
            if now >= next_poll or chat_due or (operator_activity is not None and operator_activity.is_set()):
                next_poll = now + POLL_SECONDS
                checkpoint("operator")
                try:
                    if hasattr(runtime, "service_operator"):
                        runtime.service_operator(state)
                    else:
                        result = runtime.poll_operator()
                        state["operator_identity_ok"] = bool(result.get("identity_ok"))
                    state.pop("poll_error", None)
                except Exception as exc:
                    state["poll_error"] = type(exc).__name__
                checkpoint("idle")
            if not state["scans_paused"] and not config.stop.exists():
                try:
                    if now >= next_recovery and hasattr(runtime, "telegram_access"):
                        next_recovery = now + RECOVERY_SECONDS
                        checkpoint("history")
                        state["recovery"] = runtime.scan(process=False)
                        state["last_history_at"] = time.time()
                    if now >= next_watch and hasattr(runtime, "telegram_access") and runtime.watcher is None:
                        next_watch = now + WATCH_RETRY_SECONDS
                        checkpoint("watch")
                        try:
                            runtime.start_watch()
                            state["watch_started"] = True
                            state.pop("watch_start_error", None)
                        except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
                            state["watch_started"] = False
                            state["watch_start_error"] = type(exc).__name__
                    delay = runtime.batch_delay()
                    if delay is not None and delay <= 0:
                        checkpoint("screen")
                        state["scan"] = runtime.scan(collect_history=False, review_limit=REVIEW_SLICE)
                        state["last_batch_at"] = time.time()
                        state["review"] = state["scan"]
                        state["review_adapter"] = state["scan"].get("review_adapter", state["review_adapter"])
                        next_review = time.monotonic() + REVIEW_RETRY_SECONDS
                        state.pop("scan_error", None)
                    elif now >= next_review and hasattr(runtime, "review_pending"):
                        next_review = now + REVIEW_RETRY_SECONDS
                        checkpoint("review")
                        result = runtime.review_pending(enqueue_candidates=True, limit=REVIEW_SLICE)
                        state["review"] = result
                        state["review_adapter"] = result["review_adapter"]
                        state.pop("scan_error", None)
                except Exception as exc:
                    state["scan_error"] = type(exc).__name__
                    if getattr(runtime, "watcher", None) is None:
                        state["watch_started"] = False
                        state["watch_start_error"] = str(exc) if isinstance(exc, gotd_collector.TgCliProtocolError) else type(exc).__name__
                finally:
                    if state.get("phase") != "idle":
                        checkpoint("idle")
            if time.monotonic() >= next_health and hasattr(runtime, "monitor_health"):
                next_health = time.monotonic() + POLL_SECONDS
                state["analysis_pipelines"] = {
                    "downstream": runtime._pipeline_enabled("downstream_enabled", default=True),
                    "upstream": runtime._pipeline_enabled("upstream_enabled", default=True)}
                state["upstream_loaded"] = bool(runtime._upstream_thread and runtime._upstream_thread.is_alive())
                if state["analysis_pipelines"]["upstream"]:
                    try:
                        state["upstream"] = runtime.upstream_status()
                        if runtime._upstream_error:
                            state["upstream"]["error"] = runtime._upstream_error
                    except Exception as exc:
                        state["upstream"] = {"error": type(exc).__name__}
                if hasattr(runtime, 'group_history'):
                    state['group_history'] = dict(runtime.group_history)
                    state['watch_started'] = runtime.watcher is not None
                with runtime._watch_status_lock:
                    state["watch_groups"] = dict(runtime.watch_status)
                watcher = getattr(runtime, "watcher", None)
                if state.get("watch_started") is True and watcher is not None:
                    thread = getattr(watcher, "thread", None)
                    state["watch_worker_alive"] = bool(thread and thread.is_alive())
                try:
                    runtime.monitor_health(state)
                    state.pop("health_monitor_error", None)
                except Exception as exc:
                    state["health_monitor_error"] = type(exc).__name__
                checkpoint("idle")
            timeout = min(1.0, max(0.01, next_poll - time.monotonic()))
            if chat_delay is not None:
                timeout = min(timeout, max(0.01, chat_delay))
            if not state["scans_paused"]:
                try:
                    delay = runtime.batch_delay()
                    if delay is not None:
                        timeout = min(timeout, max(0.01, delay))
                except Exception:
                    pass
            runtime.activity.clear()
            runtime.activity.wait(timeout)
        checkpoint("stopping")
    finally:
        if getattr(runtime, "_upstream_thread", None) is not None:
            runtime._upstream_stop.set()
            runtime._upstream_thread.join()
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
    conversation_context_chars = int(settings.get("conversation_context_chars", CONVERSATION_CONTEXT_CHARS))
    if (interval < 1 or interval > SCAN_SECONDS or threshold < 0.50 or threshold >= 1
            or context < 0 or message_limit < 1 or not 100000 <= conversation_context_chars <= 3_000_000):
        ap.error("interval must be in [1,1020], threshold in [0.50,1), context non-negative, conversation context in [100000,3000000]")
    tg_executable, tg_config = resolve_gotd_paths(product_data, settings)
    tg_proxy = str(settings.get("tg_proxy") or "").strip()
    config = Config(data_dir, args.groups.resolve(), args.cdp, args.scroll, interval, threshold,
                    context, target_profile, message_limit, tg_executable, tg_config, tg_proxy,
                    conversation_context_chars)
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
        # 旧版只有模型名，不能沿用主供应商的凭据。升级后先保持主模型可用。
        fallback_endpoint = str(settings.get("model_review_fallback_endpoint") or "").strip()
        fallback_model = str(settings.get("model_review_fallback_model") or "").strip() if fallback_endpoint else ""
        if fallback_model:
            required["MODEL_REVIEW_FALLBACK_API_KEY environment variable"] = os.environ.get("MODEL_REVIEW_FALLBACK_API_KEY")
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
                fallback_model=fallback_model,
                fallback_endpoint=fallback_endpoint,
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
