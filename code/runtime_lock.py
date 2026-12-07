#!/usr/bin/env python3
"""Shared process lock for collector and observer entry points."""
from __future__ import annotations

import contextlib
import os
from pathlib import Path

if os.name != "nt":
    import fcntl

LOCK_PATH = Path(os.environ.get("TELEGRAM_OBSERVER_LOCK", "/tmp/telegram-observer.lock"))


@contextlib.contextmanager
def runtime_lock():
    if os.name == "nt":
        LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(LOCK_PATH, os.O_CREAT | os.O_EXCL | os.O_RDWR)
        except FileExistsError as exc:
            raise RuntimeError(f"another observer run holds {LOCK_PATH}") from exc
        try:
            yield
        finally:
            os.close(fd)
            LOCK_PATH.unlink(missing_ok=True)
        return
    inherited = os.environ.get("TELEGRAM_OBSERVER_LOCK_FD")
    if inherited and inherited.isdigit():
        fd = int(inherited)
        try:
            held_stat = os.fstat(fd)
            path_stat = LOCK_PATH.stat()
            if (held_stat.st_dev, held_stat.st_ino) != (path_stat.st_dev, path_stat.st_ino):
                raise RuntimeError("inherited lock descriptor does not match configured lock path")
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield
            return
        except OSError as exc:
            raise RuntimeError(f"invalid inherited lock descriptor {fd}") from exc
    LOCK_PATH.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(LOCK_PATH, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        os.fchmod(fd, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError(f"another observer run holds {LOCK_PATH}") from exc
        yield
    finally:
        os.close(fd)
