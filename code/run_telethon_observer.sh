#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
LOCK="${TELEGRAM_OBSERVER_LOCK:-/tmp/telegram-observer.lock}"
export TELEGRAM_OBSERVER_LOCK="$LOCK"
exec 9>"$LOCK"
if ! flock -n 9; then
  printf 'Another Telegram observer run is active: %s\n' "$LOCK" >&2
  exit 3
fi
export TELEGRAM_OBSERVER_LOCK_FD=9
OUT="$(mktemp "${TMPDIR:-/tmp}/telegram-observer-telethon.XXXXXX.jsonl")"
chmod 600 "$OUT"
cleanup() { rm -f -- "$OUT"; }
trap cleanup EXIT
set +e
python3 telethon_collector.py --limit "${TELEGRAM_SCAN_LIMIT:-200}" > "$OUT"
collector_status=$?
if (( collector_status > 1 )); then
  printf '{"collector_exit":%d,"observer_skipped":true}\n' "$collector_status" >&2
  exit "$collector_status"
fi
python3 observer.py "$OUT" --workers "${JEV_WORKERS:-12}"
observer_status=$?
set -e
printf '{"collector_exit":%d,"observer_exit":%d}\n' "$collector_status" "$observer_status" >&2
if (( collector_status != 0 || observer_status != 0 )); then exit 1; fi
