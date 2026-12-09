#!/bin/bash
# Install or refresh the three-book Pi release. Run on the Pi as the service
# user, after the release tree has been copied to RELEASE_DIR and uv sync has
# completed there. It centralizes state in ~/HedgeFund/backend and installs
# one supervisor per engine/agent. It never copies or edits secrets.
set -euo pipefail

RELEASE_DIR="${1:-$HOME/.local/share/hedgefund-releases/current}"
STATE_BACKEND="$HOME/HedgeFund/backend"
STATE_DOCS="$HOME/HedgeFund/docs/research"
CONFIG_DIR="$HOME/.config/hedgefund"
CENTRAL_DB="sqlite:///$STATE_BACKEND/data.db"
RESTART=1
[ "${2:-}" = "--no-restart" ] && RESTART=0

[ -x "$RELEASE_DIR/backend/.venv/bin/python" ] || {
  echo "missing $RELEASE_DIR/backend/.venv/bin/python — copy the release and run uv sync first" >&2
  exit 1
}
mkdir -p "$CONFIG_DIR" "$STATE_BACKEND/data" "$STATE_BACKEND/data-crypto" "$STATE_BACKEND/data-tradflow" "$STATE_DOCS"
touch "$STATE_DOCS/scaledown-notes.md" "$STATE_DOCS/scaledown-news.md" "$STATE_DOCS/scaledown-digest.md"

write_env() {
  local file="$1" preserve="" line key
  shift
  if [ -f "$file" ]; then
    preserve=$(grep -Ev '^(DATABASE_URL|TRADING_DATABASE_URL|TRADING_DATA_DIR|TRADING_LIVE_TRADING|TRADING_AGENTS_ENABLED|TRADING_PAPER_EQUITY_START|TRADING_PAPER_EQUITY_CURRENCY|TRADING_LEVERAGE_MAX|SCALEDOWN_)=' "$file" || true)
  fi
  {
    [ -z "$preserve" ] || printf '%s\n' "$preserve"
    for line in "$@"; do printf '%s\n' "$line"; done
  } > "$file.tmp"
  chmod 600 "$file.tmp"
  mv "$file.tmp" "$file"
}

write_env "$CONFIG_DIR/release-web.env" \
  "DATABASE_URL=$CENTRAL_DB" \
  "TRADING_DATABASE_URL=$CENTRAL_DB" \
  "TRADING_DATA_DIR=$STATE_BACKEND/data" \
  "TRADING_LIVE_TRADING=false" \
  "TRADING_PAPER_EQUITY_START=15000" \
  "TRADING_PAPER_EQUITY_CURRENCY=EUR" \
  "TRADING_LEVERAGE_MAX=8"
write_env "$CONFIG_DIR/release-main.env" \
  "TRADING_DATABASE_URL=$CENTRAL_DB" \
  "TRADING_DATA_DIR=$STATE_BACKEND/data" \
  "TRADING_LIVE_TRADING=false" \
  "TRADING_PAPER_EQUITY_START=10000" \
  "TRADING_PAPER_EQUITY_CURRENCY=EUR" \
  "TRADING_LEVERAGE_MAX=8"
write_env "$CONFIG_DIR/release-crypto.env" \
  "TRADING_DATABASE_URL=$CENTRAL_DB" \
  "TRADING_DATA_DIR=$STATE_BACKEND/data-crypto" \
  "TRADING_LIVE_TRADING=false" \
  "TRADING_PAPER_EQUITY_START=7500" \
  "TRADING_PAPER_EQUITY_CURRENCY=EUR" \
  "TRADING_LEVERAGE_MAX=8"
write_env "$CONFIG_DIR/paper-tradflow.env" \
  "TRADING_DATABASE_URL=$CENTRAL_DB" \
  "TRADING_DATA_DIR=$STATE_BACKEND/data-tradflow" \
  "TRADING_LIVE_TRADING=false" \
  "TRADING_AGENTS_ENABLED=false" \
  "TRADING_PAPER_EQUITY_START=7500" \
  "TRADING_PAPER_EQUITY_CURRENCY=EUR" \
  "TRADING_LEVERAGE_MAX=8"
write_env "$CONFIG_DIR/release-scaledown.env" \
  "SCALEDOWN_DATA_DIR=$STATE_BACKEND/data" \
  "SCALEDOWN_RESEARCH_DB=$STATE_BACKEND/data/research.db" \
  "SCALEDOWN_APP_DB=$STATE_BACKEND/data.db" \
  "SCALEDOWN_NOTES=$STATE_DOCS/scaledown-notes.md" \
  "SCALEDOWN_NEWS_NOTES=$STATE_DOCS/scaledown-news.md" \
  "SCALEDOWN_DIGEST_NOTES=$STATE_DOCS/scaledown-digest.md"

unit() {
  local name="$1" execstart="$2" envfile="$3"
  cat <<UNIT | sudo install -m 644 /dev/stdin "/etc/systemd/system/$name"
[Unit]
Description=HedgeFund ${name#hedgefund-}
After=network-online.target
Wants=network-online.target

[Service]
User=$USER
WorkingDirectory=$RELEASE_DIR/backend
EnvironmentFile=-$STATE_BACKEND/.env
EnvironmentFile=$envfile
ExecStart=$execstart
Restart=always
RestartSec=15
TimeoutStopSec=60

[Install]
WantedBy=multi-user.target
UNIT
}

PY="$RELEASE_DIR/backend/.venv/bin/python"
unit hedgefund-web.service "$PY -m uvicorn app.main:app --host 0.0.0.0 --port 5830 --no-access-log" "$CONFIG_DIR/release-web.env"
unit hedgefund-engine.service "$PY -m trading.desk.runner --venue hyperliquid" "$CONFIG_DIR/release-main.env"
unit hedgefund-engine-crypto.service "$PY -m trading.desk.runner --venue hyperliquid" "$CONFIG_DIR/release-crypto.env"

scaledown_unit() {
  local name="$1" module="$2" interval="$3"
  cat <<UNIT | sudo install -m 644 /dev/stdin "/etc/systemd/system/$name"
[Unit]
Description=HedgeFund ScaleDown ${name#hedgefund-scaledown-}
After=network-online.target
Wants=network-online.target

[Service]
User=$USER
WorkingDirectory=$RELEASE_DIR/backend
EnvironmentFile=-$STATE_BACKEND/.env
EnvironmentFile=$CONFIG_DIR/release-scaledown.env
ExecStart=$PY -m trading.$module --interval $interval
Restart=always
RestartSec=30
StandardOutput=journal
StandardError=journal
MemoryMax=512M
Nice=10

[Install]
WantedBy=multi-user.target
UNIT
}
scaledown_unit hedgefund-scaledown-research.service scaledown_research 900
scaledown_unit hedgefund-scaledown-news.service scaledown_news_watch 1800
scaledown_unit hedgefund-scaledown-alerts.service scaledown_alerts 300
scaledown_unit hedgefund-scaledown-digest.service scaledown_digest 21600
scaledown_unit hedgefund-scaledown-events.service scaledown_events 1800
scaledown_unit hedgefund-scaledown-filings.service scaledown_filings 3600
scaledown_unit hedgefund-scaledown-postmortem.service scaledown_postmortem 3600

mkdir -p "$HOME/.config/systemd/user"
cat > "$HOME/.config/systemd/user/hedgefund-engine-tradflow.service" <<UNIT
[Unit]
Description=HedgeFund traditional order-flow experiment (paper only)

[Service]
WorkingDirectory=$RELEASE_DIR/backend
EnvironmentFile=$STATE_BACKEND/.env
EnvironmentFile=$CONFIG_DIR/paper-tradflow.env
ExecStart=$PY -m trading.desk.runner --venue hyperliquid
Restart=always
RestartSec=15
KillMode=mixed
TimeoutStopSec=60

[Install]
WantedBy=default.target
UNIT

sudo systemctl daemon-reload
systemctl --user daemon-reload

if [ "$RESTART" = 1 ]; then
  python3 - <<'PY'
import os, signal, time
pids=[]
for name in os.listdir('/proc'):
    if not name.isdigit(): continue
    pid=int(name)
    try:
        cmd=open(f'/proc/{pid}/cmdline','rb').read().decode(errors='ignore')
        cwd=os.readlink(f'/proc/{pid}/cwd')
    except Exception: continue
    if 'trading.scaledown_' in cmd and cwd == os.path.expanduser('~/HedgeFund/backend'):
        pids.append(pid)
for pid in pids:
    try: os.kill(pid, signal.SIGTERM)
    except ProcessLookupError: pass
if pids:
    time.sleep(2)
print('old-scaledown-stopped=' + (','.join(map(str,pids)) or 'none'))
PY
  sudo systemctl enable --now hedgefund-web hedgefund-engine hedgefund-engine-crypto \
    hedgefund-scaledown-research hedgefund-scaledown-news hedgefund-scaledown-alerts \
    hedgefund-scaledown-digest hedgefund-scaledown-events hedgefund-scaledown-filings \
    hedgefund-scaledown-postmortem
  systemctl --user enable --now hedgefund-engine-tradflow
  sudo systemctl restart hedgefund-web hedgefund-engine hedgefund-engine-crypto
  systemctl --user restart hedgefund-engine-tradflow
fi

echo "installed release $RELEASE_DIR"
echo "verify: curl -fsS http://localhost:5830/api/health"
echo "verify: for b in main crypto tradflow; do curl -fsS \"http://localhost:5830/api/trading/status?book=\$b\"; done"
