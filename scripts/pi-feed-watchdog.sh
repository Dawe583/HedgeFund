#!/bin/bash
# Feed-staleness watchdog: an engine whose tape stops refreshing is a dead
# engine that still looks active. Restart it once staleness persists across
# two consecutive checks (~10 min) — never sooner, because bootstrapping and
# thin weekend tapes legitimately look stale for minutes. Systemd's
# Restart=always performs the actual revival; the watchdog only kills.
set -u
export PATH="$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin"
# The TradFlow book is a user service. System services do not always inherit
# the user-manager bus path, even when they run as the same uid.
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
STATE=/tmp/hf-feed-watchdog.state
API=http://localhost:5830
touch "$STATE"
for book in main crypto tradflow; do
  stale=$(curl -fsS -m 8 "$API/api/trading/status?book=$book" 2>/dev/null | python3 -c "
import json, sys
try:
    bots = json.load(sys.stdin).get('bots', [])
    print('1' if any(b.get('feed_stale') for b in bots) else '0')
except Exception:
    print('err')
" 2>/dev/null)
  key="stale_$book"
  count=$(grep "^$key=" "$STATE" 2>/dev/null | cut -d= -f2)
  count=${count:-0}
  if [ "$stale" = "1" ]; then
    count=$((count + 1))
    sed -i "/^$key=/d" "$STATE"; echo "$key=$count" >> "$STATE"
    if [ "$count" -ge 2 ]; then
      case "$book" in
        main) unit=hedgefund-engine; scope=system ;;
        crypto) unit=hedgefund-engine-crypto; scope=system ;;
        tradflow) unit=hedgefund-engine-tradflow; scope=user ;;
      esac
      if [ "$scope" = user ]; then
        pid=$(systemctl --user show -p MainPID --value "$unit" 2>/dev/null)
      else
        pid=$(systemctl show -p MainPID --value "$unit" 2>/dev/null)
      fi
      [ "$pid" = "0" ] && pid=
      if [ -n "$pid" ]; then
        echo "$(date -u +%FT%TZ) watchdog: $book feed stale across $count checks — killing pid $pid for systemd revival" >> /tmp/hf-feed-watchdog.log
        kill "$pid"
        sed -i "/^$key=/d" "$STATE"; echo "$key=0" >> "$STATE"
      fi
    fi
  elif [ "$stale" = "0" ]; then
    sed -i "/^$key=/d" "$STATE"; echo "$key=0" >> "$STATE"
  fi
  # 'err' (API unreachable) never increments — a web outage is not tape staleness
done
