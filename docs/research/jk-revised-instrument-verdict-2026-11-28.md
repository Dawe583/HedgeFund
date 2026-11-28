# J/K verdict on the revised instrument — measured rejection

Date: 2026-11-28. Companion to `quantitative-audit-2026-11-28.md` amendment 2
and `j-verdict-2026-11-28.md` / `k-verdict-2026-11-28.md`. The original
verdicts stand as measurements of what the instrument then was; this one is
the same frozen grids re-measured after the audit's mathematical blockers
were repaired — real settlement marks inside the certifiable window,
hourly execution tapes for protective fills, no fabricated data anywhere.

## 1. What the measurement is

- Instrument: funding-events-v1 + fine-exec-v1. Funding-bearing frames clip
  to 2023-11-01 → the marks the venue actually published; protective stops
  fill intrabar on the hourly tape; funding settles at fine-close cadence
  with exact marks. Zero gaps, zero late reveals, zero ambiguous exits in
  every leg of every cell.
- Grid: frozen J (18 cells) and K (4 baskets), seed 42, phase A, rails off,
  in-sample window 2023-11-01 → 2025-10-31 (731 daily bars), ledger rows
  633–654. Rows 631–632 are the smoke verification of the same wiring.
- Cost model unchanged: venue fees and slippage at production settings;
  funding drag measured exactly rather than skipped — J/K trend entries pay
  it as designed (funding_pnl negative in every basket leg, −5 to −11 USD
  per slot on 1k equity, the honest cost of holding through settlements).

## 2. Verdict: 0/18 J cells, 0/4 K baskets — measured rejection

Every cell is a **computed rejection**, not an untestable: the statistics
ran on complete-funding, fine-execution evidence and the gate answered.
Nearest misses and why they stay dead:

| cell | sharpe | perm p | wf | failure |
|---|---|---|---|---|
| j-trend-L5-e1.0 SOLUSDT | +0.34 | 0.000 | 3/5 | 24 trades < 30 minimum |
| j-trend-L5-e0.5 SOLUSDT | +0.41 | 0.019 | 2/5 | walk-forward majority |
| j-trend-L5-e1.0 ETHUSDT | +0.77 | 0.694 | 4/5 | 28 trades < 30; ordering indistinguishable from luck |
| k-basket-L5-e1.0 | +0.73 | 0.072 | 3/5 | bootstrap CI lower −1.11 |
| k-basket-L5-e0.5 | +0.08 | 0.032 | — | bootstrap CI lower −2.04 |

The pattern the pre-registered expectation predicted (program amendment
2026-11-28: "if the grid comes back uniform noise, the week signal was an
artifact of the shallow tape's noise floor") is what the revised instrument
measured. Positive Sharpe readings survive nowhere once funding drag is
real and stops fill intrabar: the best basket's confidence interval
includes −1.1, and the one cell whose ordering beat the permutation
floor cannot assemble either the trade count or the walk-forward
consistency a survivable edge needs.

Power honesty: the two-year certifiable window resolves Sharpe ≈ 1.3–2.0
at the program standard (MDS column per row). Cells inside that blind
zone are recorded as blindness, not death — but none of the positive
readings is even marginal against the gates, so the blind zone does not
change any verdict here.

## 3. What this is not

- Not a statement about fast crypto trend in general: the window is two
  years, the grid frozen at six configurations. A redesigned family with
  genuinely different structure would be a new declaration, not a retune —
  the budget ledger counts every cell either way.
- Not a phase-B authorization: nothing survived phase A, so no candidate
  exists to confirm. Rows 633–654 are the complete evidence set.
- Not a verdict on the entries-null/synthetic tiers: no survivor reached
  them, so they never ran in this measurement.

## 4. Consequence for the program

The J/K direction closes at high resolution. What remains open on the
revised instrument: the H-family multi-week trend declaration (its funding
mechanics are now measurable honestly for the first time), and the
entries-null/synthetic confirmation tiers for whatever survives next.
