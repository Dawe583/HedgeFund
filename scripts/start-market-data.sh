#!/bin/bash
cd /home/dawe/HedgeFund/backend || exit 1
if [ -f /tmp/hedgefund-market-data.pid ] && kill -0 "$(cat /tmp/hedgefund-market-data.pid)" 2>/dev/null; then
  exit 0
fi
set -a
. ./.env
set +a
nohup /home/dawe/.local/bin/uv run python -m trading.market_data_collector --interval 60 >> /tmp/hedgefund-market-data.log 2>&1 &
echo $! > /tmp/hedgefund-market-data.pid
