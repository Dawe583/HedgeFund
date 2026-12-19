#!/bin/bash
# Pi ops check — runs on the Pi, on hedgefund-ops-check.timer (hourly, design
# docs/design/deployment-and-access.md §5).
#
# Read-only, log-only. It never restarts anything — systemd's Restart=always
# is the one restarter; this check is the discipline of noticing. Output goes
# to the journal (the unit's stdout), where `journalctl -u hedgefund-ops-check`
# reads it back. The in-app alerts rail is the surface the owner actually
# sees; this is the machine-side record.
#
# Exit code: 1 when anything is CRIT, 0 otherwise — so `systemctl --failed`
# shows the unit after a broken check, one more way a problem stays visible.
# A WARN never fails the run (the Mac being asleep is not an emergency).

set -uo pipefail
export PATH="$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin"

REPO="$HOME/HedgeFund"
WEB_PORT=5830
crit=0

log()  { echo "$(date -u '+%Y-%m-%d %H:%M:%SZ') $*"; }
warn() { log "WARN: $*"; }
critf() { log "CRIT: $*"; crit=1; }

# --- services ---------------------------------------------------------------
check_unit() {
  unit=$1
  shift
  state=$(systemctl "$@" is-active "$unit" 2>/dev/null)
  if [ "$state" = active ]; then
    restarts=$(systemctl "$@" show "$unit" --property=NRestarts --value 2>/dev/null)
    log "ok: $unit is active (restarts=${restarts:-n/a})"
  else
    critf "$unit is ${state:-unknown}"
  fi
}

for unit in hedgefund-web hedgefund-engine hedgefund-engine-crypto hedgefund-market-data hedgefund-alerts.timer hedgefund-backup.timer hedgefund-paper-backup.timer hedgefund-validate-grid.timer hedgefund-feed-watchdog.timer; do
  check_unit "$unit"
done
XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}" check_unit hedgefund-engine-tradflow --user
if systemctl is-active --quiet hedgefund-predictions.timer; then
  check_unit hedgefund-predictions.timer
else
  XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}" check_unit hedgefund-scan-predictions.timer --user
fi

# --- web health -------------------------------------------------------------
if curl -fsS -m 8 "http://localhost:$WEB_PORT/api/health" >/dev/null 2>&1; then
  log "ok: /api/health answers"
else
  critf "/api/health does not answer on port $WEB_PORT"
fi

# --- engine heartbeat -------------------------------------------------------
# The engine is healthy when a worker reports running and its heartbeat is
# fresh. /api/trading/status owns that decision; use the same answer here.
for book in main crypto tradflow; do
  status=$(curl -fsS -m 8 "http://localhost:$WEB_PORT/api/trading/status?book=$book" 2>/dev/null || echo '{}')
  engine=$(printf '%s' "$status" | python3 -c '
import json, sys
try:
    status = json.load(sys.stdin)
    print(status["engine_state"] if status.get("venue") == "hyperliquid" and status.get("book") == sys.argv[1] and status.get("db_ok") else "unknown")
except Exception:
    print("unknown")' "$book" 2>/dev/null)
  if [ "$engine" = running ]; then
    log "ok: $book heartbeat fresh (engine_state=running)"
  else
    critf "$book engine_state=$engine — heartbeat stale or engine down"
  fi
done

# --- feed-watchdog remediation count -----------------------------------------
# The watchdog itself is deliberately tiny; its incident tape is one log line
# per ordered kill. Count those lines here so remediation is visible beside
# systemd's own NRestarts rather than silent in /tmp.
watchdog_log="$HOME/.local/state/hedgefund/feed-watchdog.log"
if [ -f "$watchdog_log" ]; then
  since=$(date -u -d '24 hours ago' '+%Y-%m-%dT%H:%M:%SZ' 2>/dev/null || echo '')
  if [ -n "$since" ]; then
    watchdog_count=$(awk -v since="$since" '$1 >= since { n++ } END { print n + 0 }' "$watchdog_log" 2>/dev/null)
    if [ "${watchdog_count:-0}" -gt 0 ]; then
      warn "feed watchdog ordered $watchdog_count restarts in the last 24h — remediation worked, but the feed stalled"
    else
      log "ok: feed watchdog ordered no restarts in the last 24h"
    fi
  else
    warn "feed watchdog log exists but this date cannot compute the 24h cutoff"
  fi
else
  log "ok: feed watchdog has ordered no restarts"
fi

# --- backup freshness --------------------------------------------------------
# stamp: the newest local copy, written by pi-backup.sh. It must be younger
# than the timer period plus slack (15 min + restart/tick noise).
root="$HOME/hedgefund-backups"
now=$(date -u +%s)
paper_stamp=$(find "$HOME/hedgefund-paper-backups" -mindepth 2 -maxdepth 2 -name complete \
  -path '*/paper-*/complete' -type f -printf '%T@\n' 2>/dev/null | sort -nr | head -1)
if [ -z "$paper_stamp" ]; then
  critf "no completed local paper book snapshot"
else
  paper_age=$(( now - ${paper_stamp%%.*} ))
  if [ "$paper_age" -gt 5400 ]; then
    critf "newest local paper book snapshot is ${paper_age}s old"
  else
    log "ok: newest local paper book snapshot is ${paper_age}s old"
  fi
fi
if [ -f "$root/stamp" ]; then
  age=$(( now - $(cat "$root/stamp") ))
  if [ "$age" -le 2400 ]; then
    log "ok: newest local backup is ${age}s old"
  else
    critf "newest local backup is ${age}s old — the backup timer is not producing copies"
  fi
else
  warn "no backup stamp yet (first hours after install, or the timer never ran)"
fi

# off-pi-stamp: the off-Pi copy. Design target: younger than a day — but the
# Mac sleeps, so this is a WARN, not a crit: a weekend with the lid closed
# must not read as an emergency. The drill's acceptance is a copy younger
# than a day *demonstrated*, not continuous.
if [ -f "$root/off-pi-stamp" ]; then
  age=$(( now - $(cat "$root/off-pi-stamp") ))
  if [ "$age" -le 90000 ]; then
    log "ok: off-Pi backup is ${age}s old"
  else
    warn "off-Pi backup is ${age}s old — has the Mac been awake with SSH reachable?"
  fi
else
  warn "no off-Pi backup has ever landed (HEDGEFUND_BACKUP_DEST unset, or the Mac never answered)"
fi

# --- disk --------------------------------------------------------------------
# The SD card is the hardware that already died once (§8). Two readings:
# the card filling up, and the database directory's share of it.
use=$(df -P / | awk 'NR==2 {gsub(/%/,"",$5); print $5}')
if [ "${use:-100}" -ge 90 ]; then
  critf "root filesystem is ${use}% full"
elif [ "${use:-0}" -ge 75 ]; then
  warn "root filesystem is ${use}% full"
else
  log "ok: root filesystem is ${use}% full"
fi

# --- temperature --------------------------------------------------------------
# throttled bits are the Pi's own report: bit 0 under-voltage now, bit 1
# frequency-capped now, bit 2 throttled now, and 16/17/18 the same "since
# boot". Under-voltage is the classic corrupting power problem, so it is the
# one worth a crit.
if command -v vcgencmd >/dev/null 2>&1; then
  temp=$(vcgencmd measure_temp 2>/dev/null | grep -o '[0-9.]*' | head -1)
  thr=$(vcgencmd get_throttled 2>/dev/null | grep -o '0x[0-9a-fA-F]*')
  if [ -z "$thr" ]; then
    # vcgencmd unreadable (permissions, firmware) must not read as healthy —
    # an unreadable thermometer is not a cool room.
    warn "vcgencmd present but get_throttled returned nothing — throttling state unknown"
  else
    throttled=$(( thr ))
    # The sticky high bits never clear until reboot, so their standing
    # presence carries no information — after a single brownout the check
    # would warn forever. What matters is the mask GROWING since the last
    # check: a new event. First run baselines silently; a rebooted Pi (mask
    # back to zero) is a new baseline, not an event.
    sticky=$(( throttled & 0xf0000 ))
    state_dir="$HOME/.local/state/hedgefund"
    mkdir -p "$state_dir" 2>/dev/null
    state_file="$state_dir/ops-check-throttled.state"
    prev=$(cat "$state_file" 2>/dev/null)
    case "$prev" in ''|*[!0-9]*) prev="" ;; esac
    new_event=0
    if [ -n "$prev" ] && [ $(( sticky & ~prev )) -ne 0 ]; then
      new_event=1
    fi
    echo "$sticky" > "$state_file" 2>/dev/null || true
    if [ $(( throttled & 0x1 )) -ne 0 ]; then
      critf "under-voltage RIGHT NOW (throttled=$thr) — check the power supply; this is how cards die"
    elif [ $(( throttled & 0x4 )) -ne 0 ]; then
      warn "currently throttled (throttled=$thr, temp=${temp:-?}C)"
    elif [ "$new_event" = 1 ]; then
      warn "NEW throttled/under-voltage event since the last check (throttled=$thr, temp=${temp:-?}C) — worth a look, not an alarm"
    elif [ "$sticky" -ne 0 ]; then
      log "ok: temp ${temp:-?}C, historical throttle bits unchanged since the last check ($thr)"
    else
      log "ok: temp ${temp:-?}C, not throttled"
    fi
  fi
fi

# --- journald size -------------------------------------------------------------
# The journal is capped at 100M by the installed drop-in (§5). If it is not,
# either the drop-in was never installed or someone removed it — both worth a
# line, neither an emergency.
cap=$(systemd-analyze cat-config systemd/journald.conf 2>/dev/null | grep -i '^SystemMaxUse' | head -1)
if printf '%s' "$cap" | grep -q 100M; then
  log "ok: journald capped ($cap)"
else
  warn "journald cap not 100M (${cap:-no SystemMaxUse found}) — SD-write measure missing (§8)"
fi

[ "$crit" -eq 0 ] && log "ops check done: nothing critical" || log "ops check done: CRITICAL findings above"
exit "$crit"
