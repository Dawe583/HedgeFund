# Supabase sync (cloud dataset ↔ local SQLite ↔ RPi4)

HedgeFund keeps its records in two local SQLite databases — wealth
(`data.db`, the `app` models) and trading (`TRADING_DATABASE_URL`, the
`trading` models). This layer mirrors them into one cloud dataset in
Supabase so David's RPi4 can pull the whole thing down, run on it, and push
its changes back — and so the same dataset is readable anywhere the service
key is.

## What lives in Supabase

Project: `Personal-OS` (SiteSpot org), `public` schema, tables
`hf_sync_owners` / `hf_sync_records` / `hf_sync_ops` plus functions
`hf_sync_push` / `hf_sync_pull`. SQL:
`supabase/migrations/20261202150000_hf_sync.sql` — apply it once in the
Supabase SQL editor (the read-only MCP cannot run DDL).

The store is a generic record set, not a column-for-column copy:

- `hf_sync_records(owner, kind, id)` — `owner` is the **dataset** uuid (one
  dataset for David's HedgeFund; the default is in
  `backend/app/hfsync.py: DEFAULT_DATASET`, overridable by `HFSYNC_DATASET`),
  `kind` is the local table name, `id` the primary key as text, `data` the
  row as JSON. `data = null` is a tombstone: a deletion stays deleted.
- `hf_sync_ops` — applied op ids, so a retried push after a lost response
  returns the first answer instead of writing twice.
- Server-assigned revisions (`owner.rev` increments per applied op). A push
  op carries `base`, the rev the writer last saw; a stale base gets a
  `conflict` back with the server's copy — never a silent overwrite.
- Access: RLS on, no policies, functions reject every role but
  `service_role`. The anon/publishable key cannot read a single record.
  The service key stays on machines that sync — never in the browser,
  never in the repo.

## What syncs

Owner's records only:

- **Wealth** (`data.db`): institutions, snapshots, holdings, real assets and
  valuations, liabilities and balances, income sources, expenses, cash
  anchors, transfers, goals, watchlist, transactions, accumulation plans and
  targets.
- **Trading** (`trading` db): trades, open positions, signals, equity
  points, bot status, agent insights/memory/predictions, model versions,
  backtest runs/validations, strategies, strategy versions/states/mandates,
  approvals, order cards, risk events, predictions, audit ledger/signoffs.
- **Pseudo-kinds** (no local table): `paper_account`, `engine_state` —
  pushed by `scripts/seed_demo.py`.

Deliberately out: candles, funding rates, ingest runs (re-fetchable tapes),
price/fx caches, the instrument catalogue, `settings` (can hold secrets),
chat/chain history.

## Using it

```bash
cd backend
export SUPABASE_URL=https://zgzcerovjvzqgfphbjtk.supabase.co
export SUPABASE_SERVICE_ROLE_KEY=...   # service key, not publishable

uv run python -m app.hfsync status   # dirty rows, nothing moves
uv run python -m app.hfsync push     # local -> Supabase
uv run python -m app.hfsync pull     # Supabase -> local
```

`--source wealth|trading` restricts to one database. Local bookkeeping
(`hfsync_state`, `hfsync_meta`) is created lazily in each database — it
tracks each record's rev and content hash, which is how a push finds
changed rows without touching any write path, and how a pull knows its
last-seen revision.

## RPi4 (later)

The Pi runs the same backend; its sync is the same two calls:

1. `pull` hydrates empty databases from the dataset (ids travel with the
   records, so every device names the same rows the same way).
2. Run, then `push` publishes what changed. A cron or the desk's supervisor
   can call `python -m app.hfsync push && python -m app.hfsync pull` on a
   schedule; order matters (push first, so a conflict is reported against
   what you wrote rather than silently adopted).

Conflicts resolve remote-wins on pull; `push` reports conflicts without
overwriting the remote. The Pi needs `SUPABASE_URL`,
`SUPABASE_SERVICE_ROLE_KEY` and `TRADING_PAPER_EQUITY_START` in its env.

## The €25,000 demo

`uv run python scripts/seed_demo.py` seeds €13,000 of wealth (€10,000 of
ETFs/shares at "Demo Broker" + €3,000 cash at "Demo Bank") and a €12,000
paper account (baseline equity point, `paper_account`/`engine_state`
records), then pushes it all to Supabase. It refuses a non-empty database.
`TRADING_PAPER_EQUITY_START=12000` keeps the desk's own start equity
aligned.
