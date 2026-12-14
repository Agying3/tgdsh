"""Local audit log for operator views and notification read receipts."""
import time


def prepare(db):
    db.execute("""CREATE TABLE IF NOT EXISTS panel_user_receipts (
        event_id INTEGER NOT NULL, username TEXT NOT NULL, seen_at INTEGER NOT NULL,
        PRIMARY KEY(event_id, username))""")
    db.execute("""CREATE TABLE IF NOT EXISTS panel_audit (
        id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT NOT NULL, action TEXT NOT NULL,
        resource TEXT NOT NULL DEFAULT '', created INTEGER NOT NULL)""")
    db.execute("CREATE INDEX IF NOT EXISTS panel_audit_recent ON panel_audit(created DESC)")


def record(db, username, action, resource=""):
    prepare(db)
    now = int(time.time())
    # Collapse repeated opens of the same item within a minute.
    db.execute("""INSERT INTO panel_audit(username,action,resource,created)
        SELECT ?,?,?,? WHERE NOT EXISTS (
            SELECT 1 FROM panel_audit WHERE username=? AND action=? AND resource=? AND created>=?)""",
        (username, action, str(resource)[:160], now, username, action, str(resource)[:160], now - 60))


def recent(db, limit=100):
    prepare(db)
    rows = db.execute("SELECT username,action,resource,created FROM panel_audit ORDER BY id DESC LIMIT ?", (limit,))
    return [dict(username=row[0], action=row[1], resource=row[2], time=row[3]) for row in rows]
