#!/usr/bin/env python3
"""Exhaustively enumerate the `groups` folder, verify every chat, then enable what opens."""
import asyncio, json, re, sys
from pathlib import Path
from web_collector import Browser, EXTRACT, norm_peer, peer_matches

SCROLL = """(function(){var el=document.querySelector('#chatlist-container .scrollable, .chatlist, .scrollable');
 if(!el) return {h:0,t:0,c:0};
 el.scrollTop = el.scrollHeight;
 var rows=[].slice.call(document.querySelectorAll('a.rp, .chatlist-chat'));
 return {h:el.scrollHeight,t:el.scrollTop,c:rows.length};})()"""

ROWS = """(function(){var out=[];[].slice.call(document.querySelectorAll('a.rp, .chatlist-chat')).forEach(function(r){
 var p=r.getAttribute('data-peer-id'); if(!p){var n=r.querySelector('[data-peer-id]'); p=n?n.getAttribute('data-peer-id'):null;}
 var t=r.querySelector('.peer-title')||r.querySelector('.user-title');
 var title=t?(t.innerText||'').trim():((r.innerText||'').split('\\n')[0]||'').trim();
 if(p) out.push({peer:String(p), name:title, text:(r.innerText||'').slice(0,80)});});
 return {rows: out};})()"""


async def enumerate(br) -> list[dict]:
    if not await br._click_folder():
        print("folder click failed", file=sys.stderr)
    seen, last = {}, -1
    for _ in range(40):
        raw = await br.js(ROWS)
        for r in (raw or {}).get("rows", []):
            seen.setdefault(norm_peer(r["peer"]), r)
        await br.js(SCROLL)
        await asyncio.sleep(1.2)
        if len(seen) == last:
            break
        last = len(seen)
    return list(seen.values())


async def verify(br, row: dict) -> dict:
    peer, name = row["peer"], row["name"]
    state = json.loads(await br.js(EXTRACT))
    attempts = []
    opened = await br._open_via_folder(peer)
    attempts.append("folder_row")
    state = json.loads(await br.js(EXTRACT))
    if any(peer_matches(m.get("peer"), peer) for m in state.get("messages") or []):
        return {**row, "status": "ok", "reason": "", "method": "folder_row", "header": state.get("header", "")}
    for needle in (name[:16], name.split("|")[0][:14], peer):
        if not needle:
            continue
        if await br._open_via_search(needle):
            attempts.append(f"search:{needle[:12]}")
            state = json.loads(await br.js(EXTRACT))
            if any(peer_matches(m.get("peer"), peer) for m in state.get("messages") or []):
                return {**row, "status": "ok", "reason": "", "method": attempts[-1], "header": state.get("header", "")}
            await br.js("(function(){var i=document.querySelector('.input-search-input');"
                        "if(i){i.value='';i.dispatchEvent(new Event('input',{bubbles:true}));}return 1;})()")
            await asyncio.sleep(0.6)
    header = (state.get("header") or "")[:60]
    reason = "not_group_or_private" if header and not header.startswith(("-", "©")) is None else "row_not_found"
    return {**row, "status": "failed", "reason": reason, "method": ",".join(attempts), "header": header}


if __name__ == "__main__":
    async def main():
        async with Browser("http://127.0.0.1:9333") as br:
            rows = await enumerate(br)
            print(json.dumps({"listed": len(rows)}, ensure_ascii=False))
            out = []
            for row in rows:
                res = await verify(br, row)
                out.append(res)
                print(json.dumps({k: res[k] for k in ("peer", "name", "status", "reason", "method")}, ensure_ascii=False))
            Path("/tmp/folder_full.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
    asyncio.run(main())
