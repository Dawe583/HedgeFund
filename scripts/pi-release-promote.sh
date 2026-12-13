#!/bin/bash
# Promote the current pushed HEAD into a versioned Pi release.
#
# The release is built from `git archive HEAD` plus a verified cloud artifact,
# never from the dirty working tree. Runtime state stays in
# ~/HedgeFund/backend on the Pi; backend/data is deliberately not copied into
# releases. Only web is restarted, and only with independently pinned workers.
#
# Usage:
#   scripts/pi-release-promote.sh [--host HOST] [--artifact-dir DIR] [--dry-run]

set -euo pipefail

WEB_PORT=5830
DEFAULT_HOST="raspi"

usage() { sed -n '2,13p' "$0" | sed 's/^# \{0,1\}//'; exit "${1:-0}"; }
say() { echo "==> $*"; }
fail() { echo "release promotion REFUSED: $*" >&2; exit 1; }

host="${PI_HOST:-$DEFAULT_HOST}"
artifact=""
dry_run=0
while [ $# -gt 0 ]; do
  case "$1" in
    --host) host="$2"; shift 2 ;;
    --host=*) host="${1#*=}"; shift ;;
    --artifact-dir) artifact="$2"; shift 2 ;;
    --restart-engines) fail "engine restarts require the coordinated paper rollout runbook" ;;
    --dry-run) dry_run=1; shift ;;
    -h|--help) usage 0 ;;
    *) echo "unknown argument: $1" >&2; usage 2 ;;
  esac
done
[[ "$host" =~ ^[a-zA-Z0-9][a-zA-Z0-9._@-]*$ ]] || fail "invalid SSH host"
if [ -n "$artifact" ]; then
  artifact=$(cd "$artifact" && pwd) || fail "invalid artifact directory"
fi

cd "$(dirname "$0")/.."
[ -d backend ] && [ -d frontend ] || fail "not in the HedgeFund repo"

git fetch origin main -q || fail "could not verify origin/main"
head_sha=$(git rev-parse HEAD)
remote_sha=$(git rev-parse FETCH_HEAD)
[ "$head_sha" = "$remote_sha" ] || fail "HEAD is not origin/main — push the exact commit first"
short=$(git rev-parse --short "$head_sha")
say "gate: shipping exact origin/main commit $short"

if [ "$dry_run" -eq 1 ]; then
  say "dry run — nothing moves"
  echo "    target: $host:~/.local/share/hedgefund-releases/$short"
  echo "    archive: exact source revision excluding backend/data + verified cloud artifacts"
  echo "    state: separate release venv; no runtime files copied"
  echo "    verify: release smoke tests"
  echo "    web: switch, health check, rollback on failure"
  echo "    engines: unchanged"
  exit 0
fi

[ -n "$artifact" ] || fail "--artifact-dir must contain the exact revision's cloud artifacts"
for lane in frontend linux-arm64; do
  dir="$artifact/$lane"
  [ -f "$dir/revision" ] && [ "$(cat "$dir/revision")" = "$head_sha" ] || fail "$lane artifact revision mismatch"
done
[ -f "$artifact/frontend/frontend.tar.gz" ] || fail "missing frontend archive"
set -- "$artifact"/linux-arm64/*-cp312-cp312-*aarch64.whl
[ "$#" -eq 1 ] && [ -f "$1" ] || fail "expected one CPython 3.12 Linux ARM64 wheel"
wheel="$1"
for file in "$artifact/frontend/frontend.tar.gz" "$wheel"; do
  [ "$(shasum -a 256 "$file" | cut -d ' ' -f 1)" = "$(cat "$file.sha256")" ] || fail "bad artifact checksum: $file"
done

ssh_opts="-o BatchMode=yes -o ConnectTimeout=10 -o ServerAliveInterval=5 -o ServerAliveCountMax=2 -o StrictHostKeyChecking=accept-new"
ssh $ssh_opts "$host" true 2>/tmp/pi-release-promote-ssh-err || fail "$host does not answer SSH:
$(head -3 /tmp/pi-release-promote-ssh-err)"
remote_home=$(ssh $ssh_opts "$host" 'printf %s "$HOME"') || fail "could not read the remote home directory"
releases="$remote_home/.local/share/hedgefund-releases"

check_topology() {
  ssh $ssh_opts "$host" 'bash -s' <<'TOPOLOGY'
set -euo pipefail
root="$HOME/.local/share/hedgefund-releases"
web=$(systemctl show hedgefund-web -p WorkingDirectory --value)
[[ "$web" == "$root/current/backend" ]] || {
  echo "web unit does not use the release pointer" >&2
  exit 1
}
worker() {
  local unit="$1" state work command
  shift
  state=$(systemctl "$@" show "$unit" -p LoadState --value)
  work=$(systemctl "$@" show "$unit" -p WorkingDirectory --value)
  command=$(systemctl "$@" show "$unit" -p ExecStart --value)
  if [[ "$state" != loaded || "$work" != "$root/"*/backend || "$work" == "$root/current/backend" ||
        "$(readlink -f "$work")" != "$work" || "$command" != *"$work/.venv/bin/python"* ||
        "$command" == *"$root/current/"* ]]; then
    echo "$unit is not independently pinned; use a coordinated paper rollout" >&2
    exit 1
  fi
}
worker hedgefund-engine
worker hedgefund-engine-crypto
worker hedgefund-engine-tradflow --user
TOPOLOGY
}

check_topology || fail "unsafe service topology; no files staged"

say "stage: $host:$releases/$short"
ssh $ssh_opts "$host" "set -e; test ! -e $releases/$short && test ! -e $releases/.incoming-$short || { echo 'release or staging directory already exists' >&2; exit 3; }; mkdir -p $releases; mkdir $releases/.incoming-$short" || {
  rc=$?
  [ "$rc" -eq 3 ] && fail "release or staging path already exists on the Pi; inspect it before retrying"
  fail "could not create the remote release staging directory"
}

git archive "$head_sha" -- . ':!backend/data' | ssh $ssh_opts "$host" "tar -x -C $releases/.incoming-$short" \
  || fail "git archive transfer failed; no symlink was moved"
ssh $ssh_opts "$host" "mkdir -p $releases/.incoming-$short/frontend/dist && tar -xz -C $releases/.incoming-$short/frontend/dist" \
  < "$artifact/frontend/frontend.tar.gz" || fail "frontend artifact transfer failed; no symlink was moved"
scp -q $ssh_opts "$wheel" "$host:$releases/.incoming-$short/" || fail "native wheel transfer failed"
printf '%s %s\n' "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" "$head_sha" | ssh $ssh_opts "$host" "cat > $releases/.incoming-$short/.deployed-sha"
# Build the venv at its final path. Never point any service at this path
# until the smoke test has finished.
ssh $ssh_opts "$host" "mv -T $releases/.incoming-$short $releases/$short" \
  || fail "could not move the staged release directory; no symlink was moved"

say "prepare: venv and smoke tests"
ssh $ssh_opts "$host" "bash -s" -- "$short" <<'REMOTE'
set -euo pipefail
short="$1"
releases="$HOME/.local/share/hedgefund-releases"
new="$releases/$short"
old="$(readlink -f "$releases/current")"
[ -x "$old/backend/.venv/bin/python" ] || { echo "current release has no usable venv" >&2; exit 1; }
cd "$new/backend"
export PATH="$HOME/.local/bin:$PATH"
# Clone only a lock-compatible environment, never modify a shared inode or
# invoke console scripts that still point back to the previous release.
cmp -s "$old/backend/pyproject.toml" pyproject.toml &&
  cmp -s "$old/backend/uv.lock" uv.lock || {
    echo "Python dependencies changed; prepare a compatible Pi environment before promotion" >&2
    exit 1
  }
cp -a "$old/backend/.venv" .venv
./.venv/bin/python -c 'import sys; from pathlib import Path; assert Path(sys.prefix).resolve() == Path(".venv").resolve()'
uv --offline pip install --python .venv/bin/python --no-deps --reinstall "$new"/*.whl
./.venv/bin/python -c 'from hedgefund_native import barrier_labels, signed_flow_buckets'
research="$HOME/HedgeFund/backend/data/research.db"
if [ -f "$research" ]; then
  ./.venv/bin/python -m trading.research migrate --db "sqlite:///$research"
fi
REMOTE

check_topology || fail "service topology changed; release pointer unchanged"
say "switch: current -> $short, restart web"
old_release=$(ssh $ssh_opts "$host" 'readlink -f "$HOME/.local/share/hedgefund-releases/current"')
if ! ssh $ssh_opts "$host" "ln -sfn $releases/$short $releases/current && sudo -n systemctl restart hedgefund-web"; then
  ssh $ssh_opts "$host" "ln -sfn '$old_release' $releases/current && sudo -n systemctl restart hedgefund-web" \
    || fail "web restart and rollback both failed; inspect current release before retrying"
  fail "web restart failed; previous release restored"
fi

say "verify: /api/health"
ok=0
for _ in $(seq 1 20); do
  if ssh $ssh_opts "$host" "pid=\$(systemctl show hedgefund-web -p MainPID --value) &&
    test \"\$(readlink -f /proc/\$pid/cwd)\" = '$releases/$short/backend' &&
    curl -fsS -m 5 http://localhost:$WEB_PORT/api/health" >/dev/null 2>&1; then ok=1; break; fi
  sleep 1
done
if [ "$ok" -ne 1 ]; then
  echo "health check failed; rolling the web symlink back to $old_release" >&2
  ssh $ssh_opts "$host" "ln -sfn '$old_release' $releases/current && sudo -n systemctl restart hedgefund-web" || true
  fail "web did not become healthy; rollback was attempted"
fi

say "promoted: web on $host uses $short; paper engines were not restarted"
