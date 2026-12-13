#!/bin/bash
# Legacy launchd entry point. Vercel deploys main; verify without publishing
# uncommitted files or merging over the developer's active checkout.
set -euo pipefail
cd "$(dirname "$0")/.."
git fetch origin main -q
python3 - <<'PY'
import subprocess, tempfile
from pathlib import Path

with tempfile.TemporaryDirectory() as tmp:
    archive = subprocess.check_output(["git", "archive", "origin/main", "portal",
                                       "docs/research", "backend/data/ledger_snapshot.json"])
    subprocess.run(["tar", "-xf", "-"], cwd=tmp, input=archive, check=True)
    subprocess.run(["python3", "portal/build.py"], cwd=tmp, check=True)
    subprocess.run(["python3", str(Path("portal/verify.py").resolve())], cwd=tmp, check=True)
PY
