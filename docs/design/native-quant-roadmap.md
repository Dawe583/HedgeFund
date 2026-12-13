# Native Quant Core: architecture and release gates

Proposed extension to [Hedge Fund OS](hedge-fund-os.md), not a replacement
for its execution, validation or wealth rules. See [delivery plan](../../tasks/plan.md)
and [checklist](../../tasks/todo.md). No live trading or autonomous promotion.

## Starting point and decisions

At the last audit the release pointer and web were at `d17a1ed`, while the
three running workers still used `130dece`. Verify again after power repair.
The shared admission code exists but was not enabled. A loaded extension is
not proof that a particular strategy runs in Rust. The current first-party
exports are `barrier_labels` and `quant_ensemble_signals`. Nautilus already
owns matching and fills. Preserve that single execution path.

| Proposed decision | Why | Revisit when |
| --- | --- | --- |
| One versioned core library, three isolated paper processes | Shared economics without shared mutable positions | Never merge books just to save RAM |
| A separate capture service, not one writer per bot | A restart must not truncate flow or multiply trade volume | Partition by venue only after measured saturation |
| Private immutable market archive plus local query projections | Reproducible research without a remote dependency on every bar | Add a query server only if measured scans miss the budget |
| Python reference and orchestration, Rust for measured hot paths | Avoid changing execution while optimizing research | Reject ports whose gain disappears at the Python boundary |
| Observe before enforcing | A new model, data source or risk cap can change economics | Require explicit review of discrepancies and rollback evidence |

## Target topology

```text
Public venue streams + official REST candles     Licensed sources / ScaleDown
            |                                                 |
  Single active collector per partition              Source adapters
            |                                                 |
  Durable raw log and gap ledger                    First-seen event log
            +---------------------+---------------------------+
                                  v
             Private immutable partitions + versioned manifests
                     |                              |
             verified local mirror           private research workers
                     |                              |
            as-of joins + features <--------- approved code/artifacts only
                     |
      Main / Crypto / TradFlow (one worker and ledger per book)
                     |
      local rails -> shared reservation -> Nautilus paper -> reconciliation
                     |
          private read-only dashboard and operational alerts

Public CI: synthetic fixtures only. Public portal: reviewed research only.
```

Cloud is the preferred home for continuous public-data collection and
batch research, not for the owner's ledger. Use one small always-on worker,
private object storage and disposable batch workers. Initially run the same
collector against fixtures or an isolated host. No requirement for Kubernetes,
Kafka, GPU or ClickHouse. Keep the Pi's local price feed for paper execution;
the archive never injects historical quotes into the running venue. A missing
remote feature or manifest cannot create permission to trade. Only the
co-located paper workers access the local admission database. Never share
SQLite over network storage or run a second active desk in the cloud.

## 1. Data integrity and recovery

**1A - Contract first.** Extend `scripts/collect_trad_asset_quant.py`,
`backend/trading/storage.py` and `backend/tests_trading/test_orderflow.py`
in small slices. Freeze a two-hour fixture with identical timestamps,
legitimate identical prints, retries, a sequence gap, late events and a
restart mid-hour. Preserve venue, instrument type, original symbol, stream,
event ID/sequence, event and receive UTC timestamps, original units, side,
price/size ticks, source version and payload checksum. Version the mapping
between exchange and canonical symbols. Never infer aggressor side from OHLC.
Use venue identity for duplicates; ambiguous identity is a quality flag,
not permission to discard identical-looking trades.

**1B - Isolate capture.** Start with trades and best bid/ask for the three
HIP-3 markets. Keep L1 quotes distinct from depth snapshots and incremental
L2. Persist before acknowledging progress. Recover from a durable cursor
with overlap and deduplication. Rebuild L2 from a snapshot after sequence
loss. Flush bounded buffers; surface overflow and gap intervals. One active
writer per venue/instrument/stream; fence stale writers with a generation
checked at publication. Shadow output uses a different namespace. Revoke
the old writer before switching the canonical projection; do not sum the
desk and collector streams. Preserve the existing official-candle refresh.

Write closed UTC partitions as Parquet/Zstd if supported, with a manifest
of schema, interval `[start,end)`, source, event counts, checksums, gaps,
publication time and high-water mark. Publish the manifest last. Corrections
create new immutable revisions; replay pins a revision. Simulate a crash
before/after publication, a network partition and simultaneous recovery.
Exit: replays match ordered IDs, side volumes and gaps; no partial file or
superseded writer is accepted. On failure retain raw logs and the last good
projection, mark it stale, and withhold affected new signals.

**1C - Hardware and backups, independent of 1A.** No Pi changes while
power is unstable. After repair check current voltage flags and new kernel
events at idle and under representative ingest, backup and replay load.
Proposed soak: 24 hours without a new undervoltage or throttle event.
Distinguish latched history from current bits. Stop on recurrence or I/O
errors. Verify the actual backup unit uses the new sidecar-aware code,
not a stale checkout; compare effective service directories and command
lines. Drill the latest local and off-device snapshots into new private
directories. Include an isolated outstanding admission. Reconcile IDs,
trades, funding, reservations and risk latches: per-file copies are not
an atomic fund snapshot. Test missing member, corruption and disk full.

**1D - Coordinated rollout.** Follow [release acceptance](hedgefund-next-upgrades.md)
and the [paper host runbook](paper-desk-host-runbook.md). Require explicit
restart approval, current backup and a verified previous release. Verify
paper-only mode, leverage ceiling, separate state roots and single writers.
Rehearse an entry freeze that permits exits and rearm; a HALT sentinel
can defer rearm and must not be repurposed or silently cleared. If no such
freeze is available, implement and test it before changing workers.

New Hyperliquid runners recognize `FREEZE_NEW_ENTRIES` in the shared
runtime backend directory. It vetoes only new admissions, without canceling
existing orders or blocking exits or rearm. Confirm it in each process's
status. Older releases do not honor it: before the first adoption there
must be no mixed running old/new workers. Verify protection and the pending
ledger before unfreezing. This marker is independent of `HALT`.

Enable `TRADING_THREE_BOOK_BUDGET=1` consistently on all three workers.
Do not resume new entries during mixed versions. Inspect each process,
fresh portfolio points, first closed bar per bot, unchanged original IDs
and economics, actual rearm fills and both protective acknowledgements.
Add positive per-leg acknowledgement evidence before claiming protection:
absence of `order_failure` alone is insufficient. A rejection, stale feed
or unresolved pending admission blocks acceptance. Roll back code and
configuration as a coordinated set while entries stay frozen; never roll
back ledgers, delete outstanding reservations or force-close positions.

## 2. TradFlow recovery

### Shadow pilot (not the production projection)

Use the locked backend environment on a local POSIX filesystem. Choose a
private, dedicated directory outside the checkout, never a ledger path or
network mount. The collector uses public Hyperliquid `trades` and `bbo`
subscriptions; BBO is not an L2 history. From `backend/`:

```sh
uv run --no-sync python -m trading.shadow_capture --root "$SHADOW_ROOT" --seconds 300
uv run --no-sync python -m trading.shadow_capture --root "$SHADOW_ROOT" --publish-hour-ms "$OPEN_MS"
uv run --no-sync python ../scripts/tradflow_readiness.py --db "$RESEARCH_DB" --end "$END_UTC"
```

`OPEN_MS` is an already closed UTC hour's start in epoch milliseconds.
`END_UTC` is the exclusive timezone-aware whole hour, e.g. `2026-12-13T16:00:00Z`.
The two commands using `SHADOW_ROOT` can run concurrently. A host-local
lock excludes a second writer and another serializes publication. SQLite
commits one websocket message at a time. Raw rows retain duplicates, original
decimal strings and venue timestamps; replay deduplicates by market, time
and trade ID. The gap log records reconnect boundaries, not per-channel
completeness. No synthetic sequence numbers or retrospective side inference.
The stream does not guarantee redelivery. No data is auto-deleted.

Read only Parquet files with a matching published JSON manifest and SHA-256.
Collection sweeps the preceding 96 closed hours by default on startup and
at hour boundaries. Use `--publish-closed` for an explicit sweep or
`--publish-hour-ms` for an older hour. Only changed partitions are written;
the digest is checked on consumption. A gap without any print or quote
has no partition and must be reported as missing, never as zero activity.
`--min-free-mb` stops collection at the disk floor; reserve headroom for
an export. An opt-in `deploy/systemd/hedgefund-shadow-capture.service` is
provided for the release host's user manager. It is not installed or started
by promotion. It stops on the disk floor and rate-limits reconnect process
failures. This remains a local single-writer pilot, not distributed leader
election. No automatic upload, backfill or import into canonical tables. A partial
hour may be archived but is never certified. A successful capture exit
indicates activity in all six subscriptions, not a complete tape.

The diagnostic checks the **separate research store**, not the shadow
archive. Exit 1 means missing count, volume, continuity or coverage evidence;
exit 0 does not verify aggressor signs or authorize trading. Check the
`last_evaluation` field in updated runner STATUS records for the actual
strategy bar and reason. This precedes sizing, admission and fills.

**2A - Prove input completeness.** The previous 96-hour sample had only
68, 67 and 61 coverage-qualified hours for GOLD, SILVER and XYZ100.
These are historical observations, not current status. For each market
compare `(buy + sell) / official volume` against the existing inclusive
`[0.80, 1.000001]` feature rule. Independently compare raw trade IDs,
counts and volume to venue evidence. A feature threshold is not tape
certification. Zero official volume, missing counts or unknown sides need
explicit status. Never certify using the collector's own denominator.
Inject a sign inversion and an equal-size trade substitution: count and
volume can match in both cases. Require independent side/ID evidence for
signed-flow certification. If unavailable, label the result volume-only.

Run `python -m trading.research certify-tradflow-tape` from `backend/`
with `--db PATH --symbol SYMBOL --start START --end END`, using timezone-
aware whole hours. Run four adjacent 24-hour windows per market. Record
exact failed hours and reasons. A gap that the provider cannot fill stays
quarantined. Never invent historical flow. A new valid hour does not repair
the preceding 95.

**2B - Explain every decision.** Compare `desk/frame.py`, `features.py`
and `bots/trad_asset_orderflow.py` under `backend/trading/` against the
same offline replay. Check 96 consecutive valid hours for delta and
intensity, 24 for CVD, nonzero rolling variance, finite required values,
spread vetoes and enabled absorption parameters. Conditional checks for
continuation must not masquerade as active filters. Separate receipt,
feature readiness, signal, veto, submission and fill. Expose last closed
hour, missing intervals, coverage and rejection reason per symbol. Verify
the watchdog reads actual per-bot feed state, not just service heartbeat.
Exit: each market has an independently certified window, restart parity
and an explained decision. A valid no-trade outcome passes engineering.

## 3. Shared native core

**3A - Measure before porting.** Use [native benchmarks](../../backend/native/README.md)
as historical context, not targets. Replay identical synthetic and licensed
private traces on Linux ARM64 and x86-64. Profile parsing, deduplication,
aggregation, frame construction, signals, risk, persistence and Python/FFI
copies separately. Record CPU model, clock/throttling, thread counts,
compiler flags, wheel hash, input hash, cold start, warm median, p95/p99,
events/s, peak RSS, dropped events and full replay time. Use enough events
for tail estimates and at least seven repeated warm runs. Reject throttled
measurements. Compare against optimized NumPy as well as Python.

**3B - First candidate: signed flow.** Extend `backend/native/src/lib.rs`
via PyO3/maturin. Add one batch interface over contiguous timestamps, tick
sizes, side codes and validity masks. Keep unknown distinct from zero.
Use checked integer accumulation, stable time ordering and explicit
overflow errors. Python owns I/O; no Python callback per print. Persist
versioned checkpoint state or rebuild it from the raw cursor. Shadow both
implementations on the same traces, including reconnects and partial hours.

Then evaluate rolling delta/CVD, volatility/Hurst and frame updates;
only then deterministic signal math, sizing, funding and bootstrap.
Keep policy, audit, training and experiment orchestration in Python unless
profiling justifies a change. Do not implement a second match/fill simulator.
One module per review. Exact equality for IDs, counts, validity, direction,
threshold decisions, rounded quantities, fees, fills and ledger outcomes.
Declare numeric tolerances per continuous feature before benchmarking;
no tolerance for a changed trading decision. Test prefixes, random chunk
boundaries, NaNs, flat series, extreme sizes and restore midway.
Include values one representable step either side of each threshold;
compare admission intents as well as feature arrays on both CPUs.

**3C - Language and release gate.** Proposed first-port target: at least
20% lower end-to-end replay time or peak RSS on the target workload,
without a material tail-latency regression on either architecture. Repeat
if variance obscures the gain. Keep Python if the target fails. Pin locked
dependencies; build separate wheels, test import and native calls, run
with and without the wheel. No silent switch mid-position. A reference
fallback is allowed only for a certified equivalent implementation;
otherwise return unavailable. Keep last known good artifacts.

| Choice | Admission rule |
| --- | --- |
| Rust | Default new measured kernels; one library shared by the three processes |
| C++ | Existing proven pricing, solver or inference library with license and measured benefit; narrow C ABI, no C++ exceptions across it |
| C | Stable foreign interfaces or existing portable libraries; explicit ownership, lengths, error codes and sanitizer checks |
| SIMD | Compiler vectorization first; then guarded NEON/AVX2 intrinsics with scalar fallback and differential tests |
| ASM | Only after profiling generated code and showing a repeatable additional end-to-end gain over intrinsics; isolate by CPU, require independent review and a portable fallback |

The signed-flow prototype uses portable Rust, not handwritten assembly.
The Linux AArch64 CPython 3.12 wheel was built and tested on ARM64 in CI
and imported from an isolated environment on the Pi 4. The synthetic
kernel speedup does not establish the end-to-end bottleneck; no ARM
intrinsics, custom assembly, or production native cutover is justified
by that result alone.

## 4. Alternative data

**4A - Source registry.** Link `quant/ingest.py`, `trading/quant_data.py`
and ScaleDown through versioned read-only feature views, not by merging
owner databases. Record provider rights, units, instrument mapping,
publication, first receipt, processing completion, revision, expiry and
missing-data policy. A signal sees only versions available by its decision
cutoff; keep the existing stricter bar-open rule where used. Do not stamp
historical revisions with original release times. Test delayed news, revised
macro observations, weekends, timezone changes and future-data mutations.

| Priority | Hypothesis to test, not an automatic live input |
| --- | --- |
| Shared | FRED/ALFRED vintages, release surprises using pre-release consensus, dollar, credit and volatility regimes |
| Metals | CFTC history, COMEX curve/inventory, GLD/SLV flows, gold/silver ratio |
| XYZ100 | Breadth, earnings revisions, QQQ flows and options skew; model proxy basis separately |
| Crypto | Cross-venue funding, basis, open interest, liquidation coverage and options volatility |
| News | Compare RSS baseline to deduplicated ScaleDown events, filings and earnings with source and first-seen provenance |

Prefer licensed feeds or official APIs, then permitted RSS/web collection.
Treat text as untrusted data. Missing optional context is explicitly
neutral or unavailable, never fabricated. Required stale inputs veto the
affected entry. No LLM writes to orders, controls or trading state.

**4B - Incremental value.** Run `scripts/evaluate_news_events.py` against
read-only stores. Its baseline is the close of the first bar opening strictly
after receipt, not the instant reaction. Report 1/4/12/24h coverage,
overlap clusters, sample sizes and venue mapping. Compare each source
on/off, then against matched time/regime controls and realistic costs.
Exclude leaked, stale or uneconomic sources. Missing outcomes are not
zero returns. Preserve all trials for stage 7.

## 5. Portfolio intelligence

**5A - Reconcile.** Existing `fund_budget.py` measures absolute entry
notional plus pending orders against realized equity. Keep that independent
guard. Build a read-only shadow calculation using time-aligned fresh venue
marks, funding and equity. Report gross, signed net, asset class, symbol,
strategy overlap, drawdown and concentration separately. Do not net away
opposite positions for gross limits. Unknown marks produce unavailable
totals. Explicitly review duplicated DataMomentum and control strategies.

**5B - Stress.** Replay concurrent entries, denied submissions, delayed
fills, abrupt price gaps, correlated shocks, stale marks, a missing book,
lost sidecar and crash between ledger commit and reservation release.
Require idempotent reconciliation and no unbudgeted entry, including
after reboot. No age-based expiry of uncertain orders. Shadow proposed
limits only after a three-worker race for one slot: crash the winner
immediately after reservation commit and restart all workers. Require
at most one effective admission, no duplicate and an explicit operator
reconciliation path. Compare proposed
limits and volatility sizing alongside the existing policy; compare every
veto and stress loss. Enforce changes only with an approved mandate.

## 6. Cloud research

**6A - Isolation and cost.** Public Actions runs synthetic checks only.
Private jobs receive read-only approved market partitions and a private
output prefix, no trading credentials or private dashboards. Size storage
from measured bytes/day times retention and replicas; estimate compute
from benchmark seconds per trial times trial count, plus egress and feed
licenses. Set approved monthly ceiling, per-job timeout and concurrency
before provisioning. Start with one CPU worker; scale only on measured
queue pressure. Stop new batch work at budget exhaustion, not capture or
local protective processing. Verify encrypted backup recovery and retention
before removing any prior copy. Do not publish private snapshots.

**6B - Reproduce.** Key a run by code, environment, data manifest,
feature version, config, trial ID, seed and cost assumptions. Publish
results atomically; retries cannot count twice. Compare local and cloud
trade sequences, metrics and verdicts. Disconnect the network and prove
that running books retain local control, missing inputs are visible and
no cloud research worker can submit orders.

## 7. Alpha validation

**7A - Freeze before tuning.** Treat prior HFT ETH and DataMomentum
windows as explored. Freeze new date boundaries, universe, hypotheses,
trial budget and benchmarks. Start with TradFlow readiness, then HFT ETH
cost sensitivity and per-asset DataMomentum ablations. Purge overlapping
labels, embargo as needed, retrain only on prior observations and reserve
an untouched final holdout. Include fees, slippage, funding, execution
ordering and liquidity. Repeat at 1x, 1.5x and 2x costs. Record negative
results and account for repeated searches.

**7B - Evidence, not a return target.** Treat unresolved execution or
settlement ordering as untestable. Preserve the default minimum 30 trades,
bootstrap 95% Sharpe lower bound > 0 and majority profitable walk-forward
windows. Resolve a policy discrepancy before any promotion: project guidance
requires permutation Sharpe p < 0.05; `gate_stats` in `backend/trading/research.py`
reports it but deliberately removed its veto because shuffling trade order
can leave Sharpe invariant. Reproduce on a fixed trade vector, compare a
random-entry null with known negative controls and record an approved
decision and regression test. Until reconciled, block promotion even if
the code returns validated. Do not tune the test to obtain a pass.
Archive the complete private replay manifest,
comparison and decision. Publish only reviewed research. A rejected or
untestable result is a completed experiment; live trading is out of scope.
