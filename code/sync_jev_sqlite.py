#!/usr/bin/env python3
"""Copy newly appended observer JEV records into the SQLite index."""
from __future__ import annotations
import argparse
import json
from pathlib import Path
from telegram_store import DEFAULT_DB, TelegramStore


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("capture", help="raw collector JSONL path passed to observer")
    ap.add_argument("--results", default=str(Path(__file__).with_name("jev-results.jsonl")))
    ap.add_argument("--db", default=str(DEFAULT_DB))
    args = ap.parse_args()
    capture = str(Path(args.capture))
    store = TelegramStore(args.db)
    count = 0
    try:
        with Path(args.results).open(encoding="utf-8") as stream:
            for line in stream:
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                item = row.get("item", {})
                if item.get("source_file") != capture or row.get("error"):
                    continue
                usage = row.get("usage") or {}
                input_tokens = int(usage.get("input_tokens") or 0)
                store.record_jev(
                    group_peer=item.get("group_peer", ""), message_id=item.get("message_id", ""),
                    sender_peer=item.get("sender_peer", ""), model=row.get("model") or "",
                    answers=row.get("answers") or {}, input_tokens=input_tokens,
                    output_tokens=int(usage.get("output_tokens") or 0),
                    estimated_usd=input_tokens * 0.042 / 1_000_000,
                )
                count += 1
        print(json.dumps({"stored_jev_results": count, "db": str(args.db)}))
        return 0
    finally:
        store.close()


if __name__ == "__main__":
    raise SystemExit(main())
