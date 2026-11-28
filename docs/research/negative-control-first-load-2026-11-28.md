# Negative control — first load run of the operational plane

Date: 2026-11-28. Companion to `program-2026-11-26.md` (the program),
`l-verdict-2026-11-28.md` (the first positive that makes the roster's
future non-empty), and the control's declaration in
`backend/trading/bots/random_control_bot.py`.

The desk's operational plane — veto tape, divergence measurement,
reconciliation, lifecycle transitions — never ran under its intended load:
zero validated strategies meant an empty roster meant zero evidence. The
negative control exists to fix that, because its expectations are known by
construction (zero edge before costs, slightly negative after), so every
operational measurement against it is calibrated: a measurement system that
reports edge in the control is broken, not insightful.

This document is the first measurement. **The plane is calibrated. The
control itself is not.** Details below, with the two defects the load
surfaced named exactly.

## What ran, honestly delimited

The control was already registered (2026-11-27 22:49 UTC; this run only
verified): `randomctl` version 1, lifecycle `research → validated → paper`
with the instrumentation declaration in both transition notes and the
`verdict='control'` designation row — honestly empty where a backtest
would have written numbers. `scripts/register_negative_control.py` confirms
the roster without repeating the act.

The load run itself (`scripts/run_negative_control_load.py`, committed with
this document):

| fact | value |
|---|---|
| tape | real Binance USDT-M BTCUSDT 1h klines, true timestamps, 2026-08-12 14:00 → 2026-11-26 19:00 UTC (2550 bars) |
| seed | first 150 bars seeded into the frame, production warm-up shape |
| stream | 2400 bars through `ReplayFeeder` → msgbus `DataEngine.process` — the same path the production binance client uses; nothing between publication and fill is reimplemented |
| quiescence | emission pauses until the consumer processed every emitted bar AND every order command adjudicated — the tape never outruns the async chain |
| wall time | 32 s for 2400 bars (~75 bars/s; the compressed cadence is emission-bound, not CPU-bound) |
| roster resolution | `runner.resolve_roster_specs` — production's own boot contract, not a reimplementation |
| kill-switch drill | ON→OFF through the operator write path (BotStatus row + risk_events audit row, same discipline as `app/routers/trading.py`), ON 21:09:54.095 → OFF 21:09:54.884 wall clock |
| worker lock | the production flock (`desk-worker.lock`), same discipline as the live runner |

**What this run measured:** the decision and provenance plane — harness,
sizing, rails, veto tape, divergence accounting, signals/trades/equity/
risk_events ledgers — under continuous load against the unmodified kernel.

**What it did not measure, and no claim is made:** websocket reconnection
and subscription death, REST backfill of connect-window gaps, wall-clock
feed staleness, the feed watchdog. Those are live-feed properties; the
2026-11-26 soak owns them. The tape ends 2 days before the run date only
because 2400 contiguous closed bars were needed; nothing in the control's
expectations depends on the tape's recency.

## The measurements

### Provenance completeness — exact

| surface | count | contract check |
|---|---|---|
| signals (`randomctl-v1`) | 95 | every non-None emission recorded, including rejections |
| trades | 27 | equals `entered` outcomes exactly — every entry became exactly one trade |
| open_positions at end | 0 | entries + closes reconcile: the ledger shows nothing half-written |
| equity_points | 27 | one per close, written inside the close event |
| risk_events | 25 | full breakdown below |
| bars processed / emitted | 2400 / 2400 | no bar lost inside the kernel |
| missed_bars / backfilled | 0 / 0 | contiguous tape, as constructed |

Signal outcome distribution: `entered` 27, `exited` 16, `flat_noop` 32,
`veto:kill_switch_drawdown` 18, `veto:manual_killswitch` 2. The 24-bar
renewal structure is visible in the tape itself (every entry is followed
by a flat emission exactly 24 bars later unless a protective close
intervened — the bot's documented honesty caveat, observed as designed).
The flat tape reconciles **exactly**: 47 hits in the stream window (27
entered + 20 vetoed) plus one position inherited from the seed window
imply 48 expiry emissions; the ledger holds 48 (16 `exited` + 32
`flat_noop` — the no-ops being expiries whose positions the vetoes never
let exist or the bracket had already closed, the control's own documented
semantics, counted rather than assumed). Exit shape: 16 of 27 positions
held the full 24 bars (timeout/`signal_exit` closes); 11 closed early on
the protective bracket — 9 stops, 2 take-profits, holds of 5–23 h. Stop
dominance is the expected shape for wide-bracketed random entries on a
real tape.

### Divergence measurement — calibrated zero where the model says zero

- **entry lag: 0 on all 27 entries.** The parity contract signal(k-1) →
  fill at close(k) held exactly. The quiescence gate did its job — the
  documented lag-1 divergence class of ungated compression never appeared.
- **entry deviation: 0.0 on all 27 entries** (max |dev| 1.5e-10 ticks —
  float dust, structurally zero). The sandbox fills market roles at the
  bar close, as the divergence module documents it must.
- **exit deviation: 0.0 on 19 of 27 exits; nonzero on exactly the 8
  protective closes** (−0.46 to +0.49 ticks — stop-gap-through slippage,
  which both engines share: execution cost, not paper-vs-backtest drift,
  exactly as `trading/divergence.py` classifies it). No budget breach
  (budget 2.0 ticks): no `divergence_budget` risk_events rows.

The measurement reports *exactly* what the venue model implies and nothing
more. A divergence system that had invented nonzero entry lag or entry
deviation here would be the broken one; it did not.

### Edge calibration — the control's known expectations confirmed

| quantity | value | expectation |
|---|---|---|
| trades | 27 | — |
| gross mean per trade | −1.43 ± 9.73 (95% CI [−11.2, +8.3]) | zero — CI contains zero, t = −0.30 |
| gross total | −38.68 | statistically indistinguishable from zero |
| fees total | 34.98 | positive cost drag, as constructed |
| **net total** | **−73.66** | **negative — gross noise plus certain costs, exactly the construction** |
| win rate (gross) | 11/27 = 41% | consistent with stop-dominated wide-bracket random entries |
| realized equity | 1000 → 926.34 (−7.4%) | — |
| fee semantics verified | `pnl` is net of fees to the cent (pnl + fees = qty·Δprice on every trade checked) | the ledger's arithmetic closes |

**The measurement reports no edge in the control.** Gross expectancy is
statistically zero, net expectancy is negative by the cost drag plus noise.
Had any operational surface reported significant positive edge here, the
verdict would be *measurement broken* — it is not. Cost drag scale: fees
average 1.30/trade against a ~20 risk unit (≈ 6.5% of the risk unit per
round trip), 3.5% of starting equity across the run — the price of random
participation, correctly attributed to fees rather than to the market.

### Veto tape — both rail classes fire with their inputs attached

25 risk_events rows, zero missing explanations:

- **Manual kill-switch drill** (rows 1–4): the operator ON write
  (`tripped`, actor `negative-control-load-run`), **two entry vetoes**
  carrying the rail's inputs (`persisted __killswitch row`, instrument,
  side, signal bar, equity), the OFF write (`cleared`, mandatory operator
  note). The one-tape design verified: the veto reads next to the switch's
  throw and explains itself without a second panel.
- **Drawdown kill-switch** (rows 6, 8–25): the trip at 12.38% marked
  drawdown from the 1057.26 peak — a zero-edge strategy risking 2% per
  trade hitting the 12% rail inside ~50 tape days is *expected behavior,
  the rails working as designed on exactly the flow they exist for* — then
  **18 consecutive entry vetoes**, one per subsequent entry attempt, each
  carrying peak/marked equity and the drawdown arithmetic. Every vetoed
  emission also carries its own `veto:kill_switch_drawdown` signals row.
- **Loss-streak cooldown** (rows 5, 7): two cooldowns started at exactly 3
  consecutive losing closes, matching the reconstructed streak sequence
  [3,1,2,2,2,2,1,1,3]. The 4h tape-time cooldown windows covered no
  kernel-flat hits, so no cooldown vetoes occurred — honest zero, not
  missing evidence.

`audit_ledger` and `strategy_mandates` correctly remain **zero rows**:
their only write paths are human-gated lifecycle transitions past paper
and live order-guard evaluations, neither of which can lawfully exist for
an instrumentation control. Empty here is the gate working, not missing
evidence — the document names this because the tables were named in the
run's acceptance criteria.

### Reconciliation and operational surfaces

- `bot_status` heartbeat rows written at boot/cadence/shutdown
  (`randomctl-v1`, running=false after clean stop); rail snapshots in the
  kv store carry the final rail state the API renders.
- Final shutdown clean: node thread joined, no heartbeat failures.
- The sizing chain is visible per entry (risk budget → qty → caps), e.g.
  first entry: risk_amount 20.0 = 2% of 1000, qty 0.012 over stop_dist
  1721.9, notional 858.7 inside both caps.

## Defect 1 — the control's reproducibility claim is FALSE as implemented (load-bearing)

`random_control_bot.py` claims: *"randomness needs no market memory, so
each bar's draw can be a pure function of (seed, bar-open timestamp) …
identical in backtest, paper, and across restarts."* **Measured: it is not.**
The draw key is `df.index.asi8` — the datetime64 *storage integer*, whose
magnitude depends on the index's resolution unit, not on the instant:

- pandas 3.0.3 coerces `DatetimeIndex` to the finest unit present. The
  desk frame mixes seed rows (python datetimes → µs scalars) with stream
  rows (`pd.Timestamp(int_ns, unit="ns")` → ns scalars) and coerces to
  **ns**: `asi8` keys ~1795132800000000000.
- A frame built only from REST/datetime rows stays in **µs**: keys
  1000× smaller — entirely different uniform draws.
- Proof on this run's own tape: the ns-domain reconstruction reproduces
  the observed entry stream positions **exactly** (35, 106, 149, 220, 380,
  408, 438, 491, 556, 597, … — every observed entry, veto and flat
  emission); the µs-domain reconstruction (2, 31, 88, 126, 173, …) matches
  none of them.

Consequences, honestly enumerated:

1. **Restart non-reproducibility.** After a restart, seeding covers the
   whole history from REST (µs-only scalars) and the index stays µs until
   the first live ns-keyed bar arrives — the post-restart schedule differs
   from the pre-restart schedule for the same bars. The docstring's central
   reproducibility-in-paper claim does not hold.
2. **Backtest parity unproven.** The backtest frame's unit depends on its
   ingestion path; if it differs from the desk's ns, the backtest measures
   a different random tape than paper trades. (The control has no backtest
   — but the claim is the design's foundation, and any future comparison
   would silently compare two different strategies.)
3. It cost this very measurement: the drill placement was computed in the
   µs key space (the arithmetic pre-dated the discovery), so the ON window
   covered the *wrong schedule* — the two manual vetoes captured are the
   accidental intersection, not the designed coverage (see drill weaknesses
   below).

The fix is one line of key normalization — e.g. scaling `asi8` by the
index unit to nanoseconds before mixing, or `.astype("datetime64[ns]")`
on the index — plus a regression test pinning the draw of a fixed timestamp
across both units. **Deliberately not fixed in this run**: this ticket is a
measurement run, and the defect deserves its own engineering pass
(including a decision on whether existing paper rows are re-keyed or
grandfathered — the ledger in `data.db` was written by the ns-domain
schedule).

## Defect 2 — the desk's drawdown kill-switch does not survive restart (operational, live-relevant)

`rails.py` documents: *"in paper the continuous-life plane persists its
trip … because restarting the process must not be a risk reset."* True for
the legacy `paper.py` engine (kv `kill_tripped` + `reset_kill_state`).
**False for the desk kernel**: `RailBook` is constructed fresh per process
with `kill_tripped = False` and peak reset to initial equity; nothing in
the desk boot re-arms the trip. A desk restarted after a 12% drawdown kill
resumes entries with zero memory of the kill — the exact silent un-kill
`reset_kill_state`'s docstring calls a lie. Visible in this run's evidence:
the trip state exists only in kernel memory and in the kv rail *snapshot*
(a rendering the boot never reads back); no persistence write path exists
for it in the desk wiring. Same scope discipline as defect 1: documented,
not repaired in a measurement ticket. Minimum repair: persist trip + peak
in the kv store at trip time (the snapshot writer already has the shape)
and consult it at boot, with `reset_kill_state` as the one un-kill path.

## Drill design weaknesses measured in this run (mine, not the plane's)

1. **ON timing raced the first hit.** The ON write committed at
   21:09:54.095; the first kernel-flat hit (stream bar 35) was evaluated
   39 ms earlier at 21:09:54.056 and entered. Placement windows should
   start a margin of bars after the ON write rather than at stream bar 0,
   and the driver should confirm the row's commit before emission reaches
   the window.
2. **Wrong key space for placement** (defect 1's cost): the window
   [0, 180) was placed against the µs schedule; the tape's real hits inside
   it were the ns-domain 35/106/149. Two of the three were covered — enough
   evidence to calibrate the veto tape, but by accident. With the correct
   key space a rerun would cover 4–6 vetoes by design.
3. `emitted`-based OFF timing is loose under emission stalls (the drill
   extended past its nominal bar window in wall terms). Harmless here —
   more coverage, honestly recorded — but the contract should key on
   processed bars, not emitted ones.

## Verdict

**The operational plane is calibrated.** Under 2400 bars of continuous
load against a flow whose truth is known in advance: provenance is complete
and reconciles exactly (down to the 48 = 48 flat-emission accounting);
divergence measurement reports structural zeros where the venue model says
zero and correctly classifies protective slippage as shared execution cost;
the veto tape fires on both rail classes with full inputs; the edge
measurement reports zero gross edge within noise and negative net edge —
precisely the control's construction, nothing more. A measurement system
that finds no edge in the control is the one the desk can trust with a
strategy that has some.

**The control itself is not yet what its docstring claims** (draw-key unit
dependence — defect 1), and **the desk's hardest rail forgets itself at
restart** (defect 2). Both are small, precisely characterized, and now
measured rather than believed. Neither invalidates this run's evidence:
within one continuous process the schedule was deterministic, the ledger
reflects exactly what the kernel did, and the calibration conclusions stand
on measurements whose keys this document reconstructs digit for digit.

## Reproduction

```
# registration state (idempotent verification):
cd backend && uv run python ../scripts/register_negative_control.py

# the load run as executed:
cd backend && uv run python ../scripts/run_negative_control_load.py \
  --db sqlite:////Users/dawe/Developer/HedgeFund/backend/data.db \
  --data-dir /Users/dawe/Developer/HedgeFund/backend/data \
  --stream-bars 2400 --wall-cap-s 900
```

The run's own JSON facts (`LOADRUN …` line) and every row cited here are in
`backend/data.db` (`bot='randomctl-v1'`, ids above the pre-run baselines:
signals 0, trades 2, equity_points 2, risk_events 0). The two leftover
pre-run trades (`scalp`, `probe` — 2026-11-25/26 smoke rows, dev-db
contamination the soak log already documents) are outside every count in
this document.

## Postscript 2026-11-28 — defect 1 repaired, re-keying decided

The draw key is now epoch nanoseconds via `.as_unit("ns")` before reading
`asi8` — the instant, not the storage integer, same normalization the kernel
already applies to its own index reads. The uniform draws are unit-invariant
by construction; `tests_trading/test_random_control_bot.py` pins this
digit-for-digit across ns/µs/ms/s frames, across the desk's exact mixed
ingestion shape, and across frame position.

**Re-keying decision: no re-keying, by measurement rather than by default.**
The load run's frame was the desk's mixed seed+stream shape, which pandas 3
coerces to ns — and epoch-nanosecond normalization is *identity* on an ns
domain. The repaired bot reproduces this run's emission schedule exactly
(entries at stream positions 35, 106, 149, 220 inside the first 250 stream
bars — digit for digit the ledger's `bar_time` rows, pinned in the
regression test). The 95 signals / 27 trades in `data.db` therefore remain
exactly what the repaired control would write on the same tape: honest
evidence of the first run, valid calibration data, no re-keying needed or
performed. What the defect broke was only the µs-domain ingestion paths
(pure-REST restart seeding, any backtest whose frame never saw an ns
scalar): those schedules were never written to the ledger, so nothing
requires migration. Future runs are invariant across all ingestion paths.

Defect 2 (kill-switch restart persistence) is untouched by this repair and
remains open, as documented above.
