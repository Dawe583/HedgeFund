#!/bin/bash
# Keep the quant data plane current. Single instance per loop; cron every 5 minutes.
set -u
cd /home/dawe/HedgeFund/backend || exit 1
set -a
. ./.env
set +a
if ! pgrep -f "python -m quant.ingest --interval 300" >/dev/null 2>&1; then
  nohup /home/dawe/.local/bin/uv run python -m quant.ingest --interval 300 \
    >> /tmp/hedgefund-quant.log 2>&1 &
  echo $! > /tmp/hedgefund-quant.pid
fi
if ! pgrep -f "python -m quant.ingest --fast" >/dev/null 2>&1; then
  nohup /home/dawe/.local/bin/uv run python -m quant.ingest --fast --interval 60 \
    >> /tmp/hedgefund-quant-fast.log 2>&1 &
  echo $! > /tmp/hedgefund-quant-fast.pid
fi
