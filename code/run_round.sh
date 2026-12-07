#!/usr/bin/env bash
# One observation round: read-only collect -> JEV triage -> DSV4.1F review -> auto notify.
#
# Read-only towards Telegram: it only opens the configured public groups in the
# isolated profile copy and scrolls. It never posts, never opens a private chat.
# The private notification step only appends queue records; sending stays with
# command_entry.py flush, behind its enable marker.
#
# Usage:
#   ./run_round.sh                      # collect + triage + export review packet (no queue write)
#   ./run_round.sh --verdicts FILE      # also apply verdicts, then queue lead notifications
#   ./run_round.sh --verdicts FILE --enqueue   # write queue records for new leads
#
set -euo pipefail

OUT="${TG_ROUND_OUT:-/tmp/tg-round.jsonl}"
PACKET="${TG_REVIEW_PACKET:-/tmp/tg-review-packet.jsonl}"
VERDICTS=""
ENQUEUE=0

while [ $# -gt 0 ]; do
  case "$1" in
    --verdicts) VERDICTS="${2:?}"; shift 2 ;;
    --enqueue) ENQUEUE=1; shift ;;
    -h|--help) sed -n '2,12p' "$0"; exit 0 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done

cd "$(dirname "$0")"
./start_scan_browser.sh

echo "== 1/4 read-only collect"
python3 web_collector.py --out "$OUT"

echo "== 2/4 JEV triage"
python3 observer.py --workers 4 "$OUT"

if [ -n "$VERDICTS" ]; then
  echo "== 3/4 export + apply DSV4.1F verdicts"
  python3 review_round.py export --out "$PACKET"
  python3 review_round.py apply --in "$VERDICTS"
else
  echo "== 3/4 export review packet (apply is manual: fill in verdicts, rerun with --verdicts)"
  python3 review_round.py export --out "$PACKET"
fi

if [ "$ENQUEUE" = "1" ]; then
  echo "== 4/4 queue lead notifications"
  python3 auto_notify.py enqueue
  python3 auto_notify.py state
else
  echo "== 4/4 queue lead notifications (dry-run; nothing written)"
  python3 auto_notify.py plan
fi

echo "== closing the scan browser (no daemon is left running)"
PID="$(ss -ltnp 2>/dev/null | grep ':9333' | grep -o 'pid=[0-9]*' | cut -d= -f2 | head -1 || true)"
[ -n "$PID" ] && kill "$PID" 2>/dev/null || true
echo "done"
