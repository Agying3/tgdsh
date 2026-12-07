#!/usr/bin/env python3
"""Windows user-scoped lifecycle entry for the resident Telethon runtime."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

CODE = Path(__file__).resolve().parent
APP_NAME = "DSHTargetBot"
ROOT = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / APP_NAME
CONFIG = ROOT / "config.json"
DATA = ROOT / "data"
PID = ROOT / "runtime.pid"
STOP = ROOT / "runtime.stop"
LOG = ROOT / "runtime.log"
LOCK = ROOT / "runtime.lock"
DEFAULTS = {
    "root": str(ROOT),
    "interval_seconds": 1020,
    "scan_limit": 200,
    "groups_file": str(CODE / "groups.json"),
    "database": str(DATA / "telegram-observation.sqlite3"),
    "audit_database": str(DATA / "command-entry.sqlite3"),
    "outbox": str(DATA / "private-notify.sqlite3"),
    "state_database": str(DATA / "runtime-state.sqlite3"),
    "session": str(DATA / "telethon"),
    "lock_file": str(ROOT / "runtime.lock"),
    "pid_file": str(ROOT / "runtime.pid"),
    "stop_file": str(ROOT / "runtime.stop"),
}
RUNTIME_SCRIPT = CODE / "telethon_runtime.py"


def ensure_private_dirs() -> None:
    ROOT.mkdir(parents=True, exist_ok=True)
    DATA.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        for path in (ROOT, DATA):
            subprocess.run(["icacls", str(path), "/inheritance:r", "/grant:r",
                            f"{os.environ.get('USERNAME', '')}:(OI)(CI)F"],
                           check=True, capture_output=True, text=True)


def load_config() -> dict:
    if not CONFIG.exists():
        raise FileNotFoundError(f"Configuration missing; run: {sys.executable} {__file__} init")
    config = DEFAULTS | json.loads(CONFIG.read_text(encoding="utf-8"))
    for key in ("interval_seconds", "scan_limit"):
        if not isinstance(config[key], int) or config[key] < 1:
            raise ValueError(f"{key} must be a positive integer")
    return config


def init_config() -> None:
    ensure_private_dirs()
    if CONFIG.exists():
        raise FileExistsError(f"Configuration already exists: {CONFIG}")
    CONFIG.write_text(json.dumps(DEFAULTS, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if os.name == "nt":
        subprocess.run(["icacls", str(CONFIG), "/inheritance:r", "/grant:r",
                        f"{os.environ.get('USERNAME', '')}:F"], check=True, capture_output=True, text=True)
    print(CONFIG)


def process_alive(pid: int | None) -> bool:
    if not pid:
        return False
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
        kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        handle = kernel.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        try:
            code = wintypes.DWORD()
            return bool(kernel.GetExitCodeProcess(handle, ctypes.byref(code)) and code.value == 259)
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except (OSError, ValueError):
        return False


def read_pid() -> int | None:
    try:
        return int(PID.read_text(encoding="ascii").strip())
    except (OSError, ValueError):
        return None


def start() -> int:
    ensure_private_dirs()
    load_config()
    if not RUNTIME_SCRIPT.exists():
        print(f"Resident Telethon runtime is not integrated: {RUNTIME_SCRIPT}", file=sys.stderr)
        return 2
    return subprocess.run([sys.executable, str(RUNTIME_SCRIPT), "start", "--config", str(CONFIG)],
                          cwd=CODE, check=False).returncode


def status() -> int:
    if RUNTIME_SCRIPT.exists():
        return subprocess.run([sys.executable, str(RUNTIME_SCRIPT), "status", "--config", str(CONFIG)],
                              cwd=CODE, check=False).returncode
    pid = read_pid()
    config_exists = CONFIG.exists()
    configured = load_config() if config_exists else DEFAULTS
    result = {"configured": config_exists, "running": process_alive(pid), "pid": pid,
              "resident_runtime_available": False,
              "config": str(CONFIG), "data_dir": str(DATA), "database": configured["database"],
              "session": configured["session"], "log": str(LOG)}
    if LOG.exists():
        result["log_tail"] = LOG.read_text(encoding="utf-8", errors="replace").splitlines()[-8:]
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def stop() -> int:
    if not RUNTIME_SCRIPT.exists():
        print(f"Resident Telethon runtime is not integrated: {RUNTIME_SCRIPT}", file=sys.stderr)
        return 2
    return subprocess.run([sys.executable, str(RUNTIME_SCRIPT), "stop", "--config", str(CONFIG)],
                          cwd=CODE, check=False).returncode


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("init", "start", "stop", "status"))
    command = parser.parse_args().command
    try:
        return {"init": lambda: (init_config() or 0), "start": start, "stop": stop,
                "status": status}[command]()
    except (OSError, ValueError, json.JSONDecodeError, subprocess.CalledProcessError) as exc:
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
