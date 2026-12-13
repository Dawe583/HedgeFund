#!/bin/bash
# Export the search ledger to ledger_snapshot.json for the portal parity path.
# Runs on the Pi: the live validation plane writes search_ledger rows in
# research.db; the portal renders them. This export is the small, immutable
# hand-off the Mac sync job pulls before rebuilding the Vercel deployment.
set -eu
DB="${1:-$HOME/HedgeFund/backend/data/research.db}"
OUT="${2:-$HOME/HedgeFund/backend/data/ledger_snapshot.json}"
python3 - "$DB" "$OUT" <<'PYEOF'
import datetime, json, os, sqlite3, sys
db, out = sys.argv[1], sys.argv[2]
conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
try:
    cols = [r[1] for r in conn.execute("PRAGMA table_info(search_ledger)")]
    rows = conn.execute("SELECT * FROM search_ledger ORDER BY id").fetchall()
finally:
    conn.close()
payload = {"exported_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
           "rows": [dict(zip(cols, r)) for r in rows]}
tmp = out + ".tmp"
with open(tmp, "w") as fh:
    json.dump(payload, fh)
os.replace(tmp, out)
print(f"exported {len(rows)} rows")
PYEOF
