"""Admin-only start action for the resident Telegram runtime."""
from __future__ import annotations

import os
import re
import subprocess
import sys
import time
from pathlib import Path

import web_runtime
from telegram_store import strip_credentials

import operator_monitor

_CODE = Path(__file__).resolve().parent
_RUNTIME = _CODE / "web_runtime.py"


def _runtime_environment(settings, product_data):
    """Pass current-user model credentials and the panel data root to the worker."""
    env = os.environ.copy()
    # The panel can use a packaged LocalCache data root that differs from the
    # shell default %LOCALAPPDATA%\DSHTargetBot. Keep worker path validation
    # anchored to the exact private root that owns this panel configuration.
    env["DSHTARGETBOT_HOME"] = str(Path(product_data).resolve())
    names = {"TYPESAFE_API_KEY", str(settings.get("model_review_api_key_env") or "MODEL_REVIEW_API_KEY"), "MODEL_REVIEW_FALLBACK_API_KEY"}
    if os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
                for name in names:
                    # 网页守护进程可能早于密钥更新。每次启动重新读取用户配置。
                    try:
                        value, kind = winreg.QueryValueEx(key, name)
                    except OSError:
                        continue
                    if isinstance(value, str) and value.strip():
                        env[name] = winreg.ExpandEnvironmentStrings(value) if kind == winreg.REG_EXPAND_SZ else value
        except OSError:
            pass
    # Apply web-entered credentials last so a rotated key wins over inherited
    # shell or HKCU values without mutating the panel process itself.
    for name, value in web_runtime.load_runtime_secrets(product_data).items():
        if name in names and value.strip():
            env[name] = value
    return env


def _startup_error(log_path):
    try:
        lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-12:]
    except OSError:
        lines = []
    text = " ".join(line.strip() for line in lines if line.strip())
    if not text:
        return "启动失败，详细信息已写入本机运行日志。"
    # Logs stay in the private LocalAppData directory. Scrub credentials before
    # returning a short diagnostic through the authenticated admin endpoint.
    text = strip_credentials(text)
    text = re.sub(r"(?i)(?:sk-|apikey_|api_key_)[a-z0-9_-]{8,}", "[已隐藏]", text)
    text = re.sub(r"(?i)(bearer\s+)[a-z0-9._~-]+", r"\1[已隐藏]", text)
    return "启动失败：" + text[-700:]


def set_mode(config, mode):
    """Persist the independently controlled analysis lanes for the runtime."""
    if mode not in {"upstream", "downstream", "both"}:
        raise ValueError("运行模式无效")
    import command_entry
    store = command_entry.CommandStore(str(config.audit))
    try:
        values = {"upstream_enabled": mode in {"upstream", "both"},
                  "downstream_enabled": mode in {"downstream", "both"}}
        for key, enabled in values.items():
            store.db.execute("INSERT INTO runtime_control(key,value,updated_at) VALUES(?,?,CURRENT_TIMESTAMP) "
                             "ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=CURRENT_TIMESTAMP",
                             (key, "1" if enabled else "0"))
        store.db.commit()
    finally:
        store.close()
    return values


def current_mode(config, fallback=None):
    import command_entry
    store = command_entry.CommandStore(str(config.audit))
    try:
        values = {}
        for lane, key in (("upstream", "upstream_enabled"), ("downstream", "downstream_enabled")):
            row = store.db.execute("SELECT value FROM runtime_control WHERE key=?", (key,)).fetchone()
            values[lane] = (str(row[0]).casefold() in {"1", "true", "yes", "on"} if row
                            else bool((fallback or {}).get(lane, True)))
        return values
    finally:
        store.close()


def stop(config):
    """Request graceful shutdown; the runtime drains its current unit of work."""
    running = bool(operator_monitor.snapshot(config).get("running"))
    if running:
        config.stop.parent.mkdir(parents=True, exist_ok=True)
        config.stop.touch()
    return 202 if running else 200, {"stopping": running,
                                      "message": "已请求机器人停止，正在结束当前任务。" if running else "机器人当前未运行。"}


def start(config, *, mode=None, popen=subprocess.Popen, wait=time.sleep):
    """Request one detached local runtime start; the runtime lock remains authoritative."""
    # @ADR-0007 Keep the Telegram worker separate from the public web process; only
    # an authenticated administrator can request a local child process start.
    if mode is not None:
        set_mode(config, mode)
    if operator_monitor.snapshot(config).get("running"):
        return 200, {"started": False, "message": "机器人已经在运行，筛选方向已保存。"}
    if not config.groups.is_file() or not _RUNTIME.is_file():
        raise RuntimeError("机器人运行配置不完整")

    # Derive the product root from the actual groups file. Packaged Codex installs
    # redirect LocalAppData, so relying on the shell's default root breaks gotd lookup.
    product_root = config.groups.resolve().parent.parent
    settings = web_runtime.load_runtime_settings(product_root, config.groups)
    tg_executable, tg_config = web_runtime.resolve_gotd_paths(product_root, settings)
    if not tg_executable.is_file():
        raise RuntimeError("gotd 登录程序不存在：请检查本机客户端文件。")
    if not tg_config.is_file():
        raise RuntimeError("gotd 登录配置不存在：请检查本机 gotd-cli 配置文件。")
    settings["tg_executable"] = str(tg_executable)
    settings.setdefault("tg_config", str(tg_config))
    command = [sys.executable, str(_RUNTIME), "run", "--data-dir", str(config.data),
               "--groups", str(config.groups), "--cdp", config.cdp]
    log_path = config.data / "web-runtime-startup.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    options = {"cwd": str(_CODE), "stdin": subprocess.DEVNULL,
               "close_fds": True, "env": _runtime_environment(settings, product_root)}
    if os.name == "nt":
        options["creationflags"] = (getattr(subprocess, "DETACHED_PROCESS", 0x00000008) |
                                    getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200) |
                                    getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))
    else:
        options["start_new_session"] = True
    with log_path.open("w", encoding="utf-8", errors="replace") as log:
        options.update(stdout=log, stderr=subprocess.STDOUT)
        process = popen(command, **options)
    # Let the panel return immediately. The worker heartbeat is authoritative.
    wait(0.15)
    if process.poll() is not None:
        raise RuntimeError(_startup_error(log_path))
    return 202, {"started": True, "message": "启动请求已发送，正在连接 Telegram 并加载筛选任务。"}
