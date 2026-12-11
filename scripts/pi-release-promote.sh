#!/bin/bash
# Promote the current pushed HEAD into a versioned Pi release.
#
# The release is built from `git archive HEAD` plus the workstation-built
# frontend artifact, never from the dirty working tree. Runtime state stays in
# ~/HedgeFund/backend on the Pi; backend/data is deliberately not copied into
# releases. Web is restarted by default, engines only on explicit request.
#
# Usage:
#   scripts/pi-release-promote.sh [--host HOST] [--skip-build] [--restart-engines] [--dry-run]

set -euo pipefail

WEB_PORT=5830
DEFAULT_HOST="raspi"

usage() { sed -n '2,13p' "$0" | sed 's/^# \{0,1\}//'; exit "${1:-0}"; }
say() { echo "==> $*"; }
fail() { echo "release promotion REFUSED: $*" >&2; exit 1; }

host="${PI_HOST:-$DEFAULT_HOST}"
skip_build=0
restart_engines=0
dry_run=0
while [ $# -gt 0 ]; do
  case "$1" in
    --host) host="$2"; shift 2 ;;
    --host=*) host="${1#*=}"; shift ;;
    --skip-build) skip_build=1; shift ;;
    --restart-engines) restart_engines=1; shift ;;
    --dry-run) dry_run=1; shift ;;
    -h|--help) usage 0 ;;
    *) echo "unknown argument: $1" >&2; usage 2 ;;
  esac
done

cd "$(dirname "$0")/.."
ROOT=$(pwd)
[ -d backend ] && [ -d frontend ] || fail "not in the HedgeFund repo"

git fetch origin main -q 2>/dev/null || true
head_sha=$(git rev-parse HEAD)
remote_sha=$(git rev-parse origin/main 2>/dev/null) || fail "no origin/main ref"
[ "$head_sha" = "$remote_sha" ] || fail "HEAD is not origin/main — push the exact commit first"
short=$(git rev-parse --short HEAD)
say "gate: shipping exact origin/main commit $short"

if [ "$skip_build" -eq 1 ]; then
  [ -f frontend/dist/index.html ] || fail "--skip-build but frontend/dist is missing"
  say "build: skipped; shipping existing frontend/dist"
else
  say "build: frontend artifact"
  cd frontend
  [ -d node_modules ] || npm install --no-audit --no-fund -s
  npm run build
  cd "$ROOT"
fi

# Runtime rows under backend/data may be dirty on a live workstation; they are
# not source. Any other dirty source file would make the artifact/source pair
# ambiguous even though the archive itself is exact HEAD.
source_dirty=$(git status --porcelain --untracked-files=no -- backend frontend scripts deploy docs 2>/dev/null | grep -v '^ M backend/data/' || true)
[ -z "$source_dirty" ] || fail "source files have uncommitted changes; commit or restore them first:
$source_dirty"

if [ "$dry_run" -eq 1 ]; then
  say "dry run — nothing moves"
  echo "    target: $host:~/.local/share/hedgefund-releases/$short"
  echo "    archive: git archive HEAD + frontend/dist"
  echo "    state: no backend/data copy; venv hardlinked when dependencies are unchanged"
  echo "    verify: release smoke tests, symlink switch, web health check with rollback"
  [ "$restart_engines" -eq 1 ] && echo "    engines: would restart main, crypto and TradFlow"
  exit 0
fi

ssh_opts="-o BatchMode=yes -o ConnectTimeout=10 -o ServerAliveInterval=5 -o ServerAliveCountMax=2 -o StrictHostKeyChecking=accept-new"
ssh $ssh_opts "$host" true 2>/tmp/pi-release-promote-ssh-err || fail "$host does not answer SSH:
$(head -3 /tmp/pi-release-promote-ssh-err)"
remote_home=$(ssh $ssh_opts "$host" 'printf %s "$HOME"') || fail "could not read the remote home directory"
releases="$remote_home/.local/share/hedgefund-releases"

say "stage: $host:$releases/$short"
ssh $ssh_opts "$host" "set -e; test ! -e $releases/$short || { echo 'release already exists' >&2; exit 3; }; mkdir -p $releases/.incoming-$short" || {
  rc=$?
  [ "$rc" -eq 3 ] && fail "release $short already exists on the Pi; releases are immutable"
  fail "could not create the remote release staging directory"
}

git archive HEAD | ssh $ssh_opts "$host" "tar -x -C $releases/.incoming-$short" \
  || fail "git archive transfer failed; no symlink was moved"
rsync -az --delete --timeout=120 -e "ssh $ssh_opts" frontend/dist/ "$host:$releases/.incoming-$short/frontend/dist/" \
  || fail "frontend artifact transfer failed; no symlink was moved"
printf '%s %s\n' "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" "$head_sha" | ssh $ssh_opts "$host" "cat > $releases/.incoming-$short/.deployed-sha"
ssh $ssh_opts "$host" "mv $releases/.incoming-$short $releases/$short" \
  || fail "could not promote the staged release directory; no symlink was moved"

say "prepare: venv and smoke tests"
ssh $ssh_opts "$host" "bash -s" -- "$short" <<'REMOTE'
set -euo pipefail
short="$1"
releases="$HOME/.local/share/hedgefund-releases"
new="$releases/$short"
old="$(readlink -f "$releases/current")"
[ -x "$old/backend/.venv/bin/python" ] || { echo "current release has no usable venv" >&2; exit 1; }
if cmp -s "$old/backend/pyproject.toml" "$new/backend/pyproject.toml" && cmp -s "$old/backend/uv.lock" "$new/backend/uv.lock"; then
  cp -al "$old/backend/.venv" "$new/backend/.venv"
else
  cp -a "$old/backend/.venv" "$new/backend/.venv"
  cd "$new/backend"
  export PATH="$HOME/.local/bin:$PATH"
  uv sync --inexact
fi
if ! diff -qr "$old/backend/native/src" "$new/backend/native/src" >/dev/null 2>&1 || \
   ! cmp -s "$old/backend/native/Cargo.toml" "$new/backend/native/Cargo.toml" || \
   ! cmp -s "$old/backend/native/Cargo.lock" "$new/backend/native/Cargo.lock"; then
  cd "$new/backend"
  export PATH="$HOME/.cargo/bin:$HOME/.local/bin:$PATH"
  command -v cargo >/dev/null || { echo "native Rust inputs changed but cargo is not installed" >&2; exit 1; }
  uvx --from maturin==1.9.6 maturin build --release --locked \
    --manifest-path native/Cargo.toml --interpreter .venv/bin/python
  uv pip install --python .venv/bin/python --no-deps --reinstall native/target/wheels/*.whl
  ./.venv/bin/python -c 'from hedgefund_native import barrier_labels'
fi
cd "$new/backend"
./.venv/bin/python -m pytest tests_trading/test_position_marks.py tests/test_the_fund_overview.py -q
research="$HOME/HedgeFund/backend/data/research.db"
if [ -f "$research" ]; then
  ./.venv/bin/python -m trading.research migrate --db "sqlite:///$research"
fi
REMOTE

say "switch: current -> $short, restart web"
old_release=$(ssh $ssh_opts "$host" 'readlink -f "$HOME/.local/share/hedgefund-releases/current"')
ssh $ssh_opts "$host" "ln -sfn $releases/$short $releases/current && sudo -n systemctl restart hedgefund-web" \
  || fail "could not switch the symlink or restart web; investigate before retrying"

say "verify: /api/health"
ok=0
for _ in $(seq 1 20); do
  if ssh $ssh_opts "$host" "curl -fsS -m 5 http://localhost:$WEB_PORT/api/health" >/dev/null 2>&1; then ok=1; break; fi
  sleep 1
done
if [ "$ok" -ne 1 ]; then
  echo "health check failed; rolling the web symlink back to $old_release" >&2
  ssh $ssh_opts "$host" "ln -sfn '$old_release' $releases/current && sudo -n systemctl restart hedgefund-web" || true
  fail "web did not become healthy; rollback was attempted"
fi

if [ "$restart_engines" -eq 1 ]; then
  say "restart: engines (explicitly requested)"
  ssh $ssh_opts "$host" 'sudo -n systemctl restart hedgefund-engine hedgefund-engine-crypto && systemctl --user restart hedgefund-engine-tradflow' \
    || fail "web is live, but at least one engine restart failed"
fi

say "promoted: $short is live on $host"
