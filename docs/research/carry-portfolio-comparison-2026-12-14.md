# Carry sleeve in the portfolio: comparison and evidence gaps (2026-12-14)

**Status: descriptive arithmetic only. No validation, registration, promotion,
paper-desk change, or live-trading implication.** The carry engine failed its
own declared holdout gates; this document exists to answer the portfolio
question without laundering that failure into approval.

## What can and cannot be measured today

A true overall-portfolio out-of-sample comparison is **not yet available in the
cloud**:

1. The live three-book paper portfolio runs on the Pi. Its equity tapes are not
   in this repository or visible in the cloud session. Supabase currently
   carries bot status and only a stale single aggregate equity record, not the
   three books' time-aligned equity curves.
2. The frozen 26-week BTC/SP500 prospective portfolio holdout is sealed from
   2026-12-07 00:00 UTC until 2027-06-07. Reading or scoring that tape now
   would violate its protocol, so this comparison stops before it begins.
3. The existing Main/Crypto/TradFlow books have **zero validated strategies**.
   There is therefore no validated baseline return stream to compound a fourth
   engine into.

The comparison below is consequently a transparent historical overlay, not
independent out-of-sample evidence. Its baseline is the frozen
`portfolio-replay-v1` research portfolio — crypto-tilted trend under stress —
not the live Pi desk's measured performance. The carry sleeve is the primary
2x stress-cost BTC Binance-spot/Hyperliquid-perp configuration from
`hyperliquid-carry-fourth-2026-12-14.md`.

## Construction

- Window: 2026-10-01 00:00 UTC through 2026-12-07 00:00 UTC, end exclusive
  (0.18344 years; 67 days). Ending at the sealed holdout boundary means no
  prospective holdout tape is read.
- Blend: 75% baseline plus 25% carry, fixed at inception. This represents one
  equal fourth sleeve beside three existing books; it is not a fitted or
  selected allocation.
- Accounting: fixed sleeves, no cross-margining, no rebalancing between the
  baseline and carry sleeve, no correlation benefit or shared collateral
  credit. Both sides include their modeled stress entry/exit costs and terminal
  liquidation.
- Baseline primary: crypto-tilted trend stress. Crypto-tilted passive stress is
  shown as the protocol's same-weight control, not as a candidate to select.
- Cash: FRED DGS3MO, lagged one day and time-weighted. Over the window cash
  accrues +0.782%.
- Digests: baseline input `fe0bb18425b1c0a40f8ad260aed3c453e4fa2b516b73696f69e7fb6b428e192a`;
  carry tape `487843d749a1f7eea3cb8fc9e5354fa73f8f84c47cbe47492b1779c28be3fa67`;
  cash CSV `fea5fc57eda4b428a4c835c70484699373af1b062a91ee2bf00755574730d223`.

## Headline comparison

| series | net after costs | excess vs cash | annualized projection | max drawdown |
|---|---:|---:|---:|---:|
| baseline trend, no carry | -1.237% | -2.019 pp | -6.559% | -3.036% |
| baseline passive control | -25.694% | -26.477 pp | -80.190% | -29.989% |
| carry sleeve alone | +0.360% | -0.422 pp | +1.979% | -0.323% |
| 75/25 blend | -0.838% | -1.620 pp | -4.482% | -2.271% |

Arithmetic increment of adding the carry sleeve to the trend baseline:
**+0.399 percentage points** over the 67-day window, exactly
`0.25 × (0.360% - (-1.237%))`. This is not incremental alpha evidence: it is a
mechanical fixed-weight overlay on one historical window. It also does not make
the blend profitable absolutely or against cash.

Machine-readable output: `backend/data/carry-portfolio-comparison.json` when
reproduced locally; the artifact is operational evidence and intentionally not
committed.

The annual column is a geometric projection from 67 days, not a measured annual
return. There is no valid annual measurement.

## Weekly net returns

The final week is a boundary week containing only the terminal liquidation
mark at 2026-12-07 00:00 UTC; it is not a full week. Zero baseline-trend weeks
are genuinely flat because that model was in cash, not missing data.

| week ending | baseline trend | carry | 75/25 blend | passive control |
|---|---:|---:|---:|---:|
| 2026-10-04 | +0.755% | -0.263% | +0.501% | +0.755% |
| 2026-10-11 | -0.505% | +0.108% | -0.353% | -0.505% |
| 2026-10-18 | -1.479% | +0.103% | -1.085% | -2.765% |
| 2026-10-25 | 0.000% | +0.116% | +0.029% | -0.112% |
| 2026-11-01 | 0.000% | +0.115% | +0.029% | -1.978% |
| 2026-11-08 | 0.000% | +0.111% | +0.028% | -2.310% |
| 2026-11-15 | 0.000% | +0.102% | +0.026% | -6.048% |
| 2026-11-22 | 0.000% | +0.060% | +0.015% | -5.975% |
| 2026-11-29 | 0.000% | -0.006% | -0.002% | +1.674% |
| 2026-12-06 | 0.000% | +0.077% | +0.019% | -10.723% |
| 2026-12-13 boundary | 0.000% | -0.163% | -0.041% | -0.610% |

## Monthly net returns

December is a six-calendar-day partial month plus the terminal liquidation
mark at the boundary, not a measured month.

| month ending | baseline trend | carry | 75/25 blend | passive control |
|---|---:|---:|---:|---:|
| 2026-10-31 | -1.237% | +0.184% | -0.882% | -4.680% |
| 2026-11-30 | 0.000% | +0.296% | +0.075% | -13.686% |
| 2026-12-31 partial | 0.000% | -0.120% | -0.030% | -9.685% |

## Existing carry engine versus this work

David already had the carry hypothesis and a paper carry book before this task.
This work therefore does **not** create a second independent carry alpha or a
new return stream that can simply be added to the old one. Its incremental
engineering value is:

- a Rust/native replay kernel with exact Python parity tests;
- a complete public-data validation harness with tape integrity checks;
- predeclared cash, stress-cost, walk-forward, leverage-sensitivity and margin
  accounting;
- a negative out-of-sample verdict instead of an untested positive story;
- systemd preparation for prospective keyless paper evidence collection.

Any future portfolio claim must net the carry sleeve against whatever capital
the pre-existing carry experiment already uses. Adding both would double-count
the same hypothesis.

## Consequence

The blend's arithmetic improvement over the trend baseline does not rescue the
economics: the blend remains negative, below cash, and evidence-free as an
out-of-sample portfolio claim. The correct next measurement is prospective and
operational: synchronized time-aligned equity curves for all paper sleeves,
including the pre-existing carry book, exported to a cloud-readable store.
Until that exists, weekly/monthly/annual overall portfolio performance cannot
be honestly certified.
