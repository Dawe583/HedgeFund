#!/bin/bash
# HedgeFund Supabase sync — one-command activation once the service key exists.
# Everything is provisioned by this script except the key itself (a credential
# boundary: the service_role key is only visible inside the owner's Supabase
# dashboard session — it cannot be derived, recovered or created without it).
set -euo pipefail
ENV_FILE="$HOME/.config/hedgefund/supabase-sync.env"
if [ ! -s "$ENV_FILE" ]; then
  mkdir -p "$(dirname "$ENV_FILE")"
  cat > "$ENV_FILE" <<EOF
# Supabase sync credentials — project HedgeFund (mrsjwspxcfnabwdvxjip).
# Fill in the service_role key from:
#   https://supabase.com/dashboard/project/mrsjwspxcfnabwdvxjip/settings/api
# ("service_role" secret — NOT the anon/publishable key). Then run:
#   bash ~/HedgeFund/scripts/pi-supabase-activate.sh
SUPABASE_URL=https://mrsjwspxcfnabwdvxjip.supabase.co
SUPABASE_SERVICE_ROLE_KEY=
DATABASE_URL=sqlite:///$HOME/HedgeFund/backend/data.db
TRADING_DATABASE_URL=sqlite:///$HOME/HedgeFund/backend/data.db
EOF
  chmod 600 "$ENV_FILE"
  echo "template written: $ENV_FILE — service key missing"
  exit 2
fi
if ! grep -q '^DATABASE_URL=' "$ENV_FILE"; then
  echo "DATABASE_URL=sqlite:///$HOME/HedgeFund/backend/data.db" >> "$ENV_FILE"
fi
if ! grep -q '^TRADING_DATABASE_URL=' "$ENV_FILE"; then
  echo "TRADING_DATABASE_URL=sqlite:///$HOME/HedgeFund/backend/data.db" >> "$ENV_FILE"
fi
set -a; . "$ENV_FILE"; set +a
if [ -z "${SUPABASE_SERVICE_ROLE_KEY:-}" ]; then
  echo "SUPABASE_SERVICE_ROLE_KEY still empty in $ENV_FILE" >&2; exit 2
fi
echo "== verifying key against the project API =="
code=$(curl -sS -m 10 -o /dev/null -w "%{http_code}" \
  -H "apikey: $SUPABASE_SERVICE_ROLE_KEY" -H "Authorization: Bearer $SUPABASE_SERVICE_ROLE_KEY" \
  "$SUPABASE_URL/rest/v1/")
echo "rest endpoint: HTTP $code"
echo "== checking hf_sync tables exist =="
tbl=$(curl -sS -m 10 -H "apikey: $SUPABASE_SERVICE_ROLE_KEY" -H "Authorization: Bearer $SUPABASE_SERVICE_ROLE_KEY" \
  "$SUPABASE_URL/rest/v1/hf_sync_records?select=id&limit=1" | head -c 120)
echo "hf_sync_records probe: $tbl"
echo "== wiring env into the sync service =="
install -m 600 "$ENV_FILE" "$HOME/HedgeFund/backend/.env.supabase"
echo "== first manual push =="
cd ~/HedgeFund/backend
~/.local/bin/uv run python -m app.hfsync push 2>&1 | tail -5
echo "== enabling service =="
sudo -n systemctl enable hedgefund-sync.service
sudo -n systemctl restart hedgefund-sync.service
sleep 4
systemctl is-active hedgefund-sync.service && echo "sync service ACTIVE"
echo "== post-activation status =="
~/.local/bin/uv run python -m app.hfsync status 2>&1 | tail -5
