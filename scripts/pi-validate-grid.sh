#!/bin/bash
# Nightly validation grid: crypto majors and the HIP-3 order-flow universe.
# Verdicts land in the app db (the dashboard reads them) and
# the ledger path stays exactly as the validation gate writes it. Designed
# for cron on the Pi; safe to re-run — the gate's idempotence is upstream.
set -uo pipefail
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
  for tf in 1h 4h; do
    timeout 600 "$PY" -m trading.research ingest --symbol "$sym" --timeframe "$tf" --days 30 --db "$RDB" | tail -1 || exit 1
  done
  timeout 600 "$PY" -m trading.research ingest-funding --symbol "$sym" --days 30 --db "$RDB" | tail -1 || exit 1
done
echo "--- validate grid $(date -u +%H:%M) ---"
status=0
timeout 7200 "$PY" -m trading.research validate-grid \
  --bots scalp,hft,meanrev,breakout,rustquant,fundingcarry,modeldecision \
  --symbols BTCUSDT,ETHUSDT,SOLUSDT \
  --timeframe 4h \
  --bot-timeframe fundingcarry=1h \
  --db "$RDB" --app-db "$ADB" || status=$?
# Signed order flow is collected for HIP-3, not the Binance majors.
timeout 900 "$PY" ../scripts/collect_trad_asset_quant.py --days 30 \
  --db "$STATE/data/research.db" || status=$?
timeout 1200 "$PY" -m trading.research validate-grid --bots tradflow \
  --symbols xyz:GOLD,xyz:SILVER,xyz:XYZ100 --timeframe 1h \
  --db "$RDB" --app-db "$ADB" || status=$?
echo "=== grid-done status=$status $(date -u) ==="
exit "$status"
