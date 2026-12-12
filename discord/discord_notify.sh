#!/bin/sh
# Wrapper: locate python3 inside the HA Core container and call the notifier.
# Configuration lives in config.json next to the python script (see
# config.example.json). Environment variables may override config.json:
#   DISCORD_CHANNEL_ID / DISCORD_BOT_TOKEN / DISCORD_TOKEN_FILE / DISCORD_CONFIG

DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
LOG=${DISCORD_LOG_FILE:-/config/.discord_notify.log}
PY=""
for p in /usr/local/bin/python3 /usr/bin/python3 python3; do
  if command -v "$p" >/dev/null 2>&1; then PY="$p"; break; fi
done
if [ -z "$PY" ]; then
  echo "[$(date '+%Y-%m-%d %H:%M:%S')] FAIL no python3 found" >> "$LOG"
  exit 3
fi
exec "$PY" "$DIR/discord_notify.py" "$@"
