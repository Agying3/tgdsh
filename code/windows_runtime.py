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
    "log_file": str(LOG),
}
RUNTIME_SCRIPT = CODE / "telethon_runtime.py"
PRIVATE_PATH_KEYS = ("database", "audit_database", "outbox", "state_database", "session",
                     "lock_file", "pid_file", "stop_file", "log_file")


def windows_user() -> str:
    username = os.environ.get("USERNAME", "").strip()
    if username:
        return username
    return subprocess.run(["whoami"], check=True, capture_output=True, text=True).stdout.strip()


def ensure_private_dirs() -> None:
    ROOT.mkdir(parents=True, exist_ok=True)
    DATA.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        for path in (ROOT, DATA):
            subprocess.run(["icacls", str(path), "/inheritance:r", "/grant:r",
                            f"{windows_user()}:(OI)(CI)F"],
                           check=True, capture_output=True, text=True)


def load_config() -> dict:
    if not CONFIG.exists():
        raise FileNotFoundError(f"Configuration missing; run: {sys.executable} {__file__} init")
    config = DEFAULTS | json.loads(CONFIG.read_text(encoding="utf-8"))
    for key in ("interval_seconds", "scan_limit"):
        if not isinstance(config[key], int) or config[key] < 1:
            raise ValueError(f"{key} must be a positive integer")
    root = Path(config["root"]).resolve()
    if root != ROOT.resolve():
        raise ValueError(f"root must remain the user-private directory: {ROOT}")
    for key in PRIVATE_PATH_KEYS:
        path = Path(config[key]).resolve()
        if not path.is_relative_to(root):
            raise ValueError(f"{key} must remain under the user-private directory: {root}")
    return config


def init_config() -> None:
    ensure_private_dirs()
    if CONFIG.exists():
        raise FileExistsError(f"Configuration already exists: {CONFIG}")
    CONFIG.write_text(json.dumps(DEFAULTS, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if os.name == "nt":
        subprocess.run(["icacls", str(CONFIG), "/inheritance:r", "/grant:r",
                        f"{windows_user()}:F"], check=True, capture_output=True, text=True)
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


def telegram_credentials() -> tuple[int, str] | None:
    api_id = os.environ.get("TELEGRAM_API_ID", "").strip()
    api_hash = os.environ.get("TELEGRAM_API_HASH", "").strip()
    if not api_id or not api_hash:
        print("TELEGRAM_API_ID and TELEGRAM_API_HASH are required in the current process environment.",
              file=sys.stderr)
        return None
    try:
        return int(api_id), api_hash
    except ValueError:
        print("TELEGRAM_API_ID must be an integer.", file=sys.stderr)
        return None


def start() -> int:
    ensure_private_dirs()
    load_config()
    if not RUNTIME_SCRIPT.exists():
        print(f"Resident Telethon runtime is not integrated: {RUNTIME_SCRIPT}", file=sys.stderr)
        return 2
    if telegram_credentials() is None:
        return 2
    return subprocess.run([sys.executable, str(RUNTIME_SCRIPT), "start", "--config", str(CONFIG)],
                          cwd=CODE, check=False).returncode


def status() -> int:
    if not CONFIG.exists():
        print(json.dumps({"configured": False, "running": False, "config": str(CONFIG),
                          "data_dir": str(DATA),
                          "message": "未初始化；请先运行 windows_runtime.py init"},
                         ensure_ascii=False, indent=2))
        return 0
    load_config()
    if RUNTIME_SCRIPT.exists():
        return subprocess.run([sys.executable, str(RUNTIME_SCRIPT), "status", "--config", str(CONFIG)],
                              cwd=CODE, check=False).returncode
    pid = read_pid()
    config_exists = CONFIG.exists()
    configured = load_config() if config_exists else DEFAULTS
    result = {"configured": config_exists, "running": process_alive(pid), "pid": pid,
              "resident_runtime_available": False,
              "config": str(CONFIG), "data_dir": str(DATA), "database": configured["database"],
              "session": configured["session"], "log": configured["log_file"]}
    log_path = Path(configured["log_file"])
    if log_path.exists():
        result["log_tail"] = log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-8:]
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def stop() -> int:
    if not CONFIG.exists():
        print(f"Configuration missing; run {Path(__file__).name} init first.", file=sys.stderr)
        return 2
    if not RUNTIME_SCRIPT.exists():
        print(f"Resident Telethon runtime is not integrated: {RUNTIME_SCRIPT}", file=sys.stderr)
        return 2
    return subprocess.run([sys.executable, str(RUNTIME_SCRIPT), "stop", "--config", str(CONFIG)],
                          cwd=CODE, check=False).returncode


def login() -> int:
    """Run one foreground Telethon login; Telegram prompts for code/password locally."""
    config = load_config()
    ensure_private_dirs()
    credentials = telegram_credentials()
    if credentials is None:
        return 2
    api_id_int, api_hash = credentials
    try:
        from telethon import TelegramClient
    except ImportError:
        print("Telethon missing. Install with: py -3 -m pip install -r requirements.txt", file=sys.stderr)
        return 2
    proxy = None
    proxy_url = os.environ.get("TELEGRAM_PROXY", "").strip()
    if proxy_url:
        try:
            from telethon_collector import parse_proxy
            proxy = parse_proxy(proxy_url)
        except (ImportError, ValueError) as exc:
            print(f"TELEGRAM_PROXY configuration error: {exc}", file=sys.stderr)
            return 2
    session = Path(config["session"])
    session.parent.mkdir(parents=True, exist_ok=True)
    client = TelegramClient(str(session), api_id_int, api_hash, proxy=proxy)
    try:
        print("首次登录将在此终端交互输入手机号、验证码和二步验证密码；密码不会写入配置。")
        client.start()
        print(f"Telegram session ready: {session}")
        return 0
    except Exception as exc:
        print(f"Telegram login failed: {type(exc).__name__}", file=sys.stderr)
        return 2
    finally:
        disconnect = getattr(client, "disconnect", None)
        if disconnect:
            try:
                disconnect()
            except Exception:
                pass


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("init", "login", "start", "stop", "status"))
    command = parser.parse_args().command
    try:
        return {"init": lambda: (init_config() or 0), "login": login, "start": start, "stop": stop,
                "status": status}[command]()
    except (OSError, ValueError, json.JSONDecodeError, subprocess.CalledProcessError) as exc:
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
