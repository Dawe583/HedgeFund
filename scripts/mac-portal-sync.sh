#!/bin/bash
# Pull the Pi-exported ledger snapshot and redeploy the portal when it moved.
# Keeps the Vercel evidence room on the Pi's live measurements without any
# secret leaving the Mac: the Pi never sees a Vercel token, the Mac never
# writes to the Pi. Install as a launchd job alongside portal-deploy.
set -u
REPO=/Users/dawe/Developer/HedgeFund
SNAP="$REPO/backend/data/ledger_snapshot.json"
TMP="${SNAP}.pi"
rsync -qz --timeout=20 raspi:HedgeFund/backend/data/ledger_snapshot.json "$TMP" 2>/dev/null || exit 0
if ! cmp -s "$TMP" "$SNAP" 2>/dev/null; then
  mv "$TMP" "$SNAP"
  cd "$REPO" && python3 portal/build.py >/dev/null 2>&1 || exit 0
  VERCEL_TOKEN=$(python3 -c "import json; print(json.load(open('$HOME/Library/Application Support/com.vercel.cli/auth.json')).get('token',''))") \
    python3 portal/deploy.py >> /tmp/portal-sync.log 2>&1
  echo "$(date -u +%H:%M) synced+deployed pi ledger" >> /tmp/portal-sync.log
else
  rm -f "$TMP"
fi
