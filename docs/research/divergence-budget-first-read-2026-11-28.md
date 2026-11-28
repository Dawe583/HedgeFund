# Divergence budget — first read from load-run evidence

Date: 2026-11-28. Companion to `negative-control-first-load-2026-11-28.md`
(the run this reads), `paper-soak-runbook-2026-11-28.md` (the soak this
informs), and `kernel-diff-2026-11-25.md` §6 (the async-chain divergence
class). Written because the soak has not run yet but the first load run
already produced 27 trades with full per-fill divergence evidence in
`backend/data.db` — enough to price every budget dimension except the ones
that are live-feed properties by construction.

**Verdict up front: the divergence budget is a parity tripwire, not a cost
budget — measured, the cost it guards is structurally zero in the sandbox
while its breach quantum (one lag-1 event) is 5.1× the per-event fee, i.e.
the budget exists to keep a tail risk exactly at zero. The declared
defaults (dev ≤ 2.0 ticks, lag 0, missed 0) are validated by the evidence
with one refinement each: protective-role nonzero devs in this run are pure
price-quantization noise — proven digit-for-digit against reconstructed
order levels, NOT the gap-through slippage the first-load verdict
classifies them as — and the count is 11 protective closes with nonzero
dev, not 8. Both corrections are refinement-grade; nothing in the first
load's calibration conclusions moves.**

---

## 1. What the divergence budget is in this system

`trading/divergence.py` declares the paper-vs-backtest drift contract. The
parity contract is fill-at-close, and both engines share the sandbox
matching code, so drift decomposes into exactly three measurable dimensions:

1. **fill price deviation** (`dev_ticks`, signed, per fill) — market roles
   reference the filling bar's close (structurally zero in the sandbox;
   nonzero = venue model breakage); protective roles reference the order's
   own level (gap-through slippage, a cost BOTH engines share — measured
   because the budget is declared per role class, not because it is drift).
2. **entry timing lag** (`entry_lag_bars`) — fill bar position minus signal
   bar position minus one. The harness contract signal(k−1) → close(k) is
   lag zero; the live-only divergence class of kernel-diff §6 (async
   command chain, two queue hops) is exactly lag 1.
3. **missed bars** — stream delivery failures REST could not recover.

Explicitly NOT drift (the module docstring's own list): veto divergence,
rearm cost, and distributional pnl drift below n=30 per side
(`DISTRIBUTION_MIN_TRADES = 30`, the validation gate's statistical bar).

Measurement wiring (`desk/node.py::_measure_fill` →
`desk/provenance.py::DeskLedger`): at each fill the node resolves the
filling bar in the frame, reads the instrument's price increment from the
cache, computes the signed dev and (for entries) the lag, writes them onto
the open/trade rows synchronously inside the fill event, and files a
`divergence_budget` risk_events row on any budget breach. Defaults are the
paper engine's honest zero-parity contract: `dev_ticks 2.0` (2.0 not 0
because raw-float levels quantize onto the tick grid — up to half a tick of
remainder noise by construction), `entry_lag_bars 0`, `missed_bars 0`.

## 2. What the load run's evidence actually says — distributions, not aggregates

Source: `backend/data.db`, `bot='randomctl-v1'`, 27 trades, tape
2026-08-12 14:00 → 2026-11-26 19:00 UTC (2550 bars; 150 seed + 2400
streamed, quiescence-gated). Every entry and exit fill located on the
re-fetched tape (27/27, zero unlocated), which independently re-verifies
the parity chain: reconstructing signal levels from the tape only closes
when signal bar = entry bar − 1 exactly.

### 2.1 Entry deviation — structurally zero

| statistic | value |
|---|---|
| n | 27 |
| max \|dev\| | 1.46e-10 ticks (float dust) |
| mean \|dev\| | 1.62e-11 ticks |

Market orders fill at the bar close, which is itself a tick-grid multiple —
there is not even quantization remainder on entries. Exactly what the venue
model implies; a measurement that had reported otherwise would be broken.

### 2.2 Entry lag — zero on all 27

`entry_lag_bars ∈ {0}` for every entry. The quiescence gate did its job;
the lag-1 divergence class never appeared in the compressed tape. **This
measurement is therefore evidence about the harness, not about the cost of
the class — §3 prices the class counterfactually.**

### 2.3 Exit deviation — the protective 11, corrected

16 of 27 exits are market-role closes (timeout/signal exits, hold exactly
24 bars) with dev 0 (max dust 1.46e-10). 11 of 27 closed early on the
protective bracket (9 stops, 2 take-profits, holds 5–23 h) — and **all 11**
carry a nonzero signed dev:

```
sorted devs (ticks):
−0.458 −0.275 −0.257 −0.090 −0.030 +0.214 +0.246 +0.271 +0.431 +0.469 +0.485

|dev|:  mean 0.293   median 0.271   max 0.485   — every one strictly inside ±0.5
signs:  6 positive, 5 negative
adverse-signed (positive = cost to the trader): mean +0.031 ticks ≈ 0
```

**The decisive test — quantization, not gap-through.** The kernel submits
protective orders at `instrument.make_price(raw_level)` — the raw float
quantized to the 0.10 tick grid — while `reference_price` reads the raw
float. So an intrabar fill at the quantized trigger reads dev =
(quantized − raw)/tick, a remainder uniform in [−0.5, +0.5). Reconstructing
the raw levels from the tape (`close(entry bar) ∓ 3.0 × atr_pct(signal bar)
× close(signal bar)`, the kernel's own arithmetic) and comparing
digit-for-digit:

| trade | kind | raw level | quantized | remainder (ticks) | ledger dev | gap-through? |
|---|---|---|---|---|---|---|
| 3 | take_profit | 76726.25 | 76726.20 | −0.4584 | −0.4584 | no |
| 4 | stop | 78978.25 | 78978.30 | +0.4852 | +0.4852 | no |
| 5 | stop | 79195.46 | 79195.50 | +0.4309 | +0.4309 | no |
| 9 | stop | 78148.35 | 78148.40 | +0.4691 | +0.4691 | no |
| 11 | stop | 77906.03 | 77906.00 | −0.2571 | −0.2571 | no |
| 12 | stop | 75506.60 | 75506.60 | −0.0296 | −0.0296 | no |
| 13 | take_profit | 83270.21 | 83270.20 | −0.0900 | −0.0900 | no |
| 25 | stop | 82449.73 | 82449.70 | −0.2754 | −0.2754 | no |
| 27 | stop | 80923.47 | 80923.50 | +0.2708 | +0.2708 | no |
| 28 | stop | 83224.28 | 83224.30 | +0.2463 | +0.2463 | no |
| 29 | stop | 84368.58 | 84368.60 | +0.2145 | +0.2145 | no |

Every remainder matches the ledger to ≤ 2.9e-10 ticks, and no exit bar
opened beyond its level. **Zero gap-throughs occurred in this run.** Three
independent lines of evidence agree: the band (all strictly inside ±0.5 —
gap-throughs are unbounded), the signs (6/9 stop-classified devs are
positive, impossible for adverse-only gap fills), and the digit-for-digit
remainder match. The observed exit devs are the price-quantization
remainder the `dev_ticks` default of 2.0 was explicitly designed to absorb
— symmetric, zero-mean noise, present in the measurement by construction.

Two corrections to the first-load verdict follow, both refinement-grade:

1. **"nonzero on exactly the 8 protective closes" → the ledger says 11.**
   Every protective close shows nonzero dev; the 19-zero/8-nonzero split in
   the verdict does not reproduce from `data.db` (16 zero, 11 nonzero). The
   min/max range the verdict quotes (−0.46/+0.49) matches the full set of
   11, so this reads as a count misclassification, not different data.
2. **"stop-gap slippage" → quantization remainder.** None of the 11 is a
   gap-through; the classification in the verdict's text overstates what
   the numbers are. The shared-execution-cost framing survives (quantized
   triggers exist in both engines identically) — but the correct name for
   the observed distribution is measurement noise, not slippage.

Money scale of the noise: mean |cost| per protective close **$0.0005**,
total across the run **+$0.0002** — against mean fees of $1.30 per trade
the quantization channel is **0.04% of the fee line**, five orders of
magnitude below the cost drag. It is not a cost; it is the measurement's
own noise floor.

### 2.4 Missed bars, breaches, aggregates

- missed bars: 0/2400 streamed (contiguous tape, as constructed).
- `divergence_budget` risk_events rows: **zero** — no fill breached the 2.0-tick
  or 0-lag budget. Correct by construction here, but it is the first
  evidence the breach path stays silent when nothing is wrong.
- What `/api/trading/divergence` aggregates over the run: 54 measured
  readings, mean |dev| 0.060 ticks, max |dev| 0.485, max lag 0.

## 3. The price of the async execution chain — what the budget actually guards

The load run erased the lag class by construction (quiescence), so its cost
is measured counterfactually on the same tape: for each of the 43
market-order events (27 entries + 16 market exits), reprice the fill at
close(k+1) instead of close(k) — exactly what a lag-1 fill is, per
kernel-diff §6's measured shape (fill price exactly close(k+1), never
partial, never random).

### 3.1 The lag quantum

| statistic | value |
|---|---|
| tape-wide 1h close-to-close move | mean 2083 ticks, median 1287, p90 4619 |
| lag-1 cost per event, adverse-signed | mean +$1.01, 95% CI [−0.46, +2.48] |
| \|lag-1 cost\| per event | mean **$3.31**, median $1.80, p90 $7.88, max $15.70 |
| per-event fee for comparison | $0.65 (mean $1.30 per round trip, both legs) |
| **lag quantum / per-event fee** | **5.1×** |

The signed mean is statistically indistinguishable from zero at n=43 — as
it must be, since a lag shifts the fill by one bar-to-bar move, a
near-symmetric random variable. **The cost of lag is not drift, it is
noise injection**: each lag event adds a full bar-range-sized random term
to the fill, mean absolute $3.31 per event at control sizing (mean qty
0.018 BTC, mean entry notional ~$1,440). There is weak adverse-selection
texture in the entries-only subsample (signed mean +$0.62, t = +0.78 —
insignificant; worth re-reading at soak n, because a real venue's lag fills
are adversely selected by construction, unlike this counterfactual's
symmetric tape moves).

### 3.2 Against the control's net expectation — the percentage answer

The control's measured run expectation: **net −$73.66 over ~100 tape days**
(27 trades). Cost waterfall, reconstructed from raw tape fills:

```
gross at raw fills        +72.76
slippage cost curve      −111.44   (mean 4.13/trade — dominates fees 3.2×)
fees                      −34.98   (mean 1.30/trade)
net                       −73.66   ✓ matches the verdict to the cent
```

Slippage and fees are identical in paper and backtest **by construction**
(same cost curve, same arithmetic — kernel-diff addendum); they are not
divergence and the budget does not measure them. What they provide is the
denominator: against net expectation, the divergence channels price as:

| channel | cost scale | as % of \|run net\| (−73.66) |
|---|---|---|
| dev noise (quantization), entire run | $0.0002 total | **0.0003%** — five orders below noise |
| **one** lag-1 event | mean \|$3.31\| | **4.5% per event** |
| lag-1 at a 5% event rate (≈2 per 43 events) | ≈ $6.62 | ≈ 9% |
| systematic lag-1 on every event | Σ\|cost\| $142.27 | 193% gross noise exposure (signed sum +$43.29 = 59% — signs partially cancel) |

That is the budget's economic content in one line: **the dev and missed-bar
dimensions guard costs too small to measure, but a handful of lag events
per run would inject noise the size of a tenth of the entire cost drag, and
systematic lag would double it.** `entry_lag_bars = 0` is not a strictness
choice; at the measured quantum it is the only economically viable value.

### 3.3 Why production expects exactly zero — the margin

kernel-diff §6: the class appears when command-chain latency approaches the
bar interval. Measured chain latency ~200 ms (live-clock smoke) against a
3600 s bar is a margin of **~1.8×10⁴**. The load run compressed the tape
75,000× and still held zero — because it gated emission; production gets
the same quiescence property from the wall clock for free. Lag in
production is therefore a *degradation witness*: any nonzero reading means
the chain latency has moved four orders of magnitude toward the bar
interval, i.e. the box is dying, the event loop is starved, or the venue
path is broken. Which is exactly what a tripwire is for.

## 4. Budget positions this evidence supports

1. **`dev_ticks = 2.0` — validated, with one operator-reading refinement.**
   The measurement noise floor is 0.5 ticks (quantization); real-venue
   divergence arrives in tens of ticks; 2.0 sits correctly between. But the
   run also shows the budget's one false-positive shape: a genuine deep
   gap-through on a protective order (unbounded, both-engines cost, NOT
   parity failure) will breach 2.0 and file a `divergence_budget` row
   indistinguishable in shape from a market-role breakage row. Zero such
   events occurred here, so the row format is untested under its one
   legitimate fire. Operator reading, to be stated in the soak scoring: a
   protective-role breach is **cost evidence** (shared with the backtest),
   a market-role breach is **parity breakage** (the venue model lying) —
   the runbook's "no un-explained breach rows" criterion should read
   gap-through breaches as explained-by-construction, and a future schema
   refinement could carry the role class in the row's decision field
   rather than only in inputs_json.
2. **`entry_lag_bars = 0` — validated, economically necessary** (§3).
3. **`missed_bars = 0` — validated as declared**; untested under adversity
   here (contiguous tape by construction). The soak owns this dimension —
   it is a live-feed property no compressed tape can produce honestly.
4. **The distributional gate (n ≥ 30 per side) — confirmed unreachable in
   any short window, and one structural gap found.** The control at
   p_entry 1/24 yields ~1 entry/day un-vetoed: 30 paper trades ≈ 30–45
   soak days, matching the runbook's "weeks, by design". But the deeper
   gap: `compare_distributions` in `/api/trading/divergence` requires a
   *validated backtest reference row* for the registry key, and the
   control is a control — it has no backtest-verdict row and never will
   (verdict `control`, honestly empty numbers). As wired today the
   distributional comparison for randomctl-v1 will read "no validated
   backtest reference exists" **forever**. The fix the evidence supports:
   the control's draws are post-repair reproducible across ingestion paths
   (defect-1 postscript), so a same-tape `run_kernel_backtest` of the
   control is a legitimate reference — generating and registering one is a
   prerequisite for the soak's distributional surface to mean anything, or
   the endpoint needs an explicit control-aware path. Decide before the
   soak, not after it.

## 5. What the soak must still measure — precisely

Everything the load run could not produce by construction, in order of
what the capital question needs:

1. **Lag under the live clock, as a time series at n=1 significance.**
   Per-fill `entry_lag_bars` over weeks of wall-clock operation, including
   through the restart drill and any network degradation. Acceptance: zero.
   Any nonzero reading is a degradation witness (§3.3) and prices at 4.5%
   of the run's net expectation *per event* at control sizing — the soak
   log must convert every lag event into its dollar quantum from the
   tape, not just count it.
2. **Missed bars under a real stream.** The only budget dimension with
   literally zero evidence so far. Acceptance: zero; backfilled bars are
   recovered, not missed.
3. **The dev tripwire against live-clock fills.** Entries in the live soak
   fill when the chain clears — measured ~200 ms after the close — against
   the book as it then stands. In the sandbox the fill IS still the close
   (the venue model), so dev stays structurally zero and any nonzero entry
   dev is the sandbox lying about live execution — the single most
   important paper→candidate_live evidence the desk produces, per the
   module docstring. The soak accumulates these at n=1 significance; no
   statistical bar applies.
4. **Divergence cost share of the control's net PnL, as a percentage —
   the capital-question number.** The measurement: cumulative control net
   vs the analytic expectation line (zero gross + modeled costs), with the
   divergence-attributable share decomposed per fill. The first-read
   calibration the soak's percentages are read against:
   - quantization noise: 0.0003% of |net| per run — the noise floor, five
     orders below the cost drag, what "zero divergence" concretely means;
   - one lag event: 4.5% of |net| — the unit of degradation;
   - the soak passes its divergence criterion when the divergence-attributable
     share stays at the noise floor while per-fill evidence accumulates —
     i.e. when there is nothing to percentage-ize because the tripwires
     never fired. A control soak whose net deviates from the analytic line
     *without* divergence evidence is a cost-model or tape measurement
     question, not an execution divergence — the decomposition is what
     tells the two apart, and it only exists if per-fill rows keep landing.
5. **The distributional comparison — explicitly not in 24h.** n=30 per side
   is weeks away (§4.4); the soak must report `insufficient-data` honestly
   and must first close the control-reference gap or accept the gap in
   writing.
6. **Protective-breach row format under a real gap-through.** The first
   deep gap-through in the live soak fires the one legitimate breach shape;
   the soak log should capture it as the row format's first honest
   exercise (§4.1).

What the soak does NOT need to re-prove: the harness-side zeros (entry dev,
entry lag, protective quantization arithmetic) are measured here at
digit-for-digit precision; re-measuring them in the soak is free but
carries no information beyond regression detection.

## 6. Bottom line for the capital question

The divergence budget, as priced by the first load evidence, is a tail-risk
tripwire whose guarded cost is currently structurally zero and whose breach
quantum is material (5.1× the per-event fee, 4.5% of run net expectation
per event). The defaults are validated. The capital question's paper-evidence
leg therefore stands on: (a) per-fill tripwires that fire at n=1 — already
proven silent-when-correct in this run; (b) a distributional comparison
that is weeks away AND missing its control reference (§4.4 — the one
structural gap this read surfaces); and (c) a noise floor five orders of
magnitude below the cost drag, meaning that when paper and backtest diverge
in PnL at statistical significance, the divergence budget has already ruled
out execution drift as the explanation — which is precisely the evidentiary
shape the capital decision needs.

## Reproduction

```
# per-trade evidence: backend/data.db, bot='randomctl-v1', trades id 3..29
# tape: BTCUSDT 1h klines 2026-08-12T14:00Z → 2026-11-26T19:00Z (2550 bars)
#   via trading.desk.binance_history.fetch_klines_range
# lag-1 counterfactual: reprice each market-order fill at close(k+1);
#   quantization verification: reconstruct close(ep) ∓ 3·atr_pct(sp)·close(sp)
#   with trading.features.atr(14), compare round(raw/0.1)·0.1 remainder
#   against ledger exit_dev_ticks — matches to ≤ 2.9e-10 ticks on all 11
```
