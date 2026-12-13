#!/bin/bash
# Pull into a private review area, never over an edited file in a public repo.
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
cache="$HOME/Library/Caches/HedgeFund"
mkdir -p "$cache"
tmp=$(mktemp "$cache/ledger.XXXXXX")
trap 'rm -f "$tmp"' EXIT
rsync -qz --timeout=20 raspi:HedgeFund/backend/data/ledger_snapshot.json "$tmp"
python3 - "$tmp" "$cache/ledger_snapshot.json" <<'PY'
import json, os, subprocess, sys
from pathlib import Path

incoming, staged = map(Path, sys.argv[1:])
rows = json.loads(incoming.read_text())["rows"]
if not isinstance(rows, list) or not rows:
    raise SystemExit("Invalid or empty research ledger")
published = json.loads(subprocess.check_output(["git", "show", "HEAD:backend/data/ledger_snapshot.json"]))
if rows != published["rows"]:
    os.replace(incoming, staged)
    print(f"Changed research evidence staged for review: {staged}")
else:
    print("Research rows unchanged")
PY
