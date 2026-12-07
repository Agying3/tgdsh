#!/usr/bin/env python3
"""No-model smoke for the installed DSH SDK stdio boundary."""
from __future__ import annotations

import argparse
import tempfile
from pathlib import Path

from dsh_npm_adapter import DshNpmAdapter


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", required=True, help="explicit DSH provider route; no key is read here")
    parser.add_argument("--model", required=True, help="explicit model id for the initialize handshake")
    parser.add_argument("--dsh-home", type=Path, help="defaults to the Windows shared DSH home")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="dsh-sdk-smoke-") as temp:
        adapter = DshNpmAdapter(
            dsh_home=args.dsh_home or (Path(temp) / "dsh-home"),
            workspace=temp, provider=args.provider, model=args.model,
            session_id="sdk-protocol-smoke",
        )
        try:
            adapter.start()
            print("initialize: deepseek-harness-sdk-runtime")
        finally:
            adapter.close()
    print("shutdown: clean; no prompt/model request issued")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
