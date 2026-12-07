#!/usr/bin/env bash
# Start (or reuse) the isolated read-only scan browser.
#
# It runs a copy of the logged-in profile so the desktop session is never touched,
# and binds DevTools to loopback only. Nothing here keeps the machine awake: the
# browser is started per scan round and can be stopped as soon as the round ends.
set -euo pipefail

PROFILE="${TG_SCAN_PROFILE:-$HOME/tg-scan-profile}"
SOURCE="${TG_SOURCE_PROFILE:-$HOME/tg-login-2026-profile}"
PORT="${TG_SCAN_CDP_PORT:-9333}"
LOG="${TG_SCAN_LOG:-/tmp/tg-scan-chrome.log}"
CHROME="${TG_CHROME_BIN:-/usr/lib/chromium/chromium}"

if curl -fsS --max-time 2 "http://127.0.0.1:${PORT}/json/version" >/dev/null 2>&1; then
  echo "already running on 127.0.0.1:${PORT}"
  exit 0
fi

if [ ! -d "$PROFILE" ]; then
  if [ ! -d "$SOURCE" ]; then
    echo "no logged-in profile at $SOURCE; log in to Telegram Web first" >&2
    exit 1
  fi
  cp -a "$SOURCE" "$PROFILE"
  rm -f "$PROFILE"/Singleton*
  echo "copied profile from $SOURCE"
fi

rm -f "$PROFILE"/Singleton*
DISPLAY="${DISPLAY:-:1}" setsid nohup "$CHROME" \
  --headless=new --no-sandbox --disable-dev-shm-usage --disable-gpu \
  --no-first-run --no-default-browser-check --disable-background-networking \
  --user-data-dir="$PROFILE" \
  --remote-debugging-port="$PORT" --remote-debugging-address=127.0.0.1 \
  --app=https://web.telegram.org/k/ >"$LOG" 2>&1 < /dev/null &

for _ in $(seq 1 40); do
  if curl -fsS --max-time 2 "http://127.0.0.1:${PORT}/json/version" >/dev/null 2>&1; then
    echo "ready on 127.0.0.1:${PORT}"
    exit 0
  fi
  sleep 0.5
done

echo "browser did not expose DevTools on 127.0.0.1:${PORT}; see $LOG" >&2
exit 1
