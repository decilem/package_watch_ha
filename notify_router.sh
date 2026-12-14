#!/bin/sh
# Wrapper to locate python3 inside HA Core container and call the notifier.
PY=""
for p in /usr/local/bin/python3 /usr/bin/python3 python3; do
  if command -v "$p" >/dev/null 2>&1; then PY="$p"; break; fi
done
if [ -z "$PY" ]; then
  echo "[$(date '+%Y-%m-%d %H:%M:%S')] FAIL no python3 found" >> /config/.discord_notify.log
  exit 3
fi
case "$1" in
    "包裹到了"|"包裹已收走"|"儿童房夜间提醒")
        exec "$PY" /config/scripts/qq_notify.py "$@" ;;
    *) exec "$PY" /config/scripts/discord_notify.py "$@" ;;
esac
