#!/usr/bin/env bash
# Portable foreground/backup launcher for hosts that do not use the systemd
# unit. The Pi's normal path is hedgefund-market-data.service; this script is
# for manual runs and keeps its pid/log in backend/data so /tmp cleanup cannot
# lose the evidence.
set -euo pipefail
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$root/backend"
mkdir -p data
pidfile="data/market-data.pid"
if [ -f "$pidfile" ] && kill -0 "$(cat "$pidfile")" 2>/dev/null; then
  exit 0
fi
set -a
[ ! -f ./.env ] || . ./.env
set +a
nohup uv run python -m trading.market_data_collector --interval "${MARKET_DATA_INTERVAL:-60}" --base-url "${MARKET_DATA_API_BASE:-http://127.0.0.1:5830}" >> data/market-data.log 2>&1 &
echo $! > "$pidfile"
