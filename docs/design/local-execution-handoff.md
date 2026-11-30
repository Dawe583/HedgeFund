
# Local paper and research implementation plan

> **Execution:** David runs this locally or gives one work package at a time
> to a coding agent. A passed package authorizes the next named package, not
> live trading, an infrastructure change, or a strategy promotion.

**Goal:** Reproduce the checked-in baseline, finish paper verification, and
leave measured results and a clear decision for each remaining workstream.

**Architecture:** The wealth app and trading desk can share a database on the
owner's host; use separate scratch SQLite files for verification. The
roster-driven Nautilus paper desk, legacy `PaperEngine`, historical carry
replay, and Hyperliquid live-data test harness are **different paths**. Evidence
for one does not verify another.

**Stack:** Python 3.12 + uv, FastAPI, NautilusTrader, SQLite, Node 22+, npm.

---

## Read first: handoff baseline

**Status: living roadmap, not a final handoff.** Source baseline is
[`645ba3c`](https://github.com/Dawe583/HedgeFund/commit/645ba3c68791ffd63785448cb10666497d558ea8).
Refresh this table when an engine change lands or a soak verdict is recorded.
David decides when to start the local handoff. Use this document, rather than
the historical [90-day plan](plan-90day-2026-11-27.md), to choose what to execute next.

| Evidence | What it establishes | What it does not establish |
| --- | --- | --- |
| [Legacy exit fixes](https://github.com/Dawe583/HedgeFund/pull/22) ([timeframe](https://github.com/Dawe583/HedgeFund/pull/13), [trailing causality](https://github.com/Dawe583/HedgeFund/pull/18)) | The legacy engine closes against new, chronological, matching candles; a newly computed trailing stop acts on future candles. | Earlier legacy fill/return results affected by the defect remain invalid. |
| [Trading perimeter](https://github.com/Dawe583/HedgeFund/pull/11), [statement-date reconciliation](https://github.com/Dawe583/HedgeFund/pull/14), [cold-start rails](https://github.com/Dawe583/HedgeFund/pull/20) | Fail-closed writes and release gate, same-date valuation, and readable empty rails. | No real statement reconciliation or audited live venue path. |
| [Shared kernel signal cutoff](../../backend/trading/kernel.py) | Paper and replay enforce the same signal cutoff in one place without an extra DataFrame slice. Archived BTCUSDT replay preserved fills and equity. | No new live fill or strategy-return evidence. |
| [Carry accounting](https://github.com/Dawe583/HedgeFund/pull/8), [realized funding ingest](https://github.com/Dawe583/HedgeFund/pull/19), [unmarked settlements](https://github.com/Dawe583/HedgeFund/pull/21) | Repairs landed for historical measurement; raw rates are not a substitute for certified marks. | No streaming two-leg carry desk. |
| [Offline carry paper book](https://github.com/Dawe583/HedgeFund/pull/27) | Both simulated legs commit together; missing quotes or due funding block transitions; marked settlements are credited once across restart. One archived BTCUSDT round trip reconciled net cash. | No live feed, fill quality, legging or margin model, or prospective return evidence. |
| [Cutoff join](https://github.com/Dawe583/HedgeFund/pull/23), [desk gap grid](https://github.com/Dawe583/HedgeFund/pull/24) | Landed: pre-certification rates stay out of the backtest join; paper catch-up honors each candle grid. | The older soak SHA does not include either fix. |
| [Old carry verdicts](https://github.com/Dawe583/HedgeFund/pull/25) | The research API projects superseded carry rows as `void` and preserves the recorded verdict and budget spend. | The original rows are historical; an old pass is not authority for promotion. |
| 24h Hyperliquid-fed paper soak | Started on [`de7a83d`](https://github.com/Dawe583/HedgeFund/commit/de7a83d990da95bd08037d83d48c211f62c0be9c) with four kernel strategies, RandomControl, and five legacy variants. Planned end: 2026-11-30 16:11 UTC. Final verdict pending. | Not a stock Binance desk validation, not an L-carry run, not a verification of later fixes. Recorded funding rates are not booked funding. |
| [Independent profit replay](../research/independent-profitability-2026-11-29.md) and [corrected carry replay](../research/corrected-l-carry-2026-11-29.md) | The corrected same-era research gate passed 8/15 carry cells on one-leg notional; the independent two-leg net returns on committed capital all trailed cash. | No fresh holdout or capital case. The declared and registered carry bands differ. |
| [Trading dashboard](https://github.com/Dawe583/HedgeFund/pull/12), [candle-store benchmark](../research/candle-storage-comparison.md), [L2 fill comparison](../research/l2-fill-comparison.md), [factor quantiles](../research/factor-quantiles.md) | Dashboard refresh and scoped quant tools are already available. | Benchmarks/diagnostics are not grounds for a storage migration, fill certification, or strategy adoption. |
| [Optional Rust label accelerator](../../backend/native/README.md) | Legacy ML training produces the same ATR-band labels faster on archived candles. Default installs keep the Python path. | No change to fills, execution latency or strategy returns. |
| Hyperliquid paper-desk funding | Each bar close pulls public `fundingHistory` and books hourly settlements on open positions through the shared kernel funding path. Booked funding persists per open position, so a restart neither drops nor repeats it. Deterministic tests cover parsing, retry, restart equity. | Mark is the 1h trade-candle open, not the oracle price. Not yet observed in a soak. Rebuilding features costs about 8 ms per bar close at 1,500 bars, so no new Rust was added. |

### Model work contract

1. Start with P0. Then do P1 → P2 → P3; after P1, P4 is independent of venue access.
   P5 is research-only. Do P6 once the evidence exists; none of these steps enables orders.
2. Run shell blocks on macOS/Linux from the repo root unless a block says
   otherwise. Keep one branch and one package per task; do not refactor first.
   If a regression is real, add a deterministic failing test, record its
   expected reason, make the smallest fix, rerun it and the package checks.
3. For each package record: `P# / PASS | FAIL | BLOCKED | INSUFFICIENT DATA`,
   tested commit, host/venue and UTC interval where relevant, commands,
   expected vs actual, and artifact paths. Store private logs and DBs locally,
   not in Git. Commit only scoped changes and sanitized evidence.
4. If paths or test names have drifted, identify the exact replacement from
   `git log` and `git grep`, or stop and report. Never change a test, limit,
   sample floor or acceptance threshold just to obtain a passing result.
5. Stop before installing jobs, writing an existing owner DB, handling any
   wallet or venue credentials, publishing, promoting a strategy, or setting
   `TRADING_LIVE_TRADING=true`. A coding agent should report the exact next
   action to David instead. Keep runtime services bound to loopback for P0–P2.

## P0 — Reproduce the repository baseline (start here)

**Inputs:** Clean checkout of `Dawe583/HedgeFund`; Git, uv, Node 22+ and curl.
Use [GitHub Actions](https://github.com/Dawe583/HedgeFund/actions/workflows/ci.yml)
for the required checks; historical instructions that say there is no CI are
not current. Never use `reset --hard` or overwrite a dirty owner's checkout.

```bash
(
  set -eu
  test -z "$(git status --porcelain)" || { echo "Stop: dirty checkout"; exit 1; }
  git fetch origin main
  git switch main
  git merge --ff-only origin/main
  test "$(git rev-parse HEAD)" = "$(git rev-parse origin/main)" ||
    { echo "Stop: local main differs from origin/main"; exit 1; }
  git rev-parse HEAD
  uv --version && node --version && npm --version
  (cd backend && uv sync --locked --dev --group research &&
    uv run --locked --group research pytest -q)
  (cd frontend && npm ci && npm run build && npm test)
)
```

**Pass:** Both checks exit zero; write down the tested SHA and counts. The
workflows also run isolated Alphalens and offline L2 tests; use the exact
commands in [CI configuration](../../.github/workflows/ci.yml) if touching
those files. A lockfile or platform failure is a blocker, not a reason to
regenerate dependencies. For the rest of P0, use a shell that can keep the
API running and a second terminal for the requests.

```bash
# Terminal A, repo root: keep these paths for this package only.
umask 077
export HF_RUN="$(mktemp -d -t hedgefund-p0.XXXXXX)"
export DATABASE_URL="sqlite:///$HF_RUN/wealth.db"
export TRADING_DATABASE_URL="sqlite:///$HF_RUN/trading.db"
export TRADING_DATA_DIR="$HF_RUN"
export TRADING_LIVE_TRADING=false TRADING_AGENTS_ENABLED=false
printf 'Scratch: %s\n' "$HF_RUN"
cd backend && uv run --locked uvicorn app.main:app --host 127.0.0.1 --port 8000
```

```bash
# Terminal B: confirm Terminal A owned the port and completed startup first.
(
  set -eu
  for route in health trading/status trading/positions trading/rails \
    trading/divergence trading/predictions/latest ledger/budgets; do
    printf '\n%s\n' "$route"
    curl --fail --silent --show-error --max-time 10 "http://127.0.0.1:8000/api/$route" ||
      { printf 'Stop: %s failed\n' "$route" >&2; exit 1; }
  done
)
```

**Pass:** All endpoints respond with JSON; on a fresh scratch DB there are no
real positions and empty rails are readable. The ledger reads a separate
research store; its data is not proof of what this app DB contains. Do not
copy private databases to make an empty view populate. If checking the
dashboard locally, run `npm run dev -- --host 127.0.0.1 --port 5173 --strictPort`
from `frontend/`, open the Trading view and confirm empty states are not shown
as a running desk. Stop both processes with Ctrl-C and keep the evidence.

## P1 — Verify paper behavior without a venue

**Owner:** Local model. **Files:** [desk runner](../../backend/trading/desk/runner.py),
[node](../../backend/trading/desk/node.py), [legacy engine](../../backend/trading/paper.py),
[risk and release tests](../../backend/tests_trading/test_hardening.py).
Run from the repo root:

```bash
(cd backend && uv run --locked --group research pytest -q \
  tests_trading/test_desk.py tests_trading/test_feed_watchdog.py \
  tests_trading/test_binance_history.py tests_trading/test_divergence.py \
  tests_trading/test_rails.py tests_trading/test_trailing.py \
  tests_trading/test_hardening.py tests_trading/test_registry.py \
  tests_trading/test_gateway_auth.py tests_trading/test_write_auth.py)
```

**Pass:** Zero failures. Before changing behavior, read
`test_restart_rearms_position_and_preserves_economics`,
`test_kill_switch_trip_survives_restart_and_reset_recovers`, and
`test_subscription_death_shape_restarts`. Preserve one desk worker, original
entry economics on restart, latched risk state, gap accounting, and fail-closed
writes/release. A skip of a relevant test is not evidence of that property.
These tests use fixtures; do not substitute the historical
[`run_negative_control_load.py`](../../scripts/run_negative_control_load.py)
as an offline test (it fetches Binance Futures history).

## P2 — Verify the stock Binance paper desk from the intended host

**Owner:** David or a local model in an authorized host/session. The
executable host path for P2+P3 is
[paper-desk-host-runbook.md](paper-desk-host-runbook.md) — since
2026-11-29 it runs the **Hyperliquid** desk as primary (`--venue
hyperliquid`; the Binance block below is now the optional path the
runbook keeps). The API kill-switch drill below works for the
Hyperliquid desk unchanged: its halt check reads the same control DB
the API writes. **Requires:**
P1 green, a fresh private scratch DB, no existing runner on that scratch
directory. Read [the soak runbook](../research/paper-soak-runbook-2026-11-28.md)
sections 5–7 for drills and scoring; use the isolation steps below instead of
its production-DB launch. Do not open an existing desk roster.

1. Probe the public REST route actually used by the desk (no credentials):

   ```bash
   curl --fail --show-error --silent --max-time 15 \
     'https://fapi.binance.com/fapi/v1/klines?symbol=BTCUSDT&interval=1h&limit=2'
   ```

   **Pass:** HTTP 200 with kline rows. HTTP 451 means `BLOCKED: Binance
   ineligible from this host`; no proxy workarounds and no silent venue swap.
   A REST pass does not yet prove WebSocket data or a fill.

2. Create the scratch roster, verify the resolved configuration and start
   exactly one foreground runner. Run this as a shell block; an error ends
   the subshell before launch:

   ```bash
   (
     set -eu
     umask 077
     export HF_RUN="$(mktemp -d -t hedgefund-p2.XXXXXX)"
     export TRADING_DATABASE_URL="sqlite:///$HF_RUN/trading.db"
     export TRADING_DATA_DIR="$HF_RUN"
     export TRADING_LIVE_TRADING=false TRADING_AGENTS_ENABLED=false
     printf 'Scratch: %s\n' "$HF_RUN"
     cd backend
     uv run --locked python ../scripts/register_negative_control.py \
       --db "$TRADING_DATABASE_URL" --symbol BTCUSDT --seed 42
     uv run --locked python - <<'PY'
   import os
   from trading.config import get_settings
   from trading.desk.runner import resolve_roster_specs
   from trading.models import make_engine, make_session_factory

   cfg = get_settings()
   assert cfg.database_url == os.environ["TRADING_DATABASE_URL"]
   assert cfg.data_dir == os.environ["HF_RUN"] and not cfg.live_trading
   specs = resolve_roster_specs(make_session_factory(make_engine(cfg.database_url)))
   assert [(s.bot, s.symbol, s.timeframe) for s in specs] == [
       ("randomctl-v1", "BTCUSDT", "1h")
   ]
   PY
     uv run --locked python -m trading.desk.runner >>"$HF_RUN/desk.log" 2>&1
   )
   ```

   In another terminal, inspect the printed scratch directory. Expect
   `desk-worker.lock`, a seeded `randomctl-v1`, a node-running log, and
   60-second STATUS lines. Watch until a **new closed 1h bar** advances
   `bars_processed`; a live quote or seeded history is not a processed bar.
   An empty roster exits 0 and is not a passed soak; exit 2 means a worker
   owns the lock; exit 3 means the feed watchdog fired. Do not decrease the
   stale interval to manufacture a failure.

3. Score the full window and the logged drills. For the restart drill, record
   exact scratch path, stop cleanly and confirm final STATUS. In the launch
   block above, replace the `mktemp` assignment with that printed path,
   check `test -f "$HF_RUN/trading.db"` before running, and skip
   registration. This appends to the existing log instead of erasing the
   pre-restart evidence. A graceful Ctrl-C is not a hard crash. Record close
   ordering, misses/backfills, heartbeat errors, restart times, and whether
   HALT/kill-switch vetoes, re-arm, a fill and a closed trade were observed.
   No open position during restart means re-arm is unexercised, even if the
   process restarted cleanly.
4. For the HALT drill, create a `HALT` file in the P2 scratch directory and
   verify the desk vetoes the next eligible entry. Remove only the file you
   created to end the drill. For the API kill-switch drill, stop P0's API
   and start a new loopback `app.main:app` using P0's launch command, but
   set `HF_RUN` to the exact P2 directory, `TRADING_DATABASE_URL` to its
   `trading.db`, and `TRADING_DATA_DIR` to that same directory. Keep the
   wealth DB scratch and use a temporary local `TRADING_ENGINE_TOKEN`.
   The runner does not serve HTTP; using P0's original DB checks nothing
   about P2. Confirm the API shows the P2 bot's heartbeat before
   authenticated `POST /api/trading/kill-switch` with
   `{"enabled":true,"note":"P2 scratch drill"}`. Verify the manual latch and
   a veto on an eligible entry. For a deliberate scratch-only reset, send
   `{"enabled":false,"note":"P2 scratch drill complete"}`. No eligible entry
   while halted means veto behavior was not exercised; the deterministic
   tests in P1 are separate evidence.

**Pass:** A successful startup and a new bar is a connectivity smoke, not
a soak pass. Score the 24h soak criteria separately: log continuity, no
unrecovered bars or heartbeat errors, and explicitly scored drills and vetoes.
Use `TRUNCATED` for an incomplete externally interrupted window, `FAIL` for
a desk failure, and `INSUFFICIENT DATA` for unexercised behaviors or fewer
than 30 closed trades per side of the distributional comparison. Report
realized and unrealized P&L separately; if no closed trade, no measured
realized return. Do not count observed funding as booked P&L.

## P3 — Make the paper host repeatable (owner decision)

**Requires:** P2 results and David's chosen host and maintenance window.
The repo has [systemd units](../../deploy/systemd/) and
[deployment notes](deployment-and-access.md), not proof they are installed
or healthy. A Mac foreground run does not verify continuous supervised
operation. A model can inspect and prepare; David installs on his host.

1. Fill a host sheet: OS/arch, storage paths, all db owners, single supervisor,
   venue (probe result and date) and closed-bar results, app reachability,
   backup location.
   For Linux, inspect `hedgefund-engine.service`, `hedgefund-web.service`,
   `hedgefund-backup.timer` and `hedgefund-ops-check.timer`. Render host-local
   paths on copies and run `systemd-analyze verify` on the rendered units
   before installing or enabling anything. Do not combine cron and systemd
   restarters for the same runner.
2. Inventory the actual `DATABASE_URL` and `TRADING_DATABASE_URL` paths
   without logging environment contents. If both point to the same SQLite
   file, test one restore; otherwise David needs a backup and restore for
   **each** file. The shipped backup service calls `app.backup` for the
   wealth DB only. Restore each taken backup into a fresh scratch file
   via SQLite's online backup API and run `PRAGMA quick_check;` there:

   ```bash
   # Run from the repo root; rerun for the second DB.
   (
     set -eu
     umask 077
     test -f "$BACKUP_FILE"
     mkdir "$RESTORE_DIR"
     uv run --locked --project backend python - "$BACKUP_FILE" "$RESTORE_DIR/restored.db" <<'PY'
   import sqlite3
   import sys
   from pathlib import Path

   source = Path(sys.argv[1]).resolve(strict=True)
   with Path(sys.argv[2]).open("xb"):
       pass
   with sqlite3.connect(source.as_uri() + "?mode=ro", uri=True) as src:
       with sqlite3.connect(sys.argv[2]) as dst:
           src.backup(dst)
           assert dst.execute("PRAGMA quick_check").fetchall() == [("ok",)]
   PY
   )
   ```

   Set `BACKUP_FILE` to the backup and `RESTORE_DIR` to an unused scratch
   subdirectory per file before running. Point the P0 read checks at the
   restored copies; record SHA, UTC backup time and results. Never copy
   only a running WAL-mode DB's main file.
3. On the chosen host with the scratch roster, score one restart, one HALT
   drill and an exit-code-3 response if actually reproduced. Rehearse the
   backup timer only in a disposable service account or VM with its own
   `$HOME/HedgeFund` checkout, scratch DB, no production `.env` and no
   `HEDGEFUND_BACKUP_DEST`. The script writes to
   `$HOME/hedgefund-backups` even with a scratch DB URL; never run the
   rehearsal under the owner account. Verify that the disposable archive
   gets a backup and stamp and passes restore; otherwise mark the timer
   untested. If anything fails, stop the test unit, confirm the desk lock
   is no longer held, and do not start or restore over the real DB.

**Done:** Host responsibilities, exit behavior, and tested restore are
recorded. Without a provisioned host this package stays `BLOCKED`; do not
stand up a cloud service, widen network access, or start live execution.

## P4 — Bring up prediction cadence, then improve the ledger only if needed

**Requires:** P1 for code checks; owner's research tape and trusted **existing**
ML artifacts for a data-bearing run. No training or new candidate search.
Run the scanner against a scratch app DB. The CLI uses the checkout's
`backend/data/ml_artifacts/` and accepts SQLite URLs, not plain paths.

```bash
# Replace the path with an absolute path to a scratch backup of the research DB.
RESEARCH_COPY=/absolute/path/to/research-copy.db
(
  set -eu
  umask 077
  test -f "$RESEARCH_COPY"
  PRED_RUN="$(mktemp -d -t hedgefund-p4.XXXXXX)"
  cd backend
  for attempt in 1 2; do
    uv run --locked python ../scripts/scan_predictions.py \
      --research-db "sqlite:///$RESEARCH_COPY" \
      --app-db "sqlite:///$PRED_RUN/app.db" >"$PRED_RUN/scan-$attempt.json"
  done
  printf 'Compare %s/scan-{1,2}.json\n' "$PRED_RUN"
)
(cd backend && uv run --locked pytest -q \
  tests_trading/test_prediction_api.py tests_trading/test_ledger_api.py)
```

1. Compare both JSON outputs on unchanged input: first run finds usable
   artifacts and inserts/scans; second adds zero identical keys and does not
   rescore completed outcomes. An explicit `no artifacts` or stale candle
   set is `BLOCKED` for cadence proof, not green. On fresh input verify
   scoring at the horizon, with counts per symbol/timeframe/artifact kind,
   not pooled across timeframes.
2. Propose a single hourly job after completed ingestion, with explicit DB
   URLs, checkout path, and captured exit/status. David approves and installs
   it. For two consecutive runs, compare candle completeness and each
   expected series' latest prediction timestamp. Frozen inference can
   advance on new candles; rolling predictions only advance when the
   offline producer refreshes the rolling artifact. An unchanged rolling
   timestamp after that series' next eligible closed candle is stale,
   not a passed freshness check.
   Record the producer cadence or leave rolling freshness unverified; do
   not add retraining to the scanner. Roll back by disabling only the job. See
   [scanner docs](../../scripts/scan_predictions.py) for macOS and cron options.
3. The [budget API](https://github.com/Dawe583/HedgeFund/pull/10) is already
   implemented; don't rebuild it. If David still needs equity drill-down,
   inspect `backend/trading/api/ledger.py`, `frontend/src/api/tradingLedger.ts`
   and `frontend/src/components/LedgerBrowser.tsx`. Only link rows to a curve
   with a verified run identifier; show “no curve recorded” otherwise.
   Add one API test for a missing or unmatched run and a UI unit case for
   each mapped state, then repeat P0 checks. Don't infer a curve from summary
   stats or give a void/untestable row a green badge.

## P5 — Carry research, not a deployment project

**Starts after P1; no strategy admission.** Read the two carry reports above.
Reproduce the independent method on checksum-verified Binance Public Data
and a scratch archive cache, or report data unavailable. Do not overwrite the
historical ledger or retune against the reported period.

```bash
(cd backend && uv run --locked pytest -q \
  tests_trading/test_independent_profitability.py tests_trading/test_carry.py \
  tests_trading/test_carry_paper.py \
  tests_trading/test_funding.py tests_trading/test_search.py)
# Optional archive replay: network, disk and time required, no API keys.
(
  set -eu
  umask 077
  PROOF="$(mktemp -d -t hedgefund-p5.XXXXXX)"
  printf 'Scratch: %s\n' "$PROOF"
  cd backend
  uv run --locked python -m scripts.independent_profitability \
    --cache "$PROOF/archive" >"$PROOF/replay.json"
)
```

1. Check the archive fingerprint and fixed UTC window against the report.
   Use base and stress costs and committed capital for the cash comparison.
   Missing mark, missing candle, or incomplete join means untestable—not
   zero funding. Treat the corrected-engine verdicts and independent replay
   as separate experiments. No old phase-B pass is a fresh holdout.
2. Ask David to sign off on a frozen protocol before collecting prospective
   observations: one always-on BTC pair, both legs and committed collateral,
   start/end UTC windows, costs/spreads, cash benchmark, settlement order,
   margin/reserve policy, minimum sample, invalidation conditions. Resolve the
   3/5 bp declaration vs 0.3/0.5 bp code mismatch explicitly before proposing a
   filtered variant. No threshold selection on reported data.
3. **Offline book implemented in [#27](https://github.com/Dawe583/HedgeFund/pull/27).**
   The scratch book simulates a single fixed-size long-spot / short-perp
   round trip and reconciles both legs, signed funding and fees. Run the
   tests above for missing-leg and missing-mark handling, concurrent duplicate
   funding, and recovery across consecutive settlements. The archived
   2024-07-01 BTCUSDT smoke uses historical top-of-book quotes and a settlement
   mark-bar proxy; it verifies accounting, not strategy profitability.
   Do **not** connect a trading adapter or put carry into the generic roster.
   A live market-data collector, an audited pair execution model, and an
   accrual-aware divergence budget each need separate specification/approval.

**Done:** Reproduction and frozen decision note, or a specific blocker.
There is no capital case while net returns on full capital trail cash,
prospective evidence is absent, or two-leg operational risks are unmeasured.

## P6 — Close the paper audit without promoting anything

**Owner:** Local model prepares the decision record; David owns any policy
decision. Update evidence separately from historical
[M5 audit](../research/live-readiness-audit-2026-11-26.md) and
[pre-soak addendum](../research/m5-audit-update-2026-11-28.md). Record:

- P2, the Hyperliquid-fed soak, and P3 separately: SHA, venue, dates, what
  ran, result and evidence. No transferring a result across revisions.
- Signals, attempts, fills and closes, exclusions, sample sizes, realized
  fees and still-unbooked funding. No pooling kernel/legacy books.
- Status for venue fills/latency, bounded margin and collateral, reconciled
  statements, tax/legal, and owner signoffs. An unknown is a blocker.
- **Decision:** Keep paper-only. No model signs a risk attestation, enables
  a mandate, submits an order, deploys or publishes anything from this roadmap.

Copy this prompt for a local coding agent:

> Execute only P0 (then stop) in this file. Use a clean checkout, the pinned
> dependencies and scratch SQLite. Report the tested SHA, each pass/fail and
> the first blocker with evidence. Do not modify an existing DB or deploy.
> For the next run, replace P0 with the one package David assigns.
