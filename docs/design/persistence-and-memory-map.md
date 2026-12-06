# Persistence and memory map — current implementation

Date: 2026-12-06. Status: descriptive map of the code as it exists now, not a
new design. This file is deliberately explicit because the older architecture
documents describe the target one-database topology while the running system
already separates owner records, control-plane rows, isolated paper books, and
replaceable market data. When code and prose disagree, the schema classes and
configuration named here win and this file should be corrected.

## The stores

| Store | Default location | Schema / writer | Owner and irreplaceability | Readers |
| --- | --- | --- | --- | --- |
| Wealth platform DB | `backend/data.db` (`DATABASE_URL` override) | `backend/app/models.py`; wealth FastAPI routers | Owner records: institutions, snapshots, holdings, real assets, liabilities, cash flow, plans, goals, transactions, watchlists, chat/chain history. Irreplaceable. Back up before migration and by `scripts/pi-backup.sh`. | Wealth API and frontend; some trading control rows when the trading DB points here. |
| Trading control DB | `backend/data.db` by default (`TRADING_DATABASE_URL` override) | `backend/trading/models.py`; registry, control API, desk control plane | Lifecycle and operator-control records: strategies/versions/states, approvals, mandates, order cards, audit rows, kill-switch state, risk events and agent memory for the configured control book. Irreplaceable. | Trading API, desk runner, prediction scan writer, sync. |
| Hyperliquid paper book | `${TRADING_DATA_DIR:-backend/data}/hyperliquid-paper/desk.db` | Same `trading.models` schema; `trading.desk.runner --venue hyperliquid` | A separate paper book so Hyperliquid fills/signals/equity never pool with the legacy/default book. Still important evidence, but disposable in a scratch verification run. It has its own worker lock and HALT sentinel in the same directory. | Hyperliquid desk runner and Trading API with `?venue=hyperliquid`. |
| Research market-data DB | `backend/data/research.db` | `trading.models` candle/funding/ingest tables plus research/search ledger tables | Replaceable market tapes and research provenance. Bulky but re-fetchable or recomputable; never owner wealth records. Validation evidence rows copied into the app DB are the durable verdict surface. | Research CLI, validation, factor/carry tooling, prediction scanner. |
| Collector snapshot DB | `backend/data/market_data.db` (`MARKET_DATA_DB` override) | `backend/app/market_data.py`; `trading.market_data_collector` | Replaceable normalized snapshots of the read-only market API: quotes, history, funding, macro/news/calendar panels, collector run errors, and allocation proposals. Never order or wealth state. | `/api/market/collected`, `/api/market/allocation`, the Terminal allocation panel, future paper research. |
| ML artifact files | `backend/data/ml_artifacts/` | Offline training/research producers | Model artifacts and rolling/frozen prediction inputs. Replaceable only if the producing notebooks/scripts and tapes survive; not training output of the hourly scanner. | `scripts/scan_predictions.py`; prediction API. |
| Cloud sync dataset | Supabase `hf_sync_*` tables | `backend/app/hfsync.py`; migration `supabase/migrations/20261202150000_hf_sync.sql` | A generic JSON mirror of selected owner/trading rows for the RPi/cloud topology. Not the primary schema and not a backup substitute: local SQLite remains authoritative inside a sync revision. | `app.hfsync push/pull/daemon`; owner-operated machines only. |
| Durable lesson file | `docs/LESSONS.md` in the checkout | prime-agent/curator path | Cross-session distilled operator/strategy lessons. It is text evidence in git/worktree form, not a database log. | Agent prompt retrieval appends ranked tail lines. |

The important boundary is not “one SQLite file versus many”; it is **record
ownership**. Wealth and lifecycle/control rows are records. Market tapes,
collector snapshots, caches and most research inputs are replaceable data.
A migration or sync must never blur those classes.

## Agent memory lifecycle

`trading.models.AgentMemory` (`agent_memory`) is the trading agent's layered
memory event row:

- `bot`: one bot name or `*` for desk-wide experience.
- `tier`: `working`, `shallow`, or `deep`.
- `kind`: `outcome`, `lesson`, or `reflection`.
- `content`: bounded text (1,024 characters in the model, truncated to 1,000
  by the writer).
- `importance`: 0–1 ranking weight.
- `pnl_pct`: optional outcome magnitude.
- `created_at`: event time; indexed with `(tier, bot, created_at)`.

`trading/agents/memory.py` owns the lifecycle:

1. A closed trade writes a working-tier outcome. Large moves or confident
   losses also write a shallow memorable outcome immediately.
2. Every closed trade writes a shallow lesson. The normal lesson path is
   deterministic heuristic text; the engine must keep learning without an
   OpenRouter key.
3. Every fifth outcome window since the last deep row triggers extended
   reflection. An LLM is tried at low priority; without it a heuristic
   consolidation is written. The result is stored as a deep reflection and
   also as an `AgentInsight` tagged `learning`/`reflection`.
4. Retrieval ranks deep rows first, then shallow, then importance and recency;
   a bot-specific query includes rows for that bot plus `*`. Analyst,
   reviewer, quant and forecaster prompts consume this context block.
5. Decay deletes working rows older than 7 days and shallow rows older than
   30 days. Deep reflections persist. Because pruning is deletion, memory is
   a learning cache layered over the immutable trade/evidence rows — it is
   not itself the audit log.

Memory writes are best-effort inside the trading loop: failures are logged
and must not interrupt trading-risk handling. A missing memory row therefore
means reduced prompt context, not missing trade evidence.

## Main data flows

1. **Wealth writes:** user-confirmed frontend actions → wealth routers →
   `app` models in `data.db`. The trading write plane is separately token
   protected and fails closed when the token is absent.
2. **Paper desk boot:** `scripts/pi-bootstrap.sh` registers the explicit
   paper-only DataMomentum experiment in `hyperliquid-paper/desk.db`, then
   `trading.desk.runner --venue hyperliquid` reads that roster. Registration
   is not validation: params carry `paper_only`, and lifecycle promotion is
   refused. The negative control remains an explicit operator act through
   `scripts/register_negative_control.py`.
3. **Desk evidence:** Hyperliquid public data → Nautilus paper execution →
   trades/signals/equity/risk rows in the isolated book; shared control rows
   (kill-switch/heartbeat) stay in the control DB. Strict warm-up requires
   at least 130 closed Hyperliquid candles before a symbol seeds; missing
   history is a boot refusal, not silent trading on a partial frame.
4. **Collector:** systemd `hedgefund-market-data.service` calls read-only
   `/api/market/*` endpoints every minute and writes snapshots to
   `market_data.db`. The exact quant universe is BTC/ETH/SOL plus
   Hyperliquid HIP-3 `xyz:SP500`, `xyz:NVDA`, `xyz:GOLD`. Yahoo/Nasdaq
   equity extras may fail externally; those errors are recorded rather than
   stopping quant snapshots.
5. **Allocation:** `/api/market/allocation` reads only collector snapshots
   and emits transparent target weights. It is a proposal with no order path;
   validated strategies and lifecycle gates remain the only execution route.
6. **Prediction cadence:** `hedgefund-predictions.timer` runs
   `scripts/scan_predictions.py` hourly. The scanner reads precomputed ML
   artifacts and `research.db`, writes prediction rows to the app/control DB,
   scores elapsed horizons, and never trains.
7. **Alerts:** `hedgefund-alerts.timer` runs `scripts/alert_egress.py` every
   15 minutes. Without `TRADING_ALERT_WEBHOOK_URL`, egress-off is explicit;
   no alert is fabricated as delivered.
8. **Backup:** `hedgefund-backup.timer` backs up the wealth/platform DB.
   Hyperliquid and control DB restore drills remain separate operational
   evidence because each distinct SQLite file needs its own restore proof.
9. **Sync:** `app.hfsync` mirrors selected owner/trading rows as JSON records
   into Supabase. Candles, funding rates, ingest runs, caches, settings,
   chat/chain history and re-fetchable market data deliberately do not sync.

## What must stay true

- No collector, allocator, memory lesson, LLM response or sync row may place
  an order. Execution remains behind validated strategy lifecycle gates.
- `paper_only` strategy params are part of the registered version and cannot
  be edited away after registration.
- Missing market data must be visible as empty/unavailable evidence or a boot
  refusal, never filled with invented values.
- Private SQLite files and `.env` stay out of git. This document maps their
  shape; it does not publish their contents.
