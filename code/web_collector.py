#!/usr/bin/env python3
"""Read-only Telegram Web collector.

Reads public group messages from an already-logged-in Telegram Web session
running in Chromium with a DevTools endpoint, and emits the same JSONL item
shape that telethon_collector.py produces, so observer.py can consume it.

Read-only: it only opens groups, scrolls and reads the DOM. It never opens a
private chat, never types into a message box and never sends anything.
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import sqlite3
import sys
import urllib.request
from pathlib import Path

import websockets

from telegram_store import TelegramStore

DEFAULT_CDP = "http://127.0.0.1:9333"
MAX_GROUPS = 15
MAX_PER_GROUP = 40
MAX_TOTAL = 300
EXTRACT = r"""JSON.stringify((() => {
  const head = (document.querySelector('.chat-info .peer-title, .chat-info')?.innerText || '')
    .replace(/\s+/g, ' ').trim().slice(0, 160);
  const bubbles = [...document.querySelectorAll('.bubble[data-mid]')];
  const seen = new Set();
  const out = [];
  for (const b of bubbles) {
    const mid = b.getAttribute('data-mid');
    if (!mid || seen.has(mid)) continue;
    seen.add(mid);
    const nameEl = b.querySelector('.colored-name[data-peer-id], .peer-title[data-peer-id]');
    const timeEl = b.querySelector('.time-inner');
    const textEl = b.querySelector('.message, .text-content');
    out.push({
      mid,
      peer: b.getAttribute('data-peer-id'),
      ts: Number(b.getAttribute('data-timestamp') || 0),
      sender_peer: String(nameEl?.getAttribute('data-peer-id') || ''),
      sender: (nameEl?.innerText || '').trim().slice(0, 80),
      when: timeEl?.getAttribute('title') || '',
      text: (textEl?.innerText || '').replace(/\s+\n/g, '\n').trim().slice(0, 1200)
    });
  }
  return {header: head, messages: out};
})())"""


def norm_peer(value) -> str:
    """4339727576 / -4339727576 / -1004339727576 are the same group."""
    s = str(value or "").strip().lstrip("-")
    if s.startswith("100") and len(s) > 10:
        s = s[3:]
    return s.lstrip("0") or s


def peer_matches(a, b) -> bool:
    return bool(norm_peer(a)) and norm_peer(a) == norm_peer(b)


class Browser:
    def __init__(self, cdp: str) -> None:
        self.cdp = cdp.rstrip("/")
        self.ws = None
        self.seq = 0

    async def __aenter__(self):
        pages = json.load(urllib.request.urlopen(f"{self.cdp}/json/list", timeout=10))
        page = next(p for p in pages if p.get("type") == "page" and "web.telegram.org" in p.get("url", ""))
        self.ws = await websockets.connect(page["webSocketDebuggerUrl"], origin=None, max_size=40_000_000)
        # The app window can be tiny; a narrow viewport hides the chat list off-screen
        # and makes click coordinates land outside it.
        await self.call("Emulation.setDeviceMetricsOverride", {"width": 1400, "height": 900, "deviceScaleFactor": 1, "mobile": False})
        return self

    async def __aexit__(self, *exc):
        if self.ws:
            await self.ws.close()

    async def call(self, method: str, params: dict | None = None):
        self.seq += 1
        ident = self.seq
        await self.ws.send(json.dumps({"id": ident, "method": method, "params": params or {}}))
        while True:
            msg = json.loads(await self.ws.recv())
            if msg.get("id") == ident:
                if "error" in msg:
                    raise RuntimeError(f"{method}: {msg['error']}")
                return msg.get("result", {})

    async def js(self, expr: str):
        res = await self.call("Runtime.evaluate", {"expression": expr, "returnByValue": True, "awaitPromise": True})
        return res.get("result", {}).get("value")

    async def open_group(self, needle: str, expected_peer: str) -> tuple[bool, str]:
        """Open one chat and verify it is the intended peer.

        Reason vocabulary: peer_mismatch (opened something else), row_not_found
        (no row/nothing clickable), not_group_or_private (opened a private chat or bot).
        """
        peer = str(expected_peer)
        opened = await self._open_via_folder(peer)
        if not opened:
            opened = await self._open_via_search(needle)
        if not opened:
            return False, "row_not_found"
        state = json.loads(await self.js(EXTRACT))
        header = state.get("header") or ""
        peers = {str(m.get("peer")) for m in state.get("messages") or [] if m.get("peer")}
        if not any(peer_matches(p, peer) for p in peers):
            seen = [p for p in peers if p][:3]
            if seen and not any(str(p).startswith("-") for p in peers):
                return False, f"not_group_or_private header={header[:50]!r} peers={seen}"
            return False, f"peer_mismatch header={header[:60]!r} peers={seen}"
        return True, header

    async def _click_folder(self, name: str = "groups") -> bool:
        hit = await self.js(
            "(function(){var want=%s.replace(/\\s+/g,'').toLowerCase();"
            "var els=[].slice.call(document.querySelectorAll('.sidebar-left a, .sidebar-left button, .folders-tab, .folder-tab'));"
            "var cand=els.filter(function(e){return (e.innerText||'').replace(/\\s+/g,'').toLowerCase()===want;});"
            "if(!cand.length) cand=els.filter(function(e){var t=(e.innerText||'').replace(/\\s+/g,'').toLowerCase();"
            "return t.indexOf(want)===0 && t.length<12;});"
            "if(!cand.length) return null; var r=cand[0].getBoundingClientRect();"
            "return {x:Math.round(r.x+r.width/2), y:Math.round(r.y+r.height/2)};})()" % json.dumps(name))
        if not hit:
            return False
        for kind in ("mousePressed", "mouseReleased"):
            await self.call("Input.dispatchMouseEvent",
                            {"type": kind, "x": hit["x"], "y": hit["y"], "button": "left", "clickCount": 1})
            await asyncio.sleep(0.05)
        await asyncio.sleep(2.0)
        return True

    async def _open_via_folder(self, peer: str) -> bool:
        if not await self._click_folder():
            return False
        for _ in range(3):
            points = await self.js(
                "(function(){var want=%s;var norm=function(v){v=String(v||'').replace(/^-/,'');"
                "if(v.indexOf('100')===0&&v.length>10)v=v.slice(3);return v.replace(/^0+/,'');};"
                "var rows=[].slice.call(document.querySelectorAll('a.rp, .chatlist-chat'));"
                "var hits=rows.filter(function(r){var p=r.getAttribute('data-peer-id');"
                "if(!p){var n=r.querySelector('[data-peer-id]');p=n?n.getAttribute('data-peer-id'):null;}"
                "return norm(p)===want;});"
                "if(!hits.length) return null;"
                "return hits.slice(0,3).map(function(r){var b=r.getBoundingClientRect();"
                "return {x:Math.round(b.x+b.width/2),y:Math.round(b.y+b.height/2)};});})()" % json.dumps(norm_peer(peer)))
            if not points:
                return False
            for pt in points:
                for kind in ("mousePressed", "mouseReleased"):
                    await self.call("Input.dispatchMouseEvent",
                                    {"type": kind, "x": pt["x"], "y": pt["y"], "button": "left", "clickCount": 1})
                    await asyncio.sleep(0.05)
                await asyncio.sleep(2.5)
                state = json.loads(await self.js(EXTRACT))
                if any(peer_matches(m.get("peer"), peer) for m in state.get("messages") or []):
                    return True
                await asyncio.sleep(0.5)
        return True

    async def _open_via_search(self, needle: str) -> bool:
        await self.js(
            "(() => {const i = document.querySelector('.input-search-input');"
            " if (i) { i.focus(); i.value = ''; i.dispatchEvent(new Event('input', {bubbles: true})); } return 1;})()"
        )
        await self.call("Input.insertText", {"text": needle})
        await asyncio.sleep(2.0)
        box = await self.js(
            "(() => { const needle = %s; const rows = [...document.querySelectorAll('a.rp, .chatlist-chat')];"
            " const hit = rows.find(r => (r.innerText || '').includes(needle) && r.offsetParent !== null);"
            " if (!hit) return null; const r = hit.getBoundingClientRect();"
            " return {x: Math.round(r.x + r.width / 2), y: Math.round(r.y + r.height / 2)}; })()"
            % json.dumps(needle))
        if not box:
            return False
        for kind in ("mousePressed", "mouseReleased"):
            await self.call("Input.dispatchMouseEvent",
                            {"type": kind, "x": box["x"], "y": box["y"], "button": "left", "clickCount": 1})
            await asyncio.sleep(0.05)
        await asyncio.sleep(3.0)
        return True

    async def load_more(self, rounds: int) -> None:
        for _ in range(rounds):
            await self.js(
                "(() => { const s = document.querySelector('.bubbles, .chat-scroll, #column-center .scrollable');"
                " if (s) { s.scrollTop = 0; s.dispatchEvent(new Event('scroll', {bubbles: true})); } return 1;})()"
            )
            await asyncio.sleep(1.2)

    async def messages(self) -> dict:
        return json.loads(await self.js(EXTRACT))


def to_iso(ts: int) -> str:
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).astimezone().isoformat(timespec="seconds")


def known_cursors(db_path: Path) -> dict[str, dict]:
    """Highest message id already stored per group, so a round never re-reports or back-fills."""
    if not db_path.exists():
        return {}
    out: dict[str, dict] = {}
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5)
        try:
            for peer, mid, when in conn.execute(
                "SELECT group_peer, MAX(CAST(message_id AS INTEGER)), MAX(message_time) FROM messages GROUP BY group_peer"
            ):
                out[str(peer)] = {"max_mid": int(mid or 0), "last_time": when}
        finally:
            conn.close()
    except sqlite3.Error:
        return {}
    return out


async def with_reconnect(fn, attempts: int = 3):
    """Retry a browser step on a dropped DevTools socket instead of losing the round."""
    last = None
    for attempt in range(attempts):
        try:
            return await fn()
        except (websockets.ConnectionClosed, OSError, RuntimeError) as exc:
            last = exc
            if attempt + 1 < attempts:
                await asyncio.sleep(1.5 * (attempt + 1))
    raise last


async def collect(groups: list[dict], cdp: str, scroll_rounds: int, db_path: Path) -> tuple[list[dict], list[dict]]:
    items: list[dict] = []
    report: list[dict] = []
    cursors = known_cursors(db_path)
    async with Browser(cdp) as br:
        for g in groups[:MAX_GROUPS]:
            entry = {"handle": g.get("handle") or "", "peer": g["peer"], "name": g["name"]}
            known = cursors.get(g["peer"], {})
            try:
                ok, info = await with_reconnect(lambda: br.open_group(g.get("search") or g.get("handle") or g["name"], g["peer"]))
                if not ok:
                    entry.update(status="failed", detail=str(info)[:160])
                    report.append(entry)
                    continue
                await with_reconnect(lambda: br.load_more(scroll_rounds))
                state = await with_reconnect(br.messages)
                msgs = [m for m in sorted(state["messages"], key=lambda x: int(x["mid"])) if m["ts"] and m["text"]]
                if len(msgs) > MAX_PER_GROUP:
                    print(f"truncated reason=per_group_limit kept={MAX_PER_GROUP} dropped={len(msgs)-MAX_PER_GROUP}"
                          f" group={g['peer']}", file=sys.stderr)
                    msgs = msgs[-MAX_PER_GROUP:]
                fresh_mids = []
                duplicates = 0
                for m in msgs:
                    mid = int(m["mid"])
                    if mid <= known.get("max_mid", 0):
                        duplicates += 1
                        continue
                    fresh_mids.append(mid)
                    items.append(
                        {
                            "group_peer": str(m["peer"] or g["peer"]),
                            "group_name": g["name"],
                            "message_id": str(m["mid"]),
                            "sender_peer": str(m["sender_peer"] or ""),
                            "sender": m["sender"] or "unknown",
                            "time": to_iso(int(m["ts"])),
                            "text": m["text"],
                            "mentions": [],
                            "context": [],
                            "source_file": "telegram-web",
                        }
                    )
                newest_mid = max((int(m["mid"]) for m in msgs), default=0)
                gap = bool(known.get("max_mid")) and newest_mid < known["max_mid"]
                status = "ok" if fresh_mids else ("stale_no_new" if msgs else "ok_empty")
                entry.update(
                    status=status,
                    header=state["header"][:120],
                    messages=len(fresh_mids),
                    duplicates=duplicates,
                    newest=to_iso(max(int(m["ts"]) for m in msgs)) if msgs else None,
                    newest_mid=newest_mid or None,
                    known_max_mid=known.get("max_mid") or None,
                    gap_suspected=gap,
                )
                if gap:
                    entry["detail"] = "newest visible message is older than the stored cursor; page may not have reached the latest"
            except Exception as exc:  # noqa: BLE001 - report, do not abort the round
                entry.update(status="failed", detail=f"{type(exc).__name__}: {exc}"[:160])
            report.append(entry)
    return items, report


def only_enabled(groups: list[dict]) -> list[dict]:
    on = [g for g in groups if g.get("enabled", True) is not False]
    return on or groups


def load_groups(path: Path) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    out = []
    seen: set[str] = set()
    for g in data.get("groups", []):
        peer, handle = g.get("peer"), (g.get("username") or "").lstrip("@")
        name = g.get("name") or ""
        if not peer or not name:
            continue
        if not handle:
            handle = ""  # groups verified through the folder have no public username
        if str(peer) in seen:
            continue
        seen.add(str(peer))
        out.append({"peer": str(peer), "handle": "@" + handle, "name": name, "search": g.get("search") or name})
    return out


def to_rows(items: list[dict], report: list[dict]) -> list[dict]:
    """Reshape flat items into the collector row shape observer.py consumes."""
    rows = []
    seen_groups = set()
    for entry in report:
        peer = entry["peer"]
        if entry["status"] == "failed":
            rows.append({"handle": entry["handle"], "expected_peer": peer, "status": "failed", "error": entry.get("detail", "failed")})
            continue
        if peer in seen_groups:
            continue
        seen_groups.add(peer)
        msgs = []
        for item in items:
            if item["group_peer"] != peer:
                continue
            msgs.append(
                {
                    "mid": item["message_id"],
                    "text": item["text"],
                    "time": item["time"],
                    "authors": [{"peer": item["sender_peer"], "text": item["sender"]}],
                    "mentions": [],
                }
            )
        rows.append(
            {
                "handle": entry["handle"],
                "expected_peer": peer,
                "status": "ok" if msgs else "ok_empty",
                "data": {"head": entry.get("header") or entry["name"], "peer": peer, "latest": True, "msgs": msgs},
                "fresh": len(msgs),
                "pending": len(msgs),
                "source": "telegram-web",
            }
        )
    return rows


def group_log_line(r: dict) -> str:
    ok = r["status"].startswith("ok") or r["status"] == "stale_no_new"
    reason = "" if ok else str(r.get("detail") or r.get("error") or r["status"])[:60].replace(" ", "_")
    return (f"collect group={r.get('peer')} name={r.get('name')} status={'ok' if ok else 'failed'}"
            f" reason={reason} new={r.get('messages', 0)} dup={r.get('duplicates', 0)}")


def report_exit(report: list[dict]) -> int:
    """0 when at least one group was covered; a single dead group must not fail the batch."""
    return 0 if any(r["status"].startswith("ok") or r["status"] == "stale_no_new" for r in report) else 1


def main() -> int:
    ap = argparse.ArgumentParser(description="Read-only Telegram Web collector")
    ap.add_argument("--groups", default="groups.json")
    ap.add_argument("--cdp", default=DEFAULT_CDP)
    ap.add_argument("--scroll", type=int, default=3)
    ap.add_argument("--db", default="telegram-observation.sqlite3")
    ap.add_argument("--out", default="-")
    ap.add_argument("--only", action="append", default=[], help="limit to these handles or peers")
    ap.add_argument("--persist", action="store_true", default=True)
    ap.add_argument("--no-persist", dest="persist", action="store_false")
    args = ap.parse_args()

    groups = only_enabled(load_groups(Path(args.groups)))
    if args.only:
        wanted = {x.lstrip("@") for x in args.only}
        groups = [g for g in groups if g["handle"].lstrip("@") in wanted or g["peer"] in wanted]
    if not groups:
        print("no configured groups with a public handle", file=sys.stderr)
        return 2

    if len(groups) > MAX_GROUPS:
        print(f"truncated reason=group_limit kept={MAX_GROUPS} dropped={len(groups)-MAX_GROUPS}", file=sys.stderr)
    items, report = asyncio.run(collect(groups, args.cdp, args.scroll, Path(args.db)))
    if len(items) > MAX_TOTAL:
        print(f"truncated reason=round_limit kept={MAX_TOTAL} dropped={len(items)-MAX_TOTAL}", file=sys.stderr)
        items = items[:MAX_TOTAL]
    rows = to_rows(items, report)

    stored = 0
    if args.persist and items:
        store = TelegramStore(args.db)
        try:
            stored = store.insert_messages(items)
            for entry in report:
                if entry["status"] == "failed":
                    store.upsert_group(entry["peer"], handle=entry["handle"], group_name=entry["name"], status="failed", success=False)
                    continue
                store.upsert_group(
                    entry["peer"],
                    handle=entry["handle"],
                    group_name=entry["name"],
                    status=entry["status"],
                    message_count=entry.get("messages", 0),
                    last_message_id=str(entry.get("newest_mid") or ""),
                    last_message_time=entry.get("newest") or "",
                    success=True,
                )
        finally:
            store.close()

    payload = "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + ("\n" if rows else "")
    if args.out == "-":
        sys.stdout.write(payload)
    else:
        Path(args.out).write_text(payload, encoding="utf-8")
    print(json.dumps({"groups": report, "items": len(items), "stored_new": stored}, ensure_ascii=False), file=sys.stderr)
    covered = [r for r in report if r["status"].startswith("ok") or r["status"] == "stale_no_new"]
    for r in report:
        print(group_log_line(r), file=sys.stderr)
    return report_exit(report)


if __name__ == "__main__":
    raise SystemExit(main())
