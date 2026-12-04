#!/bin/bash
# Keep the quant data plane current. Single instance; cron calls every 5 minutes.
set -u
cd /home/dawe/HedgeFund/backend || exit 1
set -a
. ./.env
set +a
if pgrep -f "python -m quant.ingest" >/dev/null 2>&1; then
  exit 0
fi
nohup /home/dawe/.local/bin/uv run python -m quant.ingest --interval 300 \
  >> /tmp/hedgefund-quant.log 2>&1 &
echo $! > /tmp/hedgefund-quant.pid
