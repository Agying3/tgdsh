"""Admin-only start action for the resident Telegram runtime."""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import operator_monitor

_CODE = Path(__file__).resolve().parent
_RUNTIME = _CODE / "web_runtime.py"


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
    options = {"cwd": str(_CODE), "stdin": subprocess.DEVNULL,
               "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL,
               "close_fds": True}
    if os.name == "nt":
        options["creationflags"] = (getattr(subprocess, "DETACHED_PROCESS", 0x00000008) |
                                    getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200) |
                                    getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))
    else:
        options["start_new_session"] = True
    process = popen(command, **options)
    wait(0.5)
    if process.poll() is not None:
        raise RuntimeError("机器人进程启动后立即退出")
    return 202, {"started": True, "message": "启动请求已发送，正在连接 Telegram 并加载筛选任务。"}
