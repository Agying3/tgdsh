"""Local operator accounts for the web panel; only salted password hashes are stored."""
import argparse
import getpass
import hashlib
import hmac
import json
import os
import secrets
import tempfile
from pathlib import Path

ITERATIONS = 600_000
ROLES = {"admin", "readonly"}


def _derive(password, salt, iterations=ITERATIONS):
    if not isinstance(password, str) or not password or len(password) > 1024:
        raise ValueError("invalid password")
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)


def password_record(password, iterations=ITERATIONS):
    salt = secrets.token_bytes(16)
    return {"salt": salt.hex(), "iterations": iterations,
            "password_hash": _derive(password, salt, iterations).hex()}


def write_users(path, users):
    """Atomically create the private account file without storing cleartext passwords."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"version": 1, "users": {}}
    for username, (role, password) in users.items():
        if not isinstance(username, str) or not username or len(username) > 64:
            raise ValueError("invalid username")
        if role not in ROLES:
            raise ValueError("invalid role")
        payload["users"][username] = {"role": role, **password_record(password)}
    fd, temp = tempfile.mkstemp(prefix="users-", suffix=".tmp", dir=path.parent)
    try:
        try:
            os.chmod(temp, 0o600)
        except OSError:
            pass
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False, separators=(",", ":"))
            stream.flush()
            os.fsync(stream.fileno())
        if path.exists():
            raise FileExistsError(path)
        os.replace(temp, path)
        try:
            path.chmod(0o600)
        except OSError:
            pass
    finally:
        try:
            os.unlink(temp)
        except FileNotFoundError:
            pass


class UserStore:
    def __init__(self, users):
        self.users = users

    @classmethod
    def load(cls, path):
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("users"), dict):
            raise ValueError("invalid operator account file")
        users = {}
        for username, item in data["users"].items():
            if (not isinstance(username, str) or not isinstance(item, dict)
                    or item.get("role") not in ROLES):
                raise ValueError("invalid operator account")
            try:
                salt = bytes.fromhex(item["salt"])
                expected = bytes.fromhex(item["password_hash"])
                rounds = item["iterations"]
            except (KeyError, TypeError, ValueError) as exc:
                raise ValueError("invalid operator account") from exc
            if len(salt) != 16 or len(expected) != 32 or type(rounds) is not int or not 100_000 <= rounds <= 2_000_000:
                raise ValueError("invalid operator account")
            users[username] = {"role": item["role"], "salt": salt, "expected": expected, "iterations": rounds}
        if not users:
            raise ValueError("operator account file has no users")
        return cls(users)

    def verify(self, username, password):
        if not isinstance(username, str) or not isinstance(password, str):
            username, password = "", ""
        user = self.users.get(username)
        # Always perform one PBKDF2 operation so unknown names do not have a cheap timing path.
        if user is None:
            salt, rounds, expected = b"\0" * 16, ITERATIONS, b"\0" * 32
        else:
            salt, rounds, expected = user["salt"], user["iterations"], user["expected"]
        valid = 0 < len(password) <= 1024
        actual = _derive(password if valid else 'invalid', salt, rounds)
        if not hmac.compare_digest(actual, expected) or user is None or not valid:
            return None
        return {"username": username, "role": user["role"]}


def initialize(path):
    path = Path(path)
    if path.exists():
        raise FileExistsError(path)
    print("为 root 和 admin 设置管理员密码（两者可使用相同密码）。")
    admin = getpass.getpass("管理员密码: ")
    confirm = getpass.getpass("再次输入管理员密码: ")
    if not hmac.compare_digest(admin.encode(), confirm.encode()):
        raise ValueError("管理员密码不一致")
    print("为 i 设置只读密码。")
    readonly = getpass.getpass("只读密码: ")
    confirm = getpass.getpass("再次输入只读密码: ")
    if not hmac.compare_digest(readonly.encode(), confirm.encode()):
        raise ValueError("只读密码不一致")
    write_users(path, {"root": ("admin", admin), "admin": ("admin", admin), "i": ("readonly", readonly)})
    print(f"账号配置已安全写入: {path}")


def main():
    parser = argparse.ArgumentParser(description="初始化 tgdsh 网页面板账号")
    parser.add_argument("--init", required=True, type=Path, help="本机私有 users.json 路径")
    args = parser.parse_args()
    initialize(args.init)


if __name__ == "__main__":
    main()
