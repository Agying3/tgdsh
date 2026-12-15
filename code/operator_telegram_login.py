"""One short-lived gotd login for the administrator who requested it."""
import os
import subprocess
import threading
import time
from pathlib import Path

import operator_monitor
import web_runtime

_WINDOW = 120
_FLAGS = getattr(subprocess, 'CREATE_NO_WINDOW', 0)


def command(config):
    root = config.groups.resolve().parent.parent
    settings = web_runtime.load_runtime_settings(root, config.groups)
    directory = root / 'gotd-cli'
    exe = Path(settings.get('tg_executable') or directory / 'tg.exe').resolve()
    cfg = Path(settings.get('tg_config') or directory / 'gotd.cli.yaml').resolve()
    if not exe.is_file() or not cfg.is_file():
        raise RuntimeError('找不到本机 Telegram 客户端或登录配置。')
    proxy = str(settings.get('tg_proxy') or '').strip()
    return [str(exe), '--config', str(cfg)] + (['--proxy', proxy] if proxy else [])


def authorized(argv):
    try:
        result = subprocess.run([*argv, 'whoami'], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.PIPE, timeout=10, creationflags=_FLAGS)
    except (OSError, subprocess.SubprocessError):
        raise RuntimeError('无法连接 Telegram，请检查本机网络和代理后重试。') from None
    if not result.returncode:
        return True
    if any(part in result.stderr.lower() for part in (b'not authorized', b'auth_key_unregistered',
            b'auth_key_duplicated', b'session_revoked', b'not logged in')):
        return False
    raise RuntimeError('无法核实 Telegram 登录，请检查本机网络和代理后重试。')


def pixels(lines):
    # gotd prints white half-blocks on a dark terminal. Only transport a complete
    # square, never the fallback login URL or other stderr text (ADR-0007).
    rows = []
    for raw in lines:
        line = raw.rstrip('\r\n')
        if not (29 <= len(line) <= 185 and len(line) % 4 == 1 and set(line) <= set(' ▀▄█')):
            rows = []
            continue
        if rows and len(line) != len(rows[0]):
            rows = []
        if not rows and line != '█' * len(line):
            continue
        for white in ('▀█', '▄█'):
            rows.append(''.join('0' if char in white else '1' for char in line))
        if len(rows) > len(line):
            if rows[-2] == '0' * len(line) and any('1' in row for row in rows[:-1]):
                yield rows[:-1]
            rows = []


class TelegramLogin:
    def __init__(self, config):
        self.config = config
        self.lock = threading.RLock()
        self.owner = self.process = self.matrix = None
        self.state = 'idle'
        self.message = ''
        self.deadline = 0
        self.frame_time = 0

    def _available(self):
        if self.process is not None:
            raise RuntimeError('已有管理员正在扫码，请先完成或取消登录。')

    def start(self, launch, **options):
        # A second gotd connection during watch can invalidate the live session.
        with self.lock:
            self._available()
            if not operator_monitor.snapshot(self.config)['running'] and not authorized(command(self.config)):
                return 200, {'loginRequired': True, 'started': False}
            return launch(self.config, **options)

    def begin(self, owner):
        with self.lock:
            if self.process is not None and self.owner == owner:
                return self.status(owner)
            self._available()
            if operator_monitor.snapshot(self.config)['running']:
                raise RuntimeError('请先停止机器人，再连接 Telegram。')
            argv = command(self.config)
            if authorized(argv):
                return {'state': 'ready'}
            try:
                proc = subprocess.Popen([*argv, 'login'], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                        stderr=subprocess.PIPE, text=True, encoding='utf-8', errors='replace',
                                        creationflags=_FLAGS, env={k:v for k,v in os.environ.items() if k.upper() != 'TG_PASSWORD'})
            except OSError:
                raise RuntimeError('无法打开本机 Telegram 登录程序。') from None
            self.process, self.owner = proc, owner
            self.state, self.matrix, self.message = 'connecting', None, ''
            self.deadline = time.monotonic() + _WINDOW
            timer = threading.Timer(_WINDOW, self._expire, (proc,))
            timer.daemon = True
            timer.start()
            threading.Thread(target=self._read, args=(argv, proc, timer), daemon=True).start()
            return self.status(owner)

    def _read(self, argv, proc, timer):
        try:
            with proc.stderr as stream:
                for frame in pixels(stream):
                    with self.lock:
                        if self.process is not proc:
                            return
                        self.matrix, self.state, self.frame_time = frame, 'scan', time.monotonic()
            result = proc.wait()
            with self.lock:
                if self.process is not proc:
                    return
                self.matrix, self.state = None, 'verifying'
            ok = result == 0 and authorized(argv)
            with self.lock:
                if self.process is not proc:
                    return
                self._finish('ready' if ok else 'error', '' if ok else '登录未完成。若已开启两步验证，请在本机登录后重试。')
        except (RuntimeError, OSError, subprocess.SubprocessError):
            with self.lock:
                if self.process is proc:
                    self._finish('error', '登录状态未能确认，请重新连接。')
        finally:
            timer.cancel()

    def _finish(self, state, message=''):
        if self.process is not None and self.process.poll() is None:
            self.process.kill()
            self.process.wait(timeout=3)
        self.process = self.matrix = None
        self.state, self.message = state, message

    def _expire(self, proc):
        with self.lock:
            if self.process is proc:
                self._finish('expired', '二维码已过期，请重新获取。')

    def cancel(self, owner):
        with self.lock:
            if self.owner == owner:
                self._finish('idle')
                self.owner = None
            return {'state': 'idle'}

    def status(self, owner):
        with self.lock:
            if self.owner != owner:
                return {'state': 'idle'}
            result = {'state': self.state, 'message': self.message}
            if self.process is not None:
                result['remaining'] = max(0, int(self.deadline - time.monotonic()))
            if self.matrix is not None:
                if time.monotonic() - self.frame_time < 30:
                    result['matrix'] = self.matrix
                else:
                    result['state'] = 'connecting'
            return result
