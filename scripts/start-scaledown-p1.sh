#!/bin/bash
# Start the P1-P3 ScaleDown loops from the main HedgeFund checkout.
# Cron runs this at boot and every 5 minutes; each loop is single-instance.
set -u
cd /home/dawe/HedgeFund/backend || exit 1
set -a
. ./.env
set +a

start() {
  local module="$1"; shift
  if pgrep -f "python -m ${module}( |$)" >/dev/null 2>&1; then
    return 0
  fi
  nohup /home/dawe/.local/bin/uv run python -m "$module" "$@" \
    >> "/tmp/hedgefund-${module##*.}.log" 2>&1 &
  echo $! > "/tmp/hedgefund-${module##*.}.pid"
}

start trading.scaledown_research --interval 900
start trading.scaledown_news_watch --interval 1800
start trading.scaledown_digest --interval 21600
start trading.scaledown_events --interval 1800
start trading.scaledown_alerts --interval 300
start trading.scaledown_filings --interval 3600
start trading.scaledown_postmortem --interval 3600
