#!/bin/bash
# Feed-staleness watchdog: an engine whose tape stops refreshing is a dead
# engine that still looks active. Restart it only after the runner-measured
# silence exceeds the same 2x-timeout budget as the in-process watchdog and
# then persists across two consecutive checks — never sooner, because
# bootstrapping and thin weekend tapes legitimately look stale for minutes.
# Systemd's Restart=always performs the actual revival; the watchdog only kills.
set -u
export PATH="$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin"
# The TradFlow book is a user service. System services do not always inherit
# the user-manager bus path, even when they run as the same uid.
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
STATE_DIR="$HOME/.local/state/hedgefund"
mkdir -p "$STATE_DIR"
chmod 700 "$STATE_DIR" 2>/dev/null || true
STATE="$STATE_DIR/feed-watchdog.state"
LOG="$STATE_DIR/feed-watchdog.log"
API=http://localhost:5830
touch "$STATE"
for book in main crypto tradflow; do
  case "$book" in
    main) unit=hedgefund-engine; scope=system ;;
    crypto) unit=hedgefund-engine-crypto; scope=system ;;
    tradflow) unit=hedgefund-engine-tradflow; scope=user ;;
  esac
  if [ "$scope" = user ]; then
    pid=$(systemctl --user show -p MainPID --value "$unit" 2>/dev/null)
    active_at=$(systemctl --user show -p ActiveEnterTimestamp --value "$unit" 2>/dev/null)
  else
    pid=$(systemctl show -p MainPID --value "$unit" 2>/dev/null)
    active_at=$(systemctl show -p ActiveEnterTimestamp --value "$unit" 2>/dev/null)
  fi
  [ "$pid" = "0" ] && pid=
  uptime_s=0
  if [ -n "$pid" ] && [ -n "$active_at" ]; then
    active_s=$(date -d "$active_at" +%s 2>/dev/null || echo 0)
    now_s=$(date +%s)
    [ "$active_s" -gt 0 ] && uptime_s=$((now_s - active_s))
  fi
  stale=$(curl -fsS -m 8 "$API/api/trading/status?book=$book" 2>/dev/null | python3 -c "
import json, sys
try:
    uptime_s = float(sys.argv[1])
    bots = json.load(sys.stdin).get('bots', [])

    def overdue(bot):
        try:
            timeout_s = float(bot.get('timeout_s') or 0)
        except (TypeError, ValueError):
            return False
        if timeout_s <= 0:
            return False
        threshold_s = 2 * timeout_s
        if bot.get('never_delivered'):
            # inf means 'no close since boot', not infinite overdue. Measure
            # the boot before calling it dead, or a healthy hourly feed is
            # killed minutes after it starts.
            return uptime_s > threshold_s
        try:
            return float(bot.get('bars_silent_s')) > threshold_s
        except (TypeError, ValueError):
            return False

    print('1' if any(overdue(b) for b in bots) else '0')
except Exception:
    print('err')
" "$uptime_s" 2>/dev/null)
  # A stopped engine is systemd's restart problem, not evidence of a dead
  # tape. Never carry a stale count across a process restart.
  [ -z "$pid" ] && stale=0
  key="stale_$book"
  count=$(grep "^$key=" "$STATE" 2>/dev/null | cut -d= -f2)
  count=${count:-0}
  case "$count" in ''|*[!0-9]*) count=0 ;; esac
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
        echo "$(date -u +%FT%TZ) watchdog: $book feed stale across $count checks — killing pid $pid for systemd revival" >> "$LOG"
        kill "$pid"
        sed -i "/^$key=/d" "$STATE"; echo "$key=0" >> "$STATE"
      fi
    fi
  elif [ "$stale" = "0" ]; then
    sed -i "/^$key=/d" "$STATE"; echo "$key=0" >> "$STATE"
  fi
  # 'err' (API unreachable) never increments — a web outage is not tape staleness
done
