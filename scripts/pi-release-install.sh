#!/bin/bash
# Install or refresh the three-book Pi release. Run on the Pi as the service
# user (NOT as root — the script sudo-internally), after the release tree has
# been copied and uv sync has completed in its backend/. It centralizes state
# in ~/HedgeFund/backend, installs one supervisor per engine/agent/data-plane
# loop, and serves the research portal on localhost:5831. It never copies or
# edits secrets.
set -euo pipefail

# Hard root guard (incident 2026-12-10): run as root once and every unit
# lands in /root with User=root — nothing fails loudly, the desk just runs
# wrong. The service user runs this script; it sudo-internally.
if [ "$(id -u)" -eq 0 ]; then
  echo "pi-release-install: refusing to run as root — run it as the service user; the script sudo-internally" >&2
  exit 1
fi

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
  local file="$1" preserve="" line
  shift
  if [ -f "$file" ]; then
    preserve=$(grep -Ev '^(DATABASE_URL|TRADING_DATABASE_URL|TRADING_DATA_DIR|TRADING_RESEARCH_DB|TRADING_LIVE_TRADING|TRADING_AGENTS_ENABLED|TRADING_PAPER_EQUITY_START|TRADING_PAPER_EQUITY_CURRENCY|TRADING_LEVERAGE_MAX|SCALEDOWN_|QUANT_DB|MARKET_DATA_DB|PYTHONUNBUFFERED)=' "$file" || true)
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
  "TRADING_RESEARCH_DB=$STATE_BACKEND/data/research.db" \
  "QUANT_DB=$STATE_BACKEND/data/quant_data.db" \
  "MARKET_DATA_DB=$STATE_BACKEND/data/market_data.db" \
  "TRADING_LIVE_TRADING=false" \
  "TRADING_PAPER_EQUITY_START=15000" \
  "TRADING_PAPER_EQUITY_CURRENCY=USD" \
  "TRADING_LEVERAGE_MAX=8" \
  "PYTHONUNBUFFERED=1"
write_env "$CONFIG_DIR/release-main.env" \
  "TRADING_DATABASE_URL=$CENTRAL_DB" \
  "TRADING_DATA_DIR=$STATE_BACKEND/data" \
  "QUANT_DB=$STATE_BACKEND/data/quant_data.db" \
  "MARKET_DATA_DB=$STATE_BACKEND/data/market_data.db" \
  "TRADING_LIVE_TRADING=false" \
  "TRADING_PAPER_EQUITY_START=10000" \
  "TRADING_PAPER_EQUITY_CURRENCY=USD" \
  "TRADING_LEVERAGE_MAX=8" \
  "PYTHONUNBUFFERED=1"
write_env "$CONFIG_DIR/release-crypto.env" \
  "TRADING_DATABASE_URL=$CENTRAL_DB" \
  "TRADING_DATA_DIR=$STATE_BACKEND/data-crypto" \
  "QUANT_DB=$STATE_BACKEND/data/quant_data.db" \
  "MARKET_DATA_DB=$STATE_BACKEND/data/market_data.db" \
  "TRADING_LIVE_TRADING=false" \
  "TRADING_PAPER_EQUITY_START=7500" \
  "TRADING_PAPER_EQUITY_CURRENCY=USD" \
  "TRADING_LEVERAGE_MAX=8" \
  "PYTHONUNBUFFERED=1"
write_env "$CONFIG_DIR/paper-tradflow.env" \
  "TRADING_DATABASE_URL=$CENTRAL_DB" \
  "TRADING_DATA_DIR=$STATE_BACKEND/data-tradflow" \
  "QUANT_DB=$STATE_BACKEND/data/quant_data.db" \
  "MARKET_DATA_DB=$STATE_BACKEND/data/market_data.db" \
  "TRADING_LIVE_TRADING=false" \
  "TRADING_AGENTS_ENABLED=false" \
  "TRADING_PAPER_EQUITY_START=7500" \
  "TRADING_PAPER_EQUITY_CURRENCY=USD" \
  "TRADING_LEVERAGE_MAX=8" \
  "PYTHONUNBUFFERED=1"
write_env "$CONFIG_DIR/release-scaledown.env" \
  "SCALEDOWN_DATA_DIR=$STATE_BACKEND/data" \
  "SCALEDOWN_RESEARCH_DB=$STATE_BACKEND/data/research.db" \
  "SCALEDOWN_APP_DB=$STATE_BACKEND/data.db" \
  "SCALEDOWN_NOTES=$STATE_DOCS/scaledown-notes.md" \
  "SCALEDOWN_NEWS_NOTES=$STATE_DOCS/scaledown-news.md" \
  "SCALEDOWN_DIGEST_NOTES=$STATE_DOCS/scaledown-digest.md" \
  "PYTHONUNBUFFERED=1"
write_env "$CONFIG_DIR/release-quant.env" \
  "QUANT_DB=$STATE_BACKEND/data/quant_data.db" \
  "MARKET_DATA_DB=$STATE_BACKEND/data/market_data.db" \
  "PYTHONUNBUFFERED=1"

PY="$RELEASE_DIR/backend/.venv/bin/python"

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
Environment=PYTHONUNBUFFERED=1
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

unit hedgefund-web.service "$PY -m uvicorn app.main:app --host 0.0.0.0 --port 5830 --no-access-log" "$CONFIG_DIR/release-web.env"
unit hedgefund-engine.service "$PY -m trading.desk.runner --venue hyperliquid --research-db $STATE_BACKEND/data/research.db" "$CONFIG_DIR/release-main.env"
unit hedgefund-engine-crypto.service "$PY -m trading.desk.runner --venue hyperliquid --research-db $STATE_BACKEND/data/research.db" "$CONFIG_DIR/release-crypto.env"
unit hedgefund-quant-ingest.service "$PY -m quant.ingest --interval 300" "$CONFIG_DIR/release-quant.env"
unit hedgefund-quant-ingest-fast.service "$PY -m quant.ingest --fast --interval 60" "$CONFIG_DIR/release-quant.env"
unit hedgefund-market-data.service "$PY -m trading.market_data_collector --interval 60" "$CONFIG_DIR/release-quant.env"

# Nightly evidence production: refresh public tapes and write validation
# verdicts into the central application database. This is research-only —
# it never registers, promotes, or trades a strategy.
cat <<UNIT | sudo install -m 644 /dev/stdin /etc/systemd/system/hedgefund-validate-grid.service
[Unit]
Description=HedgeFund nightly validation grid
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
User=$USER
WorkingDirectory=$RELEASE_DIR
ExecStart=$RELEASE_DIR/scripts/pi-validate-grid.sh "$RELEASE_DIR/backend"
TimeoutStartSec=6h
Nice=10
IOSchedulingClass=idle
UNIT
cat <<UNIT | sudo install -m 644 /dev/stdin /etc/systemd/system/hedgefund-validate-grid.timer
[Unit]
Description=HedgeFund nightly validation grid timer

[Timer]
OnCalendar=*-*-* 02:20:00 UTC
Persistent=true

[Install]
WantedBy=timers.target
UNIT

# Feed evidence is runner-written into each book, exposed read-only by the
# API, and acted on only after staleness persists across two checks. The
# watchdog kills the paper engine process; systemd's ordinary restart policy
# is still the single restarter.
cat <<UNIT | sudo install -m 644 /dev/stdin /etc/systemd/system/hedgefund-feed-watchdog.service
[Unit]
Description=HedgeFund feed staleness watchdog check

[Service]
Type=oneshot
User=$USER
ExecStart=$RELEASE_DIR/scripts/pi-feed-watchdog.sh
TimeoutStartSec=90
UNIT
cat <<UNIT | sudo install -m 644 /dev/stdin /etc/systemd/system/hedgefund-feed-watchdog.timer
[Unit]
Description=HedgeFund feed staleness watchdog timer

[Timer]
OnBootSec=10min
OnUnitActiveSec=5min
Persistent=true

[Install]
WantedBy=timers.target
UNIT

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
Environment=PYTHONUNBUFFERED=1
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

# Run the sidecar-aware backup from the release, not the mutable state checkout.
cat <<UNIT | sudo install -m 644 /dev/stdin /etc/systemd/system/hedgefund-paper-backup.service
[Unit]
Description=Local SQLite snapshots for all HedgeFund paper books

[Service]
Type=oneshot
User=$USER
UMask=0077
Nice=19
IOSchedulingClass=idle
WorkingDirectory=$RELEASE_DIR/backend
ExecStart=$PY -m app.backup --rotate-paper $HOME/hedgefund-paper-backups $STATE_BACKEND
TimeoutStartSec=300
UNIT
sudo install -m 644 "$RELEASE_DIR/deploy/systemd/hedgefund-paper-backup.timer" /etc/systemd/system/

# Carry experiment: one keyless public-data paper tick per timer pass. The
# book state lives in the central state root, never in the immutable release.
cat <<UNIT | sudo install -m 644 /dev/stdin /etc/systemd/system/hedgefund-carry-paper.service
[Unit]
Description=HedgeFund Hyperliquid carry paper tick
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
User=$USER
WorkingDirectory=$RELEASE_DIR/backend
Environment=PYTHONUNBUFFERED=1
Environment=TRADING_DATA_DIR=$STATE_BACKEND/data
EnvironmentFile=-$STATE_BACKEND/.env
ExecStart=/bin/sh -c 'if [ ! -f $STATE_BACKEND/data/carry-paper/book.db ]; then $PY -m scripts.carry_paper_tick --path $STATE_BACKEND/data/carry-paper/book.db init --symbol BTCUSDT --quantity 0.01 --risk-profile crypto_high_risk --perp-leverage 2 --maintenance-margin-rate 0.05 --cash-hurdle-apr 0.04 --perp-venue hyperliquid; fi; $PY -m scripts.carry_paper_tick --path $STATE_BACKEND/data/carry-paper/book.db tick --enter --require-perp-venue hyperliquid'
TimeoutStartSec=120
UNIT
sudo install -m 644 "$RELEASE_DIR/deploy/systemd/hedgefund-carry-paper.timer" /etc/systemd/system/

# Research portal: static build from central docs+ledger, served on 5831.
cat <<UNIT | sudo install -m 644 /dev/stdin /etc/systemd/system/hedgefund-portal-build.service
[Unit]
Description=HedgeFund research portal build

[Service]
User=$USER
Type=oneshot
WorkingDirectory=$RELEASE_DIR
Environment=PYTHONUNBUFFERED=1
Environment=PORTAL_DOCS=$STATE_DOCS
Environment=PORTAL_LEDGER_DB=$STATE_BACKEND/data/research.db
ExecStart=/usr/bin/python3 $RELEASE_DIR/portal/build.py
UNIT
cat <<UNIT | sudo install -m 644 /dev/stdin /etc/systemd/system/hedgefund-portal-build.timer
[Unit]
Description=HedgeFund research portal rebuild

[Timer]
OnBootSec=5min
OnUnitActiveSec=30min

[Install]
WantedBy=timers.target
UNIT
cat <<UNIT | sudo install -m 644 /dev/stdin /etc/systemd/system/hedgefund-portal.service
[Unit]
Description=HedgeFund research portal (static, localhost:5831)
After=network.target

[Service]
User=$USER
ExecStart=/usr/bin/python3 -m http.server 5831 --bind 0.0.0.0 --directory $RELEASE_DIR/portal/dist
Restart=always
RestartSec=15

[Install]
WantedBy=multi-user.target
UNIT

mkdir -p "$HOME/.config/systemd/user"
cat > "$HOME/.config/systemd/user/hedgefund-engine-tradflow.service" <<UNIT
[Unit]
Description=HedgeFund traditional order-flow experiment (paper only)

[Service]
WorkingDirectory=$RELEASE_DIR/backend
Environment=PYTHONUNBUFFERED=1
EnvironmentFile=$STATE_BACKEND/.env
EnvironmentFile=$CONFIG_DIR/paper-tradflow.env
ExecStart=$PY -m trading.desk.runner --venue hyperliquid --research-db $STATE_BACKEND/data/research.db
Restart=always
RestartSec=15
KillMode=mixed
TimeoutStopSec=60

[Install]
WantedBy=default.target
UNIT

sudo systemctl daemon-reload
systemctl --user daemon-reload 2>/dev/null || XDG_RUNTIME_DIR=/run/user/$(id -u) systemctl --user daemon-reload

if [ "$RESTART" = 1 ]; then
  # Retire cron launchers the systemd units replace (idempotent commenting).
  crontab -l 2>/dev/null | sed \
    -e "s|^\(@reboot $HOME/HedgeFund/scripts/start-scaledown-p1.sh\)|# disabled-by-systemd \1|" \
    -e "s|^\(\*/5 \* \* \* \* $HOME/HedgeFund/scripts/start-scaledown-p1.sh\)|# disabled-by-systemd \1|" \
    -e "s|^\(@reboot $HOME/HedgeFund/scripts/start-quant.sh\)|# disabled-by-systemd \1|" \
    -e "s|^\(\*/5 \* \* \* \* $HOME/HedgeFund/scripts/start-quant.sh\)|# disabled-by-systemd \1|" \
    -e "s|^\(@reboot $HOME/HedgeFund/scripts/start-market-data.sh\)|# disabled-by-systemd \1|" \
    -e "s|^\(\*/5 \* \* \* \* $HOME/HedgeFund/scripts/start-market-data.sh\)|# disabled-by-systemd \1|" \
    | crontab - 2>/dev/null || true
  # Stop loose copies running from the old checkout (systemd takes over).
  python3 - <<'PYEOF'
import os, signal, time
pats = ('trading.scaledown_', 'quant.ingest', 'market_data_collector')
pids=[]
for name in os.listdir('/proc'):
    if not name.isdigit(): continue
    pid=int(name)
    try:
        cmd=open(f'/proc/{pid}/cmdline','rb').read().decode(errors='ignore')
        cwd=os.readlink(f'/proc/{pid}/cwd')
    except Exception: continue
    if any(p in cmd for p in pats) and 'HedgeFund/backend' in cwd and '.local/share' not in cwd:
        pids.append(pid)
for pid in pids:
    try: os.kill(pid, signal.SIGTERM)
    except ProcessLookupError: pass
if pids: time.sleep(2)
print('loose-copies-stopped=' + (','.join(map(str,pids)) or 'none'))
PYEOF
  sudo systemctl enable --now hedgefund-web hedgefund-engine hedgefund-engine-crypto \
    hedgefund-quant-ingest hedgefund-quant-ingest-fast hedgefund-market-data \
    hedgefund-scaledown-research hedgefund-scaledown-news hedgefund-scaledown-alerts \
    hedgefund-scaledown-digest hedgefund-scaledown-events hedgefund-scaledown-filings \
    hedgefund-scaledown-postmortem hedgefund-portal hedgefund-portal-build.timer hedgefund-paper-backup.timer \
    hedgefund-validate-grid.timer hedgefund-feed-watchdog.timer
  systemctl --user enable --now hedgefund-engine-tradflow 2>/dev/null || \
    XDG_RUNTIME_DIR=/run/user/$(id -u) systemctl --user enable --now hedgefund-engine-tradflow
  sudo systemctl restart hedgefund-web hedgefund-engine hedgefund-engine-crypto \
    hedgefund-quant-ingest hedgefund-quant-ingest-fast hedgefund-market-data
  XDG_RUNTIME_DIR=${XDG_RUNTIME_DIR:-/run/user/$(id -u)} systemctl --user restart hedgefund-engine-tradflow
  sudo systemctl start hedgefund-portal-build.service || true
fi

echo "installed release $RELEASE_DIR"
echo "verify: curl -fsS http://localhost:5830/api/health"
echo "verify: curl -fsS http://localhost:5830/api/quant/status"
echo "verify: curl -fsS -o /dev/null -w '%{http_code}' http://localhost:5831/"
echo "carry paper timer installed but disabled; opt in explicitly with: sudo systemctl enable --now hedgefund-carry-paper.timer"
