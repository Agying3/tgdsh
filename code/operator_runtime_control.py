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
    names = {"TYPESAFE_API_KEY", str(settings.get("model_review_api_key_env") or "MODEL_REVIEW_API_KEY")}
    if os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
                for index in range(winreg.QueryInfoKey(key)[1]):
                    name, value, _kind = winreg.EnumValue(key, index)
                    if name in names and name not in env and isinstance(value, str):
                        env[name] = winreg.ExpandEnvironmentStrings(value)
        except OSError:
            pass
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


def start(config, *, popen=subprocess.Popen, wait=time.sleep):
    """Request one detached local runtime start; the runtime lock remains authoritative."""
    # @ADR-0007 Keep the Telegram worker separate from the public web process; only
    # an authenticated administrator can request a local child process start.
    if operator_monitor.snapshot(config).get("running"):
        return 200, {"started": False, "message": "机器人已经在运行。"}
    if not config.groups.is_file() or not _RUNTIME.is_file():
        raise RuntimeError("机器人运行配置不完整")

    command = [sys.executable, str(_RUNTIME), "run", "--data-dir", str(config.data),
               "--groups", str(config.groups), "--cdp", config.cdp]
    settings = web_runtime.load_runtime_settings(config.data, config.groups)
    log_path = config.data / "web-runtime-startup.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    options = {"cwd": str(_CODE), "stdin": subprocess.DEVNULL,
               "close_fds": True, "env": _runtime_environment(settings, config.data.parent)}
    if os.name == "nt":
        options["creationflags"] = (getattr(subprocess, "DETACHED_PROCESS", 0x00000008) |
                                    getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200) |
                                    getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))
    else:
        options["start_new_session"] = True
    with log_path.open("w", encoding="utf-8", errors="replace") as log:
        options.update(stdout=log, stderr=subprocess.STDOUT)
        process = popen(command, **options)
    wait(2)
    if process.poll() is not None:
        raise RuntimeError(_startup_error(log_path))
    return 202, {"started": True, "message": "启动请求已发送，正在连接 Telegram 并加载筛选任务。"}
