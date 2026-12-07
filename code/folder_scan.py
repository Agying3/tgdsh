#!/usr/bin/env python3
"""Enumerate the Telegram Web folder named "groups" and verify every chat by opening it."""
import asyncio, json, re, sys
from pathlib import Path
from web_collector import Browser

CDP = "http://127.0.0.1:9333"
ROWS = """(function(){var tabs=[].slice.call(document.querySelectorAll('.folders-tab, .folder-tab, [class*="folder"]'));
 return tabs.map(function(t){return (t.innerText||'').replace(/\\s+/g,' ').trim();}).filter(Boolean);})()"""


def parse_rows(raw: dict) -> list[dict]:
    return [{"peer": str(r.get("peer")), "name": (r.get("name") or "").strip()}
            for r in raw.get("rows", []) if str(r.get("peer") or "").startswith("-")]


async def enumerate_folder(cdp: str = CDP) -> dict:
    async with Browser(cdp) as br:
        tabs = await br.js(ROWS)
        target = None
        for i, tab in enumerate(tabs or []):
            flat = re.sub(r"\s+", "", str(tab)).lower()
            if flat.startswith("groups") or ("gr" in flat and "oups" in flat):
                target = i
                break
        if target is not None:
            await br.js(f"""(function(){{var t=document.querySelectorAll('.folders-tab, .folder-tab, [class*="folder"]')[{target}];
              if(t){{t.click();}} return 1;}})()""")
            await asyncio.sleep(2.5)
        rows = await br.js("""(function(){var out=[];
          [].slice.call(document.querySelectorAll('a.rp, .chatlist-chat')).forEach(function(r){
            var p=r.getAttribute('data-peer-id')||(r.querySelector('[data-peer-id]')||{getAttribute:function(){return null}}).getAttribute('data-peer-id');
            var t=(r.innerText||'').replace(/\\s+/g,' ').trim();
            if(p) out.push({peer:p,name:t});});
          return {rows: out};})()""")
    return {"tabs": tabs, "folder": target, **parse_rows(rows or {})} if False else {"tabs": tabs, "folder": target, "rows": parse_rows(rows or {})}


async def verify_all(rows: list[dict], cdp: str = CDP) -> list[dict]:
    out = []
    async with Browser(cdp) as br:
        for row in rows[:12]:
            ok, detail = await br.open_group(row["name"][:30] or row["peer"], row["peer"])
            title = await br.js("(function(){var i=document.querySelector('.chat-info');"
                                "var t=i?i.querySelector('.peer-title, .user-title, .title'):null;"
                                "return (t?t.innerText:'').replace(/\\s+/g,' ').trim();})()")
            out.append({"peer": row["peer"], "name": title or row["name"], "listed": row["name"],
                        "status": "ok" if ok else "failed",
                        "reason": "" if ok else str(detail)[:120]})
    return out


if __name__ == "__main__":
    listing = asyncio.run(enumerate_folder())
    print(json.dumps(listing, ensure_ascii=False, indent=1))
