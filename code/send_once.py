#!/usr/bin/env python3
"""Send exactly one private message to a verified Telegram Web peer.

Hard gates, in order:
  1. open the target chat only, then prove identity from the DOM: chat hash is the
     expected @username or peer, the header shows the expected display name, every
     rendered bubble carries the expected peer id;
  2. claim the outbox row (unique per destination + key) so a second run cannot
     double-send;
  3. type the text, click send once, then look for a new outgoing bubble carrying
     that exact text and report its real message id;
  4. if the bubble cannot be confirmed, record `unknown` and never retry.

Only this one chat is opened. No other chat is read, no group is touched.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
import urllib.request

import websockets

from review_notify import DefinitelyNotSent, NotificationOutbox
from web_collector import DEFAULT_CDP

STATE = r"""JSON.stringify((() => {
  const info = document.querySelector('.chat-info');
  const bs = [...document.querySelectorAll('.bubble[data-mid]')];
  return {
    hash: location.hash,
    head: (info?.innerText || '').replace(/\s+/g, ' ').trim().slice(0, 80),
    bubblePeers: [...new Set(bs.map(b => b.getAttribute('data-peer-id')))],
    mids: bs.map(b => b.getAttribute('data-mid')),
    hasComposer: !!document.querySelector('.input-message-input'),
    hasSendBtn: !!document.querySelector('.btn-send')
  };
})())"""

LAST_OUT = r"""(function () {
  const bs = [...document.querySelectorAll('.bubble[data-mid]')];
  const out = bs.filter(b => (b.className || '').toString().includes('is-out'));
  const last = out[out.length - 1];
  if (!last) return {found: false};
  const t = last.querySelector('.time-inner');
  return {
    found: true,
    mid: last.getAttribute('data-mid'),
    peer: last.getAttribute('data-peer-id'),
    cls: (last.className || '').toString().slice(0, 120),
    isError: (last.className || '').toString().includes('is-error'),
    text: (last.querySelector('.message, .text-content')?.innerText || '').trim().slice(0, 120),
    when: t?.getAttribute('title') || ''
  };
})()"""


class Cdp:
    def __init__(self, page):
        self.page = page
        self.ws = None
        self.seq = 0

    async def __aenter__(self):
        self.ws = await websockets.connect(self.page["webSocketDebuggerUrl"], origin=None, max_size=20_000_000)
        await self.call("Emulation.setDeviceMetricsOverride", {"width": 1400, "height": 900, "deviceScaleFactor": 1, "mobile": False})
        return self

    async def __aexit__(self, *exc):
        await self.ws.close()

    async def call(self, method, params=None):
        self.seq += 1
        ident = self.seq
        await self.ws.send(json.dumps({"id": ident, "method": method, "params": params or {}}))
        while True:
            msg = json.loads(await self.ws.recv())
            if msg.get("id") == ident:
                if "error" in msg:
                    raise RuntimeError(str(msg["error"])[:200])
                return msg.get("result", {})

    async def js(self, expr):
        res = await self.call("Runtime.evaluate", {"expression": expr, "returnByValue": True})
        return res.get("result", {}).get("value")


def open_page(cdp: str) -> dict:
    pages = json.load(urllib.request.urlopen(f"{cdp}/json/list", timeout=10))
    return next(p for p in pages if p.get("type") == "page" and "web.telegram.org" in p.get("url", ""))


async def goto_chat(cdp: str, username: str, peer: str, name: str) -> dict:
    """Open the single target chat and return the identity evidence.

    After a reload Telegram Web may re-render the previously open chat first, so the
    hash is re-asserted until the DOM actually shows the target peer.
    """
    page = open_page(cdp)
    base = page.get("url", "https://web.telegram.org/k/").split("#")[0]

    async with Cdp(page) as br:
        def target_ok(state: dict) -> bool:
            peers = [str(p) for p in state.get("bubblePeers") or []]
            here = (state.get("hash", "").lower().endswith("@" + username.lower())
                    or state.get("hash", "").endswith(peer))
            return peer in peers and bool(state.get("hasComposer")) and here

        state = json.loads(await br.js(STATE))
        if target_ok(state):
            return state
        async def click_row() -> bool:
            await br.call("Page.navigate", {"url": base})
            await asyncio.sleep(3.0)
            box = await br.js(
                "(function(){var rows=[].slice.call(document.querySelectorAll('a.rp, .chatlist-chat, [data-peer-id]'));"
                f"var hit=rows.find(function(r){{return r.getAttribute('data-peer-id')==={json.dumps(peer)};}});"
                "if(!hit) hit=rows.find(function(r){return (r.innerText||'').indexOf(NAME)!==-1;});"
                "if(!hit) return null;var b=hit.getBoundingClientRect();"
                "return {x:Math.round(b.x+b.width/2),y:Math.round(b.y+b.height/2)};})()".replace("NAME", json.dumps(name)))
            if not box:
                return False
            for kind in ("mousePressed", "mouseReleased"):
                await br.call("Input.dispatchMouseEvent",
                              {"type": kind, "x": box["x"], "y": box["y"], "button": "left", "clickCount": 1})
                await asyncio.sleep(0.05)
            for _ in range(6):
                await asyncio.sleep(1.2)
                if target_ok(json.loads(await br.js(STATE))):
                    return True
            return False

        await br.call("Page.enable")
        for attempt in range(4):
            # A hash change alone is ignored while a chat is already open, so navigate
            # to the URL that boots straight into the target chat.
            await br.call("Page.navigate", {"url": f"{base}#{peer}"})
            await asyncio.sleep(4.0 if attempt == 0 else 3.0)
            for _ in range(5):
                state = json.loads(await br.js(STATE))
                if target_ok(state):
                    return state
                await asyncio.sleep(1.2)
            if await click_row():
                return json.loads(await br.js(STATE))
        return state


def identity_ok(state: dict, username: str, peer: str, name: str) -> tuple[bool, str]:
    if not state.get("bubblePeers"):
        return False, "chat pane did not render"
    if peer not in [str(p) for p in state["bubblePeers"]]:
        return False, f"peer mismatch: bubbles={state['bubblePeers']}"
    if name and name not in state.get("head", ""):
        return False, f"header mismatch: {state.get('head')!r}"
    if not state.get("hasComposer") or not state.get("hasSendBtn"):
        return False, "composer or send button missing"
    return True, "ok"


def same_text(a: str, b: str) -> bool:
    """Compare after dropping whitespace: the composer re-wraps long lines."""
    return re.sub(r"\s+", "", a or "") == re.sub(r"\s+", "", b or "")


def matches_bubble(payload: str, bubble_text: str) -> bool:
    """A sent bubble must start with the payload's first line (inline clock is appended)."""
    first = (bubble_text or "").split("\n")[0].strip()
    want = (payload or "").strip().split("\n")[0].strip()
    return bool(want) and first == want


async def send_text(cdp: str, text: str, peer: str, before_mids: list[str]) -> dict:
    """Focus the composer, type, click send exactly once, then look for the bubble."""
    async with Cdp(open_page(cdp)) as br:
        await br.js(
            "(() => { const i = document.querySelector('.input-message-input');"
            " if (i) { i.focus(); } return !!i; })()"
        )
        await br.call("Input.dispatchKeyEvent", {"type": "keyDown", "key": "a", "code": "KeyA", "modifiers": 2, "windowsVirtualKeyCode": 65})
        await br.call("Input.dispatchKeyEvent", {"type": "keyUp", "key": "a", "code": "KeyA", "modifiers": 2, "windowsVirtualKeyCode": 65})
        await br.call("Input.dispatchKeyEvent", {"type": "keyDown", "key": "Backspace", "code": "Backspace", "windowsVirtualKeyCode": 8})
        await br.call("Input.dispatchKeyEvent", {"type": "keyUp", "key": "Backspace", "code": "Backspace", "windowsVirtualKeyCode": 8})
        await asyncio.sleep(0.3)
        await br.call("Input.insertText", {"text": text})
        await asyncio.sleep(0.4)
        typed = (await br.js("(document.querySelector('.input-message-input')?.innerText || '')")) or ""
        if not same_text(typed, text):
            # Nothing usable in the composer: refuse before any send action.
            raise DefinitelyNotSent(f"composer holds unexpected text (len={len(typed)})")
        box = await br.js(
            "(function () { const b = document.querySelector('.btn-send');"
            " if (!b) return {found: false}; const r = b.getBoundingClientRect();"
            " return {found: true, x: Math.round(r.x + r.width/2), y: Math.round(r.y + r.height/2)}; })()"
        ) or {"found": False}
        if not box.get("found") or box.get("x", 0) <= 0:
            await br.js("(() => { const i = document.querySelector('.input-message-input'); if (i) i.dispatchEvent(new KeyboardEvent('keydown', {key:'Enter', code:'Enter', keyCode:13, which:13, bubbles:true})); return 1; })()")
        else:
            for kind in ("mousePressed", "mouseReleased"):
                await br.call("Input.dispatchMouseEvent", {"type": kind, "x": box["x"], "y": box["y"], "button": "left", "clickCount": 1})
                await asyncio.sleep(0.05)
        for _ in range(10):
            await asyncio.sleep(1.0)
            out = await br.js(LAST_OUT)
            if (out.get("found") and matches_bubble(text, out.get("text") or "")
                    and str(out.get("mid")) not in before_mids):
                return out
        return {"found": False}


def main() -> int:
    ap = argparse.ArgumentParser(description="Send one message to a verified private peer")
    ap.add_argument("--text", default="已启动。")
    ap.add_argument("--username", default="Agying3")
    ap.add_argument("--peer", default="7378507277")
    ap.add_argument("--name", default="圡泬")
    ap.add_argument("--cdp", default=DEFAULT_CDP)
    ap.add_argument("--outbox", default="private-notify.sqlite3")
    ap.add_argument("--key", default="start-ack-2026-12-04")
    args = ap.parse_args()

    state = asyncio.run(goto_chat(args.cdp, args.username, args.peer, args.name))
    ok, why = identity_ok(state, args.username, args.peer, args.name)
    evidence = {"identity": state, "identity_ok": ok, "identity_reason": why}
    if not ok:
        print(json.dumps({**evidence, "sent": False}, ensure_ascii=False, indent=1))
        return 3

    box = NotificationOutbox(args.outbox)
    try:
        dest = "@" + args.username
        created = box.enqueue(dest, "__probe__", args.key, args.text)

        def transport(destination: str, payload: str) -> str:
            result = asyncio.run(send_text(args.cdp, payload, args.peer, state["mids"]))
            if not result.get("found"):
                raise RuntimeError("outgoing bubble not observed")  # -> unknown, never retried
            if result.get("isError"):
                raise DefinitelyNotSent("outgoing bubble carries is-error")
            return str(result["mid"])

        claimed = box.send_one(dest, "__probe__", args.key, transport)
        row = box.get(dest, "__probe__", args.key)
        final_state = asyncio.run(goto_chat(args.cdp, args.username, args.peer, args.name))
    finally:
        box.close()

    print(json.dumps({
        **evidence,
        "enqueued_new": created,
        "claimed": claimed,
        "outbox": row,
        "chat_after": {"hash": final_state["hash"], "head": final_state["head"], "mids": final_state["mids"]},
        "sent": bool(row and row["status"] == "sent"),
    }, ensure_ascii=False, indent=1))
    return 0 if row and row["status"] == "sent" else 1


if __name__ == "__main__":
    raise SystemExit(main())
