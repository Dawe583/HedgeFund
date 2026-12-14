#!/bin/bash
# Deploy to the Pi — the one command M6 ships with, per
# docs/design/deployment-and-access.md §9 (with the 2026-11-28 status
# amendment: transport is rsync, not git-over-SSH to a bare repo — the
# amendment records why).
#
# Flow, in order — nothing moves before the gate passes:
#   1. Verify on the workstation. Git state only: the tree must be clean and
#      HEAD must be exactly origin/main, so a deploy ships what the canonical
#      remote records and rollback is a ref, not a procedure. Tests are not
#      re-run here — the standing constraint is central verification (the
#      suite runs before the push that this deploy ships); a Pi deploy is
#      transport, not a second opinion. --skip-build skips the one remaining
#      build step for iterating on Pi-side plumbing only.
#   2. Build the frontend artifact. §9's invariant stands: the Pi never
#      rebuilds what the workstation already built — dist/ travels, it is
#      not rebuilt.
#   3. rsync the repo to the Pi (filter: scripts/pi-rsync-filter.txt — no
#      secrets, no databases, no venvs; excluded files are protected from
#      --delete, so the Pi's .env and data.db survive every deploy).
#   4. uv sync on the Pi.
#   5. Restart in the safe order: web first (stateless), engine second
#      (restart-safe per M3) — then verify /api/health answers and the
#      engine heartbeat resumes. A failed check prints the rollback.
#
# Host resolution, in order: --host, $PI_HOST, then the default below. The
# default is a tailnet NAME, not an IP — the design's one-path rule (§8):
# the tailnet name is canonical everywhere, LAN IPs are never written down.
# The name is the Pi's MagicDNS name once it joins the tailnet; until then,
# pass --host with whatever the SSH path is (bootstrap prints how).
#
# Usage:
#   scripts/deploy-pi.sh [--host HOST] [--skip-build] [--dry-run] [-h|--help]

set -euo pipefail

DEFAULT_HOST="hedgefund-pi"
WEB_PORT=5830

usage() { sed -n '2,33p' "$0" | sed 's/^# \{0,1\}//'; exit "${1:-0}"; }

host="${PI_HOST:-$DEFAULT_HOST}"
skip_build=0
dry_run=0
while [ $# -gt 0 ]; do
  case "$1" in
    --host) host="$2"; shift 2 ;;
    --host=*) host="${1#*=}"; shift ;;
    --skip-build) skip_build=1; shift ;;
    --dry-run) dry_run=1; shift ;;
    -h|--help) usage 0 ;;
    *) echo "unknown argument: $1" >&2; usage 2 ;;
  esac
done

say()  { echo "==> $*"; }
fail() { echo "deploy REFUSED: $*" >&2; exit 1; }

# The repo root is where the script lives; running from anywhere must work,
# and running from a worktree deploys that worktree's checkout — on purpose:
# the gate below still demands clean tree + origin/main, so what ships is
# always canonical content.
cd "$(dirname "$0")/.."
ROOT=$(pwd)
[ -d backend ] && [ -d frontend ] || fail "not in the HedgeFund repo (no backend/ and frontend/ here)"

[ -f scripts/pi-rsync-filter.txt ] || fail "scripts/pi-rsync-filter.txt missing — the rsync filter is load-bearing (it is what keeps the Pi's .env and data.db out of every deploy)"

# --- 1. verification gate ----------------------------------------------------
say "gate: git state"
git rev-parse --is-inside-work-tree >/dev/null 2>&1 || fail "not a git work tree"

dirty=$(git status --porcelain --untracked-files=no)
[ -z "$dirty" ] || fail "the tree has uncommitted changes — a deploy ships what the canonical remote records, and uncommitted content is not that. Commit and push first:
$dirty"

git fetch origin main -q 2>/dev/null || echo "    (fetch failed — comparing against the last known origin/main; offline deploys of already-pushed work still work)"
head_sha=$(git rev-parse HEAD)
remote_sha=$(git rev-parse origin/main 2>/dev/null) || fail "no origin/main ref — is the remote configured?"
if [ "$head_sha" != "$remote_sha" ]; then
  if git merge-base --is-ancestor "$remote_sha" HEAD 2>/dev/null; then
    fail "HEAD is ahead of origin/main — push first (git push origin main), then deploy. Deploys ship what the canonical remote records."
  else
    fail "HEAD is not origin/main ($(git rev-parse --short HEAD) vs $(git rev-parse --short origin/main)) — checkout the ref you mean to ship and push it."
  fi
fi
say "gate: ok — HEAD is origin/main ($(git rev-parse --short HEAD)), tree clean"
echo "    note: tests are the central verification's job, run before the push; this gate is git state, per the 2026-11-28 amendment"

# --- 2. frontend build ---------------------------------------------------------
if [ "$skip_build" -eq 1 ]; then
  [ -d frontend/dist ] || fail "--skip-build but frontend/dist does not exist — there is no artifact to ship"
  say "build: skipped (--skip-build) — shipping the existing frontend/dist"
else
  say "build: frontend (the artifact travels; the Pi never rebuilds it)"
  cd frontend
  [ -d node_modules ] || npm install --no-audit --no-fund -s
  npm run build || fail "the frontend build failed — nothing has moved"
  cd "$ROOT"
fi

if [ "$dry_run" -eq 1 ]; then
  say "dry run — nothing moves; showing what the rsync step would transfer"
  echo "    target would be: $host:HedgeFund/"
  echo "    then on the Pi: uv sync; restart hedgefund-web then hedgefund-engine; verify /api/health + engine heartbeat"
  echo "--- files the filter admits (first 40 of the fresh-copy list) ---"
  rsync -anv --delete --filter=". scripts/pi-rsync-filter.txt" \
    "$ROOT/" /tmp/deploy-pi-dryrun-target/ 2>/dev/null \
    | grep -v '^$\|sending\|sent \|total size\|^created directory' | head -40
  count=$(rsync -anv --delete --filter=". scripts/pi-rsync-filter.txt" \
    "$ROOT/" /tmp/deploy-pi-dryrun-target/ 2>/dev/null \
    | grep -v '^$\|sending\|sent \|total size\|^created directory' | grep -cv '^\./$' || true)
  echo "--- $count paths in a fresh copy; spot-check:"
  echo "    .env, *.db, .git, node_modules/, .worktrees/ must be ABSENT above"
  echo "    frontend/dist, backend/.env.example, deploy/systemd/ must be PRESENT"
  exit 0
fi

# --- 3. reachability + rsync ---------------------------------------------------
say "host: $host"
ssh_opts="-o BatchMode=yes -o ConnectTimeout=10 -o ServerAliveInterval=5 -o ServerAliveCountMax=2 -o StrictHostKeyChecking=accept-new"
# macOS has no `timeout`; coreutils installs it as `gtimeout`. With neither,
# the ConnectTimeout + ServerAlive opts above are the bound.
TIMEOUT=$(command -v timeout || command -v gtimeout || true)
ssh_ok=0
if [ -n "$TIMEOUT" ]; then
  "$TIMEOUT" 20 ssh $ssh_opts "$host" true 2>/tmp/deploy-pi-ssh-err || ssh_ok=1
else
  ssh $ssh_opts "$host" true 2>/tmp/deploy-pi-ssh-err || ssh_ok=1
fi
if [ "$ssh_ok" != 0 ]; then
  fail "$host does not answer SSH with key auth:
$(cat /tmp/deploy-pi-ssh-err | head -3)
First contact on a fresh Pi: ssh-copy-id $host  (then re-run).
No Pi yet at all? This is the expected state until the hardware arrives — see docs/design/deployment-and-access.md §7."
fi

if ssh $ssh_opts "$host" 'test -e "$HOME/.local/share/hedgefund-releases/current"' 2>/dev/null; then
  fail "this Pi uses versioned releases; use scripts/pi-release-promote.sh instead. The legacy rsync target ~/HedgeFund is now the runtime state root, not the live code checkout."
fi

say "rsync: repo -> $host:HedgeFund/ (secrets, databases, venvs never cross)"
ssh $ssh_opts "$host" 'mkdir -p ~/HedgeFund'
if ! rsync -az --delete --timeout=120 -e "ssh $ssh_opts" \
  --filter=". scripts/pi-rsync-filter.txt" \
  "$ROOT/" "$host:HedgeFund/"; then
  fail "rsync failed — the Pi may be partially synced; re-run the deploy, rsync converges.
On a virgin Pi the usual cause is rsync missing on the receiver: ssh $host 'sudo apt-get install -y rsync'"
fi

# --- 4. uv sync on the Pi -------------------------------------------------------
say "pi: uv sync"
ssh $ssh_opts "$host" 'export PATH="$HOME/.local/bin:$PATH"; cd ~/HedgeFund/backend && uv sync' \
  || fail "uv sync failed on the Pi — read the error above; the repo is synced, services untouched"
printf '%s %s\n' "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" "$head_sha" | ssh $ssh_opts "$host" 'cat > ~/HedgeFund/.deployed-sha'

# --- 5. restart + verify ---------------------------------------------------------
# Units missing means bootstrap has not run: the code is there, the services
# are not — say so exactly, because that is the first-boot path by design.
if ! ssh $ssh_opts "$host" 'systemctl list-unit-files hedgefund-web.service 2>/dev/null | grep -q hedgefund-web'; then
  echo
  echo "repo is synced and uv-synced, but the systemd units are not installed yet."
  echo "First-boot path:  ssh $host 'bash ~/HedgeFund/scripts/pi-bootstrap.sh'"
  echo "then re-run this deploy for the restart+verify half."
  exit 2
fi

# Reinstall the units from the tree just synced — deploy/rsync updates
# ~/HedgeFund/deploy/systemd/ only; without this an ExecStart change (e.g.
# the venue flag) never reaches the running service.
say "reinstall systemd units (no-op when unchanged)"
ssh $ssh_opts "$host" 'bash ~/HedgeFund/scripts/pi-install-units.sh' \
  || fail "unit reinstall failed — services left on the previous units; read the error above"

# New timers on an already-bootstrapped Pi are inactive until explicitly
# enabled; bootstrap only covers the first-install path. Starting a timer
# unit only schedules future oneshot jobs — it does not run the validation
# grid or restart anything now.
ssh $ssh_opts "$host" 'sudo -n systemctl enable --now hedgefund-validate-grid.timer hedgefund-feed-watchdog.timer' \
  || fail "research timers failed to enable — services left running, scheduled evidence/watchdog inactive"

say "restart: web first (stateless), engine second (restart-safe per M3)"
ssh $ssh_opts "$host" 'sudo -n systemctl restart hedgefund-web' \
  || fail "could not restart hedgefund-web (sudo -n failed? the bootstrap checks this) — engine untouched"

say "verify: /api/health"
ok=0
for i in $(seq 1 15); do
  if ssh $ssh_opts "$host" "curl -fsS -m 5 http://localhost:$WEB_PORT/api/health" >/dev/null 2>&1; then ok=1; break; fi
  sleep 2
done
if [ "$ok" -ne 1 ]; then
  cat >&2 <<EOF
health check FAILED: /api/health did not answer within 30s of the web restart.
The engine was NOT restarted — it is still the previous process, by design
(a bad deploy must never wedge the engine, §8).

investigate:  ssh $host 'journalctl -u hedgefund-web -n 50 --no-pager'
rollback:     on the workstation —
  git revert $head_sha && git push origin main && scripts/deploy-pi.sh
  (or: git checkout <last-good-ref> in a branch, push, deploy)
EOF
  exit 1
fi

ssh $ssh_opts "$host" 'sudo -n systemctl restart hedgefund-engine' \
  || fail "could not restart hedgefund-engine — web is live on the new code, engine on the old; fix sudo on the Pi and restart it by hand"

say "verify: engine heartbeat resumes"
ok=0
for i in $(seq 1 20); do
  state=$(ssh $ssh_opts "$host" "curl -fsS -m 5 http://localhost:$WEB_PORT/api/trading/status" 2>/dev/null \
    | python3 -c '
import json, sys
try:
    print(json.load(sys.stdin).get("engine_state", "unknown"))
except Exception:
    print("unknown")' 2>/dev/null)
  [ "$state" = running ] && { ok=1; break; }
  sleep 3
done
if [ "$ok" -ne 1 ]; then
  cat >&2 <<EOF
heartbeat check FAILED: engine_state is not "running" 60s after restart.
The engine writes heartbeat rows when it boots (write_heartbeats at boot,
not first cadence), so this means the process is not up — or not trading yet.

investigate:  ssh $host 'journalctl -u hedgefund-engine -n 50 --no-pager'
rollback:     same as above — git revert + push + deploy.
EOF
  exit 1
fi

say "deployed: $(git rev-parse --short HEAD) is live on $host — web healthy, engine heartbeat fresh"
