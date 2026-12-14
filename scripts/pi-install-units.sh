#!/bin/bash
# Install the committed systemd units onto this Pi. Deploy/rsync updates
# ~/HedgeFund/deploy/systemd/ only — this is what lands that change in
# /etc/systemd/system (user/home rewrite for non-owner installs, the
# ExecStart uv path when uv lives elsewhere), then daemon-reload.
# Enable/restart stays with the caller: bootstrap enables on first boot,
# deploy restarts in its own verified order.
# Requires passwordless sudo (the Pi's default) — same as pi-bootstrap.sh.
set -euo pipefail

REPO="${1:-$HOME/HedgeFund}"
units_dir="$REPO/deploy/systemd"
[ -d "$units_dir" ] || { echo "$units_dir missing — incomplete checkout?" >&2; exit 1; }

USER_NAME="$(id -un)"
HOME_DIR="$HOME"
tmpd=$(mktemp -d)
trap 'rm -rf "$tmpd"' EXIT
for f in hedgefund-web.service hedgefund-engine.service hedgefund-market-data.service hedgefund-predictions.service hedgefund-predictions.timer hedgefund-alerts.service hedgefund-alerts.timer hedgefund-sync.service hedgefund-snapshots.service hedgefund-backup.service hedgefund-backup.timer hedgefund-paper-backup.service hedgefund-paper-backup.timer hedgefund-ops-check.service hedgefund-ops-check.timer hedgefund-carry-paper.service hedgefund-carry-paper.timer hedgefund-validate-grid.service hedgefund-validate-grid.timer hedgefund-feed-watchdog.service hedgefund-feed-watchdog.timer; do
  if [ "$USER_NAME" = dawe ] && [ "$HOME_DIR" = /home/dawe ]; then
    cp "$units_dir/$f" "$tmpd/$f"
  else
    # One user, one home: rewrite both. The committed units carry the
    # owner's (dawe); this is a substitution, not templating.
    sed -e "s/User=dawe/User=$USER_NAME/" \
        -e "s|/home/dawe|$HOME_DIR|g" \
        "$units_dir/$f" > "$tmpd/$f"
  fi
done
sudo -n install -m 644 "$tmpd"/*.service "$tmpd"/*.timer /etc/systemd/system/

# uv path: the units hardcode ~/.local/bin/uv for the owner. If uv landed
# somewhere else (already-installed system uv), rewrite ExecStart now.
uv_path=$(command -v uv || true)
if [ -n "$uv_path" ]; then
  for unit in hedgefund-web.service hedgefund-engine.service hedgefund-market-data.service hedgefund-predictions.service hedgefund-alerts.service hedgefund-sync.service hedgefund-paper-backup.service hedgefund-carry-paper.service; do
    if ! grep -q "$uv_path" "/etc/systemd/system/$unit"; then
      sudo -n sed -i "s|/home/[^/]*/.local/bin/uv|$uv_path|" "/etc/systemd/system/$unit"
      echo "   ($unit: uv path rewritten to $uv_path)"
    fi
  done
fi

sudo -n systemctl daemon-reload
echo "units installed from $units_dir"
