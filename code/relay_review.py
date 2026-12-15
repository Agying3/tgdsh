"""Persistent, explainable classification for known upstream relay identities."""
import re
import sqlite3
import unicodedata
from contextlib import closing
from pathlib import Path


ALIASES = ("港澳台盗刷官key", "亿鸿发", "芒星广告代发")
ALIAS_KEYS = {"".join(char for char in unicodedata.normalize("NFKC", value).casefold() if char.isalnum()) for value in ALIASES}
ACTIVE_STATUSES = ("candidate", "confirmed")

SCHEMA = """
CREATE TABLE IF NOT EXISTS operator_relay_review (
 sender_peer TEXT PRIMARY KEY,
 status TEXT NOT NULL CHECK(status IN ('candidate','confirmed','cleared','inactive')),
 matched_value TEXT NOT NULL DEFAULT '',
 reason TEXT NOT NULL DEFAULT '',
 reviewed_by TEXT NOT NULL DEFAULT '',
 updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
"""


def _identity_text(value):
    normalized = unicodedata.normalize("NFKC", str(value or "")).casefold()
    return "".join(char for char in normalized if char.isalnum())


def identity_match(name, username=""):
    """Return the matched alias and source field, using whole normalized identities."""
    for field, value in (("昵称", name), ("用户名", username)):
        identity = re.sub(r"^\d+|\d+$", "", _identity_text(value))
        if identity in ALIAS_KEYS:
            return {"alias": identity, "field": field, "value": str(value or "")}
    return None


def ensure(db):
    db.executescript(SCHEMA)


def review(db, sender_peer, name="", username=""):
    """Refresh an automatic candidate while preserving explicit operator decisions."""
    peer = str(sender_peer or "")
    if not peer:
        return {"status": "inactive", "reason": "缺少稳定 Telegram 账号 ID", "matched_value": ""}
    ensure(db)
    cursor = db.execute("SELECT * FROM operator_relay_review WHERE sender_peer=?", (peer,))
    values = cursor.fetchone()
    row = dict(zip((column[0] for column in cursor.description), values)) if values else None
    if row and row["status"] in ("confirmed", "cleared"):
        return dict(row)

    match = identity_match(name, username)
    if match:
        reason = f"{match['field']}与已知代发标识“{match['alias']}”完全匹配"
        if not row or row["status"] != "candidate" or row["matched_value"] != match["value"] or row["reason"] != reason:
            db.execute("""INSERT INTO operator_relay_review(sender_peer,status,matched_value,reason)
                VALUES(?,'candidate',?,?) ON CONFLICT(sender_peer) DO UPDATE SET
                status='candidate',matched_value=excluded.matched_value,reason=excluded.reason,
                reviewed_by='',updated_at=CURRENT_TIMESTAMP""", (peer, match["value"], reason))
        return {"sender_peer": peer, "status": "candidate", "matched_value": match["value"], "reason": reason}

    if row and row["status"] == "candidate":
        reason = "当前昵称和用户名均不再匹配已知代发标识"
        db.execute("""UPDATE operator_relay_review SET status='inactive',matched_value='',reason=?,
            reviewed_by='',updated_at=CURRENT_TIMESTAMP WHERE sender_peer=? AND status='candidate'""",
                   (reason, peer))
        return {"sender_peer": peer, "status": "inactive", "matched_value": "", "reason": reason}
    return dict(row) if row else {"sender_peer": peer, "status": "inactive", "matched_value": "", "reason": ""}


def set_review(db, sender_peer, status, *, reviewer, reason=""):
    """Persist an operator decision. `cleared` explicitly overrides a name match."""
    if status not in ("confirmed", "cleared"):
        raise ValueError("status must be confirmed or cleared")
    peer = str(sender_peer or "").strip()
    reviewer = str(reviewer or "").strip()
    if not peer or not reviewer:
        raise ValueError("sender_peer and reviewer are required")
    ensure(db)
    db.execute("""INSERT INTO operator_relay_review(sender_peer,status,reason,reviewed_by)
        VALUES(?,?,?,?) ON CONFLICT(sender_peer) DO UPDATE SET status=excluded.status,
        reason=excluded.reason,reviewed_by=excluded.reviewed_by,updated_at=CURRENT_TIMESTAMP""",
        (peer, status, str(reason).strip()[:500], reviewer[:100]))


def is_hidden(db, sender_peer, name="", username=""):
    state = review(db, sender_peer, name, username)
    return state["status"] in ACTIVE_STATUSES


def refresh_profiles(db):
    """Refresh automatic classifications across all retained upstream profiles."""
    ensure(db)
    for peer, name, username in db.execute("""SELECT p.sender_peer,p.display_name,coalesce(n.username,'')
        FROM upstream_profiles p LEFT JOIN telegram_sender_names n USING(sender_peer)""").fetchall():
        review(db, peer, name, username)
    db.commit()


def hidden_peers(db):
    refresh_profiles(db)
    return {row[0] for row in db.execute(
        "SELECT sender_peer FROM operator_relay_review WHERE status IN ('candidate','confirmed')")}


def upstream_outbox_peer(message_id):
    match = re.fullmatch(r"upstream:([^:]+):[A-Za-z0-9]+(?::part:\d+)?", str(message_id or ""))
    return match[1] if match else ""


def suppress_pending_outbox(database, outbox):
    """Fail pending upstream cards for currently hidden identities before delivery."""
    if not Path(database).is_file() or not Path(outbox).is_file():
        return 0
    with closing(sqlite3.connect(database, timeout=10)) as source, \
            closing(sqlite3.connect(outbox, timeout=10)) as queue:
        source.row_factory = sqlite3.Row
        if not source.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='upstream_profiles'").fetchone():
            return 0
        if not queue.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='private_notification_outbox'").fetchone():
            return 0
        refresh_profiles(source)
        rows = queue.execute("""SELECT message_id FROM private_notification_outbox
            WHERE group_peer='__upstream__' AND status='pending'""").fetchall()
        hidden = []
        for (message_id,) in rows:
            peer = upstream_outbox_peer(message_id)
            if not peer:
                continue
            profile = source.execute("""SELECT p.display_name,coalesce(n.username,'')
                FROM upstream_profiles p LEFT JOIN telegram_sender_names n USING(sender_peer)
                WHERE p.sender_peer=?""", (peer,)).fetchone()
            if profile and is_hidden(source, peer, profile[0], profile[1]):
                hidden.append(message_id)
        with queue:
            for message_id in hidden:
                queue.execute("""UPDATE private_notification_outbox SET status='failed',
                    last_error='relay_candidate_hidden',updated_at=CURRENT_TIMESTAMP
                    WHERE group_peer='__upstream__' AND message_id=? AND status='pending'""", (message_id,))
        return len(hidden)
