# H-family verdict — the multi-week trend direction closes

Date: 2026-11-28. Companion to `jk-revised-instrument-verdict-2026-11-28.md`,
`program-2026-11-26.md` amendment 2026-11-27 (the G/H declaration), and
`gh-synthetic-reread-2026-11-28.md`. The family measured in two layers:
macro legs on the original instrument, crypto legs re-measured after the
quantitative audit's repairs landed.

## 1. What was measured, in which instrument

**GLD legs (rows 555–570, original instrument).** 14 years of Yahoo daily
bars, in-sample 2012-05-22 → 2025-10-31, coarse execution — the honest
floor, because Yahoo hourly history reaches only ~2 years back and no
finer free tape exists for the early decade. Funding does not exist on
equities, so the certifiable-window amendment does not apply. Verdicts:
all six cells REJECTED, Sharpe −0.43 to −1.48, and the rejection is
structural rather than marginal: the densest macro proxy the data plane
carries shows *negative* week-scale trend persistence after costs — the
anomaly the literature reports is not present at the horizon where the
family declared it, at least not in the shape the family trades it.

**Crypto legs (rows 655–666, revised instrument).** Real settlement marks
inside the certifiable window 2023-11-01 → 2025-10-31 (731 daily bars),
hourly execution for protective fills, zero gaps and zero ambiguous exits
in every cell. Verdicts: all twelve cells REJECTED — computed rejections,
not untestables.

## 2. The structural finding: H-crypto duplicates J

The H and J families share one bot (`TrendMomentum`), one timeframe, one
exit hysteresis, and — after the certifiable-window clip — one measurement
window. They differ only in lookback, which is a *parameter*, not a family
boundary: J declares lookbacks 3/5/10 days, H declares 5/10/21. The five
overlapping configurations (L5/L10 at both entry-z) produce numerically
identical verdicts in both ledgers — the same candidate measured twice
under two family names. Consequence recorded here, before it matters:
the two declarations are one hypothesis, and the budget ledger should
read their union as 30 distinct cells (18 J + 18 H − 12 shared), not 36.
The design error is mine in the H regrid: splitting a parameter range
across two families is grid pruning by another name, which the amendment
explicitly forbids.

## 3. Verdict table — the crypto legs on the revised instrument

| cell | sym | trades | sharpe | perm p | wf | failure |
|---|---|---|---|---|---|---|
| h-L5-e0.5 | BTC | 104 | −0.51 | 0.588 | 1/5 | everything |
| h-L5-e0.5 | ETH | 82 | +0.30 | 0.166 | 2/5 | consistency |
| h-L5-e1.0 | BTC | 28 | +0.12 | 0.266 | 3/5 | 28 trades < 30 |
| h-L5-e1.0 | ETH | 28 | +0.77 | 0.694 | 4/5 | 28 trades; ordering luck-indistinguishable |
| h-L10-e0.5 | BTC | 79 | −0.91 | 0.917 | — | everything |
| h-L10-e0.5 | ETH | 61 | +0.26 | 0.267 | 2/5 | consistency |
| h-L10-e1.0 | BTC | 18 | −0.46 | 0.839 | — | everything |
| h-L10-e1.0 | ETH | 15 | +0.12 | 0.384 | — | count + consistency |
| h-L21-e0.5 | BTC | 43 | +0.19 | 0.086 | — | CI spans zero |
| h-L21-e0.5 | ETH | 41 | +0.31 | 0.955 | — | ordering pure luck |
| h-L21-e1.0 | BTC | 9 | +0.38 | 0.328 | — | 9 trades, structurally blind |
| h-L21-e1.0 | ETH | 10 | +0.11 | 0.452 | — | count |

The pattern is uniform: positive Sharpe readings concentrate exactly where
the sample is too thin to say anything (L21-e1.0: 9–10 trades in two years),
and evaporate where the sample thickens. That is what noise looks like when
a family is measured at the resolution it deserves.

## 4. What the family leaves behind

- The multi-week trend direction is closed at high resolution in both
  universes the data plane carries: dead in 14 years of gold, dead in two
  certifiable years of crypto. The honest expectation written before
  measurement — "the program's best prior of a tradeable edge" — is now
  measured negative; the boring-QuantConnect capability is not ours to sell.
- The G-family funding-carry declaration remains the one open mechanism
  with a structural (non-forecast) thesis, and its preconditions are now
  met: perp tapes ingested, funding joins keyed, settlement marks real,
  execution fine.
- The entries-null and synthetic confirmation tiers still have never run
  on a live survivor — no cell in any family has passed the gate since the
  tiers were wired. They exist, they are tested, they are unexercised.
