#!/bin/bash
# Pi bootstrap — first install on a fresh Pi, run ON THE PI:
#
#   bash ~/HedgeFund/scripts/pi-bootstrap.sh
#
# (Getting the repo onto a virgin Pi is the Mac-side half: ssh-copy-id onto
# the Pi once, then `scripts/deploy-pi.sh` rsyncs the tree — or, before any
# deploy has ever run, rsync it by hand with the same filter. The drill in
# docs/design/deployment-and-access.md §7 is the prose version of this
# script; where the two ever disagree, this script is what ran.)
#
# What it does — everything reversible, everything idempotent:
#   1. Verifies the hard requirements: 64-bit OS, glibc >= 2.35 (§1: without
#      both, nautilus_trader cannot install at all — the wheel is
#      manylinux_2_35_aarch64, measured on PyPI 2026-11-25).
#   2. Installs what is missing and installable without judgment calls:
#      uv (astral.sh installer), rsync/curl/git via apt when absent.
#   3. uv sync in backend/.
#   4. Writes backend/.env from .env.example if none exists, chmod 600 (§6 —
#      then says, loudly, that the keys inside are empty).
#   5. Installs the systemd units (rewriting the user/home if the Pi's user
#      is not dawe — the committed units carry the owner's), the journald
#      cap drop-in, enables and starts services + timers.
#   6. Node 22: checked, reported, NOT auto-installed — §9's pipeline means
#      the Pi never builds the frontend, so Node is only for the manual
#      fallback of building on the Pi (and §7's drill lists it for the Mac
#      degradation host, where install is trivial). Installing a runtime
#      nothing uses is exactly the fat these units trimmed.
#   7. Ends with the manual-remainder list: tailscale auth, key expiry,
#      ssh keys toward the Mac for backup push, SD-card measures (§8) that
#      need fstab/dphys judgment.
#
# Safe to re-run: every step checks before doing.

set -uo pipefail
export PATH="$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin"

REPO="$HOME/HedgeFund"
USER_NAME=$(id -un)
HOME_DIR=$HOME

say()  { echo; echo "== $*"; }
ok()   { echo "   ok: $*"; }
warn() { echo "   !! $*"; }
die()  { echo; echo "BOOTSTRAP REFUSED: $*" >&2; exit 1; }

manual=()   # the running list of what only a human can finish
note() { manual+=("$1"); }

# --- 0. sanity ---------------------------------------------------------------
[ -d "$REPO/backend" ] || die "$REPO/backend does not exist — rsync or clone the repo first (from the Mac: scripts/deploy-pi.sh does it, or rsync -a --filter='. scripts/pi-rsync-filter.txt' HedgeFund/ pi:HedgeFund/)"
command -v sudo >/dev/null 2>&1 || die "sudo is missing — the units install system-wide"
sudo -n true 2>/dev/null || die "sudo -n fails (needs a password). Run 'sudo true' once interactively and re-run, or make peace with typing it — the deploy script later needs passwordless sudo for restarts (Raspberry Pi OS default user has it)."
command -v systemctl >/dev/null 2>&1 || die "no systemd — this host is not the Pi the design targets (on the Mac degradation host, §7 says launchd instead; that port is not written yet)"

say "1/7 hard requirements: 64-bit OS, glibc >= 2.35"
arch=$(uname -m)
[ "$arch" = aarch64 ] || die "uname -m is '$arch', not aarch64 — a 32-bit install cannot run the trading kernel at all (§1). Re-flash 64-bit Raspberry Pi OS bookworm or later; there is no fix short of that."
glibc=$(ldd --version 2>/dev/null | head -1 | grep -o '[0-9][0-9.]*$' | head -1)
major=${glibc%%.*}; minor=$(printf '%s' "$glibc" | cut -d. -f2)
if [ "${major:-0}" -gt 2 ] || { [ "${major:-0}" -eq 2 ] && [ "${minor:-0}" -ge 35 ]; }; then
  ok "aarch64, glibc $glibc — nautilus_trader wheels install here"
else
  die "glibc $glibc is older than 2.35 — the manylinux_2_35_aarch64 wheels will not install. Raspberry Pi OS bookworm or Ubuntu 22.04+ is the floor (§1)."
fi

say "2/7 base tooling"
if ! command -v rsync >/dev/null 2>&1 || ! command -v curl >/dev/null 2>&1 || ! command -v git >/dev/null 2>&1; then
  echo "   installing rsync/curl/git via apt"
  sudo apt-get install -y -q rsync curl git || die "apt install failed — network? Fix and re-run."
fi
ok "rsync, curl, git present"
if command -v uv >/dev/null 2>&1; then
  ok "uv present ($(uv --version 2>/dev/null | head -1))"
else
  echo "   installing uv (astral.sh installer, into ~/.local/bin)"
  curl -fsSL https://astral.sh/uv/install.sh | sh || die "uv install failed — network? Fix and re-run."
  hash -r
  command -v uv >/dev/null 2>&1 || die "uv installed but not on PATH — open a new shell or export PATH=\"$HOME/.local/bin:\$PATH\""
  ok "uv installed"
fi

say "3/7 backend dependencies (uv sync — minutes on first boot, cached after)"
(cd "$REPO/backend" && uv sync) || die "uv sync failed — read the error above; network or the glibc check would be the usual suspects"
ok "uv sync done"
mkdir -p "$REPO/backend/data"   # runtime scratch — never rsynced (see pi-rsync-filter.txt), recreated here empty

say "4/7 env file (§6: one file, chmod 600, owned by the service user)"
if [ -f "$REPO/backend/.env" ]; then
  ok "backend/.env exists ($(stat -c %a "$REPO/backend/.env" 2>/dev/null || echo '?') permissions — 600 expected)"
  perm=$(stat -c %a "$REPO/backend/.env" 2>/dev/null || echo 600)
  [ "$perm" = 600 ] || { chmod 600 "$REPO/backend/.env"; echo "   (permissions corrected to 600)"; }
else
  cp "$REPO/backend/.env.example" "$REPO/backend/.env"
  chmod 600 "$REPO/backend/.env"
  ok "backend/.env written from .env.example, chmod 600"
  note "fill in backend/.env: OPENROUTER_API_KEY (openrouter.ai/keys), TRADING_ENGINE_TOKEN (openssl rand -hex 32), HEDGEFUND_BACKUP_DEST (the Mac, e.g. $(id -un)@<mac-tailnet-name>:HedgeFund-backups/) — then restart: sudo systemctl restart hedgefund-web hedgefund-engine"
fi

say "5/7 systemd units + journald cap"
units_dir="$REPO/deploy/systemd"
[ -d "$units_dir" ] || die "$units_dir missing — incomplete checkout?"
tmpd=$(mktemp -d)
for f in hedgefund-web.service hedgefund-engine.service hedgefund-backup.service hedgefund-backup.timer hedgefund-ops-check.service hedgefund-ops-check.timer; do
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
sudo install -m 644 "$tmpd"/*.service "$tmpd"/*.timer /etc/systemd/system/
rm -rf "$tmpd"

# journald: capped, persistent (§5/§8 — the first SD-write measure)
sudo install -d -m 755 /etc/systemd/journald.conf.d
sudo install -m 644 "$units_dir/journald-hedgefund.conf" /etc/systemd/journald.conf.d/hedgefund.conf
sudo mkdir -p /var/log/journal
sudo systemd-tmpfiles --create --prefix /var/log/journal 2>/dev/null || true
sudo systemctl restart systemd-journald
ok "journald capped at 100M, persistent"

# uv path: the units hardcode ~/.local/bin/uv for the owner. If uv landed
# somewhere else (already-installed system uv), rewrite ExecStart now.
uv_path=$(command -v uv)
for unit in hedgefund-web.service hedgefund-engine.service; do
  if ! grep -q "$uv_path" "/etc/systemd/system/$unit"; then
    sudo sed -i "s|/home/[^/]*/.local/bin/uv|$uv_path|" "/etc/systemd/system/$unit"
    echo "   ($unit: uv path rewritten to $uv_path)"
  fi
done

sudo systemctl daemon-reload
sudo systemctl enable hedgefund-web.service hedgefund-engine.service hedgefund-backup.timer hedgefund-ops-check.timer
sudo systemctl restart hedgefund-web.service hedgefund-engine.service
sudo systemctl start hedgefund-backup.timer hedgefund-ops-check.timer
ok "units enabled: web + engine restart on boot, backup every 15 min, ops check hourly"
echo "   (the ops-check timer is installed NOW — §5's ScalpFX lesson: 'deferred to a maintenance window' means never)"

say "6/7 node (checked, not installed)"
if command -v node >/dev/null 2>&1; then
  nodev=$(node --version 2>/dev/null)
  case "$nodev" in
    v2[2-9]*|v[3-9]*) ok "node $nodev present — the manual on-Pi build fallback works" ;;
    *) warn "node $nodev present but §7 asks 22 — fine: the Pi never builds the frontend in the normal pipeline (§9); upgrade only if you ever need the manual fallback" ;;
  esac
else
  warn "node absent — correct for the normal pipeline (the artifact travels, §9). If you ever need to build ON the Pi: install Node 22 LTS (nodesource or nvm). Not a bootstrap failure."
fi

say "7/7 first verification"
sleep 3
if curl -fsS -m 8 "http://localhost:5830/api/health" >/dev/null 2>&1; then
  ok "/api/health answers on :5830"
else
  warn "/api/health not answering yet — check: journalctl -u hedgefund-web -n 30 --no-pager"
fi
state=$(systemctl is-active hedgefund-engine 2>/dev/null || echo unknown)
echo "   hedgefund-engine: $state (heartbeat freshness is the ops check's job; first rows take a boot cycle)"

# --- the human remainder ------------------------------------------------------
echo
echo "================================================================"
echo "bootstrap done. What remains is the part only a human can do:"
echo "================================================================"
printf ' - %s\n' "${manual[@]:-nothing env-related}"
cat <<'EOF'
 - tailscale:  curl -fsSL https://tailscale.com/install.sh | sh && sudo tailscale up
   (the auth URL it prints is the interactive part — open it, approve the node)
   then IN THE TAILSCALE ADMIN CONSOLE: disable key expiry for this node (§3 —
   ScalpFX's dead-tailnet episode), and name it: the name is what every script
   and bookmark uses, never an IP.
 - ssh toward the Mac for backup push:  ssh-keygen (if none) + ssh-copy-id
   <mac-user>@<mac-tailnet-name> — test with BatchMode so the backup script's
   non-interactive ssh works:  ssh -o BatchMode=yes <mac> true
 - SD-card measures (§8), deliberately NOT automated — each is a judgment call
   on a system being booted from:
     * the real fix is USB-SSD boot; if deferred: high-endurance card,
     * noatime in /etc/fstab for the root mount,
     * swap: dphys-swapfile off (Raspberry Pi OS) or zram.
   journald is already capped, which is the largest writer.
 - firewall-of-neglect check: nothing port-forwards to this Pi on the router —
   the design's rule is no public exposure, ever (§3).
 - finally, back on the Mac: scripts/deploy-pi.sh --host <tailnet-name>
   the first full deploy with restart + health verification.
EOF
