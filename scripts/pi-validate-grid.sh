#!/bin/bash
# Nightly validation grid: every research bot against the crypto majors on
# the 4h frame. Verdicts land in the app db (the dashboard reads them) and
# the ledger path stays exactly as the validation gate writes it. Designed
# for cron on the Pi; safe to re-run — the gate's idempotence is upstream.
set -u
BACKEND="${1:-$HOME/.local/share/hedgefund-releases/current/backend}"
STATE="$HOME/HedgeFund/backend"
cd "$BACKEND" || exit 1
PY="$BACKEND/.venv/bin/python"
[ -x "$PY" ] || PY="$(command -v python3)"
RDB="sqlite:///$STATE/data/research.db"
ADB="sqlite:///$STATE/data.db"
echo "=== grid $(date -u) ==="
# freshness first — validating a frozen tape measures nothing
for sym in BTCUSDT ETHUSDT SOLUSDT; do
  timeout 600 "$PY" -m trading.research ingest --symbol "$sym" --timeframe 4h --days 30 --db "$RDB" 2>/dev/null | tail -1
  timeout 600 "$PY" -m trading.research ingest-funding --symbol "$sym" --days 30 --db "$RDB" 2>/dev/null | tail -1
done
for bot in scalp hft meanrev breakout tradflow rustquant modeldecision fundingcarry; do
  for sym in BTCUSDT ETHUSDT SOLUSDT; do
    tf=4h; [ "$bot" = fundingcarry ] && tf=1h
    echo "--- validate $bot $sym $tf $(date -u +%H:%M) ---"
    timeout 1200 "$PY" -m trading.research validate --bot "$bot" --symbol "$sym" --timeframe "$tf" \
      --db "$RDB" --app-db "$ADB" 2>/dev/null | grep -iE "verdict|validated|rejected" | tail -1
  done
done
echo "=== grid-done $(date -u) ==="
