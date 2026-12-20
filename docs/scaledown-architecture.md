# ScaleDown architecture — the module contract

One page, one rule, and every module in `backend/scaledown/`, `backend/app/scaledown_chat.py`
and `backend/trading/scaledown_*.py`. ScaleDown's task models are optional
here: `SCALEDOWN_API_KEY` is what turns a paid path on, and without it every
call returns `None` and the caller keeps the path it had before ScaleDown
existed. That is why every "failure mode" below reads the same way — the
answer is always the caller's own fallback, never an exception, never an
invented number.

This file is the contract. It describes what each module **reads**, what it
**writes**, which **systemd unit** runs it, which **test** covers it, and what
happens when the model or the store is unavailable. Where the code and this
table disagree, the code wins and this file is the bug.

## Invariants

1. **Paper-only. No order path.** No ScaleDown module may import
   `trading.paper`, `trading.kernel`, `trading.rails`, `trading.risk_guard`,
   `trading.desk.node`, `trading.desk.runner`, `trading.desk.live`,
   `app.routers.trading`, `ccxt` or `nautilus_trader`. Three tests parse the
   modules' own imports and fail on any of them:
   `tests/test_scaledown_p1_research.py:541`,
   `tests/test_scaledown_p2.py:824`, `tests/test_scaledown_p3.py:740`.
   `tests/test_scaledown_tools.py:412` holds the same guard for the tool
   registry.
2. **No writes from a model.** A model's answer is validated at the boundary
   (`scaledown_chat.card_fields`, `tools.execute`, `scaledown_events`' closed
   vocabularies, `scenario`'s arithmetic) or refused whole. Nothing a model
   says reaches a record unvalidated.
3. **A report is not a writer.** Every read of a store this process does not
   own goes through `mode=ro` (`tools._rows`, `metrics._ro_rows`,
   `scaledown_research._ro`, `scaledown_postmortem`), so a read can neither
   create a file nor change a row.
4. **Two files, two owners.** The gateway's cache and call log live in
   `scaledown_gateway.db`; the loops' own rows live in `scaledown_ops.db`.
   Neither is the app's `data.db` and neither is the desk's `data/research.db`.
5. **The cache marker's prefix is never edited.** `scaledown_chat` may not
   touch the head of a chat request (the picture and its acknowledgement),
   the newest turns, a call/result pair, or a pending card.

## The stores

| file | tables | written by | read by |
|---|---|---|---|
| `backend/data/scaledown_gateway.db` (`SCALEDOWN_GATEWAY_DB`) | `cache`, `calls` | `cache`, `metrics` | `gateway`, `budget`, `metrics`, `quality_by_model` |
| `backend/data/scaledown_ops.db` | `evals`, `prompt_experiments`, `briefs`, `scenarios`, `digests`, `events`, `postmortems`, `alerts`, `filings`, `research_runs` | `scaledown_eval`, `prompt_lab`, `analyst`, `scenario`, `digest`, `events`, `postmortem`, `alerts`, `filings`, `multiagent` | the read routes in `app/routers/scaledown.py`, `metrics.quality_by_model`, `alerts`, `prompt_lab` |
| `backend/data/scaledown_memory.db` | `documents`, `docs_fts` | `memory` | `memory` (derived state; safe to delete) |
| `docs/research/scaledown-notes.md` | — | `scaledown_research` | `GET /api/scaledown/research` |
| `docs/research/scaledown-news.md` | — | `scaledown_news_watch` | — (a diary) |
| `docs/research/scaledown-digest.md` | — | `scaledown_digest` | — (a diary) |

All three databases are under the git-ignored `backend/data/`.

## The contract table

| module | reads | writes | systemd unit | eval coverage | failure mode |
|---|---|---|---|---|---|
| `scaledown/store.py` | — | creates the parent directory and the file for a **writer** | — | indirect (every store-backed test) | a read path that is not `mode=ro` would create the file; `connect()` is only used by writers |
| `scaledown/cache.py` | `cache` table (SHA-256 of model+payload+system) | `cache` (TTL 24 h, ≤ 2000 entries, expired rows dropped) | — | `tests/test_scaledown_gateway.py` | a miss, an expired row, an unparseable body and an unopenable/errored store all degrade to `None` (no-op on `put`) with one warning log; `_ensure()` re-checks `path.exists()` |
| `scaledown/metrics.py` | `calls` (own file); `evals`, `prompt_experiments` (`mode=ro`, `quality_by_model`) | `calls` (≤ 5000 rows, no payload, no prompt, no key) | — | `tests/test_scaledown_gateway.py` | a failed write is one warning and a lost row; a failed read is an empty summary; a missing table in `quality_by_model` is `None`, never `0.0` |
| `scaledown/budget.py` | `metrics.totals_since` | — | — | `tests/test_scaledown_gateway.py` | no rate and no cap are `0` = "not known", never "free"; over budget is reported, the call still goes out |
| `scaledown/ratelimit.py` | — | in-process counters only | — | `tests/test_scaledown_gateway.py` | the window waits, the breaker refuses for its cooldown and then lets exactly one probe through; a refused call is logged as `circuit_open` |
| `scaledown/gateway.py` | cache; `SCALEDOWN_*` env per call | `cache`, `calls` | — | `tests/test_scaledown_gateway.py`, `tests/test_scaledown_ask.py`, `tests/test_scaledown_api.py` | `None` on every failure: no key, 3 attempts spent on 429/5xx, transport error, non-JSON body, breaker open |
| `scaledown/tools.py` | app db (`crud`, `analytics`), desk db `bot_status`/`open_positions`/`trades`/`backtest_runs`/`risk_events` (`mode=ro`), `data/research.db` `funding_rates` (`mode=ro`), cached quotes, one web search, the weekly economic calendar (cached, fetched on a miss) | **nothing** | — | `tests/test_scaledown_tools.py`, `tests/test_scaledown_ask.py` | an unknown name, a bad body or a wrong type is refused (`None`); a handler that cannot read answers one honest sentence, not a traceback |
| `scaledown/analyst.py` | the tool registry (`portfolio_summary`, `allocation`, `risk_status`) | `briefs` in ops db (≤ 500 rows) | — | `tests/test_scaledown_p3.py` | no key → the facts, no summary, no `at`, no row; a silent model → the facts stand as the summary |
| `scaledown/scenario.py` | `open_positions` (desk db, `mode=ro`), projected holdings (app db) | `scenarios` in ops db | — | `tests/test_scaledown_p3.py` | no positions → an empty answer with its assumptions stated; **no model call at all** — it is arithmetic |
| `scaledown/prompt_lab.py` | `scaledown_eval.GOLDEN`, `prompt_experiments` | `prompt_experiments` in ops db | — | `tests/test_scaledown_p3.py` | no key → `status: disabled`, nothing asked, nothing written; an unknown variant is a `ValueError` before any call |
| `scaledown_eval.py` | the four golden cases | `evals` in ops db (replaced per day, so re-running does not grow it) | — | `tests/test_scaledown_p1_research.py`, `tests/test_scaledown_p1_api.py` | no key → `{"status": "disabled"}` and no file created |
| `scaledown_client.py` | — (re-exports `scaledown.gateway`) | — | — | exercised through the four files that import it: `test_scaledown_p1_research.py`, `test_scaledown_chat.py`, `test_scaledown_ask.py`, `test_scaledown_tools.py` | the same `None`; `enabled()` asks the process's gateway, so the guard and the call cannot disagree |
| `app/scaledown_chat.py` | the built conversation (`chat._messages`) | **nothing** | — | `tests/test_scaledown_chat.py` | `None` → the original history, no hint, no card fields — the same list object, asserted by identity |
| `trading/scaledown_digest.py` | the research loop's `market_snapshot`/`funding_snapshot`/`engine_health`, the research notes | `digests` in ops db + `docs/research/scaledown-digest.md` | `hedgefund-scaledown-digest.service` (21 600 s) | `tests/test_scaledown_p1_research.py`, `tests/test_scaledown_p1_api.py` | no key → nothing read, nothing written; a broken reader becomes a section that says so; unchanged text writes nothing |
| `trading/scaledown_events.py` | one keyless web search | `events` in ops db (keyed by a hash of the event) | `hedgefund-scaledown-events.service` (1 800 s) | `tests/test_scaledown_p1_research.py`, `tests/test_scaledown_p1_api.py` | no key → nothing fetched, nothing written; `kind`/`impact` outside the closed vocabulary are refused at the boundary |
| `trading/scaledown_postmortem.py` | closed paper trades (desk db, `mode=ro`) | `postmortems` in ops db (keyed by a hash of the batch) | `hedgefund-scaledown-postmortem.service` (3 600 s) | `tests/test_scaledown_p1_research.py`, `tests/test_scaledown_p1_api.py` | no key → the ledger is not even read |
| `trading/scaledown_alerts.py` | `events` (`mode=ro`) | `alerts` in ops db, in place | `hedgefund-scaledown-alerts.service` (300 s) | `tests/test_scaledown_p2.py` | a silent classifier falls back to the event's own words and **never answers `noise`**; a rule's row is re-asked when a key arrives, a classifier's row never is |
| `trading/scaledown_filings.py` | watchlist (app db), `app.market`'s cached TV earnings / EDGAR insider readers | `filings` in ops db | `hedgefund-scaledown-filings.service` (3 600 s) | `tests/test_scaledown_p2.py` | no provider → an honest empty feed; no key → the provider fields stand in for the summary; an unreadable watchlist is no symbols |
| `trading/scaledown_research.py` | `data/research.db` candles (`mode=ro`), app db (`mode=ro`), bench results and ledger summary | `docs/research/scaledown-notes.md` | `hedgefund-scaledown-research.service` (900 s) | `tests/test_scaledown_p1_research.py`, `tests_trading/test_scaledown_research.py` | no key → `disabled`, nothing appended; the notes file is the loop's alone |
| `trading/scaledown_news_watch.py` | one web search per cycle (rotating queries) | `docs/research/scaledown-news.md` | `hedgefund-scaledown-news.service` (1 800 s) | `tests/test_scaledown_p1_research.py` | no key → nothing searched, nothing appended |
| `trading/scaledown_multiagent.py` | the tool registry (`toolcall` → `execute` → `summarize`) | `research_runs` in ops db, every step | — (on demand: `POST /api/scaledown/research-run`) | `tests/test_scaledown_p2.py` | no key → a `disabled` run with no steps; a tool outside the registry or arguments the schema refuses are no evidence, and the run says so |
| `scaledown/memory.py` | `docs/research/`, `docs/design/` (markdown) | `scaledown_memory.db` (FTS5, derived) | — | `tests/test_scaledown_p2.py` | an empty corpus and no index → `[]` and no file created; incremental by path+mtime+size |
| `app/routers/scaledown.py` | the gateway's state, ops tables (`mode=ro`), the notes file | **nothing** (except `/research-run`, `/scenario`, `/experiment`, which call their owning module) | — | `tests/test_scaledown_api.py`, `tests/test_scaledown_router.py`, `tests/test_scaledown_p1_api.py`, `tests/test_scaledown_p2.py`, `tests/test_scaledown_p3.py` | every route answers while disabled — zeros, nulls or `disabled`, never an error page |

## What is deliberately not enabled

**`SCALEDOWN_FORECAST=1` stays off.** It is the one ScaleDown call that would
steer a direction (`trading/agents/forecaster.py:97`, `classify` behind the
switch). The engine backtest in `scaledown-eval/backtest_engines.py` measured
it **worse** than the existing path — realized 4-bar direction 0.35 against
0.40 on both HFT 1h and SCALP 4h (`scaledown-report.md`,
`docs/scaledown-integration.md`) — and that is a sample of 20 per engine, not
out-of-sample evidence. The switch stays off until a walk-forward measurement
on data the decision never saw says otherwise.

**`agent_predictions` has a read-only evaluator (no schema migration).**
`AgentPrediction` (`trading/models.py:387`) stores the forecast — direction,
confidence, expected move, price at the timestamp — without an outcome column.
`trading/scaledown_forecaster_eval.py` (CLI:
`python -m trading.scaledown_forecaster_eval`) now joins predictions read-only
(`mode=ro`) against closed venue-selected candles in `research.db` at
`horizon_bars` (default 4), reporting `hit_rate`, `mean_signed_return`,
`small_sample` (`matured_n < 30`), and `by_source`. `SCALEDOWN_FORECAST=1` stays
off until that evaluator reports out-of-sample evidence with `matured_n >= 30`.

## Where the evidence is

```bash
cd backend && uv run pytest -q tests/test_scaledown_*.py tests_trading/test_scaledown_research.py
```

`tests_trading/test_factor_quantiles.py` is skipped unless `alphalens` is
installed (`pytest.importorskip` at module level) — the factor report's own
tests are not part of the gate in a bare environment.
