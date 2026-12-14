# Fourth engine: Hyperliquid funding-carry validation (2026-12-14)

**Status: paper research only. Nothing here promotes, routes, or trades live.**
This document declares the validation protocol for the fourth engine before its
full-window result is read. The implementation is `trading/hyperliquid_carry.py`,
`scripts/validate_hyperliquid_carry.py`, and the Rust kernel
`hedgefund_native.carry_book_replay`.

## Why this engine

The repository's directional candidates repeatedly failed untouched data:
momentum/continuation at 4h and 1h did not retain edge, while the L-carry line
was the only family with positive historical economics. Its earlier caveats are
explicitly kept: venue concentration, idealized execution, capital efficiency,
and cash-opportunity cost. The fourth engine therefore does not invent another
weak directional signal. It operationalizes the narrowest positive hypothesis:

> Fully paid BTC spot long, short BTC perpetual on Hyperliquid, isolated margin,
> collecting funding when positive funding pays shorts, measured net of both
> legs' costs and against cash.

Binance spot is used for the spot tape because Binance spot public data is
reachable from this host through `data-api.binance.vision`; Binance USD-M is
not. Hyperliquid supplies the perp tape and realized hourly funding. This is
the same public/keyless venue pair as the existing paper carry runner.

## Declared primary configuration

- Asset: BTC (`BTCUSDT` spot / `BTC` perp).
- Quantity: normalized to one BTC in validation.
- Entry: first aligned hourly open.
- Exit: final aligned hourly close.
- Perp margin: isolated, 2x leverage.
- Margin estimate: adverse hourly high, 5% maintenance margin, no venue-tier
  schedule. This is not exchange-certified liquidation logic; it is a
  deliberately conservative research estimate.
- Stress costs, primary gate: 25 bps spot plus 24.5 bps perp, charged at entry
  and exit.
- Base costs, sensitivity only: 14 bps spot plus 9.5 bps perp.
- Leverage sensitivity only: 1x and 4x. Leverage scales risk and capital use;
  it does not create alpha. Sensitivities are never selected after inspection.
- Cash reference: FRED DGS3MO, lagged one calendar day and accreted daily.
- Split: phase A before 2026-10-01 00:00 UTC, phase B from that timestamp to
  the end of the tape. Phase A is context/screening; only phase B gates.
- History limit: Hyperliquid's public candle endpoint has complete BTC hourly
  candles from 2026-05-21 00:00 UTC in this environment. Consequently there is
  **no observed one-year window**. Annual figures are geometric annualizations
  of the observed partial-year tape and must be labelled as projections, never
  as measured one-year performance.

## Accounting

Committed capital is the fully paid spot leg plus initial isolated perp margin
plus entry costs. Return on capital uses that committed amount. Positive
funding accrues to the short perp. The entry-hour settlement is excluded
because the pair enters at that bar's open. Basis PnL is the sum of the spot
and short-perp legs. Exit costs are realized at the final close.

The accounting hot loop is Rust for determinism and speed. Python owns public
I/O, alignment, point-in-time validation, cash reference construction, and the
report. The Python reference is retained in tests; exact native/Python parity
is a merge gate. No C++ or handwritten assembly is used because no measured
hot-loop bottleneck justifies either under the native roadmap.

## Tape integrity

A replay is valid only when spot candles, perp candles, and funding settlements
form one consecutive UTC hourly grid. Any missing candle, duplicate settlement,
non-finite price/rate, inverted candle, unexpected symbol, or misaligned grid
fails closed. No forward filling, interpolation, or repair is allowed. Funding
timestamps must fall inside the settlement minute. The first bar is context
only; entry-hour funding never accrues.

## Declared holdout gates

The primary 2x stress-cost configuration is validated only if **all** of the
following hold in phase B:

1. At least 1,000 hourly funding-settlement events.
2. No liquidation-estimate breach.
3. Net return after both legs' entry and exit costs is positive.
4. Net return exceeds the cash reference.
5. Block-bootstrap annualized hourly Sharpe CI lower bound is positive.
6. A majority of five sequential walk-forward windows is profitable for the
   fixed parameters.

A failure is a rejection, not an invitation to tune dates, fees, leverage, or
thresholds on the same holdout. If the gate rejects, the honest output is a
negative result and the paper engine remains an experiment rather than a
validated profit engine.

## Known limitations

- Funding notional uses the hourly perp open as the settlement-mark proxy,
  not the venue oracle price. The hourly open is the same approximation the
  public paper runner uses; oracle/mark differences are unpriced.
- Execution is idealized: no legging, latency, partial fills, borrow/collateral
  transfer costs, venue outage, withdrawal delay, or order-book impact.
- Cross-venue operational risk is real and unpriced except through the stress
  cost haircut.
- Margin logic is an estimate. A production-capable version would need the
  venue's exact tiered maintenance schedule and oracle/index treatment.
- Funding is regime-dependent. Positive carry in one compressed window is not
  a permanent market feature.
- The live paper runner settles funding according to the existing 8h book
  abstraction by summing realized hourly Hyperliquid payments; validation uses
  the realized hourly events directly.

## Result read after the declared run

**Verdict: rejected by the declared holdout gates.** The tape ran from
2026-05-21 00:00 UTC through 2026-12-14 16:00 UTC (exclusive), 4,984 hourly
rows, with 1,792 phase-B settlement events. Source digest
`e423fb4b280edc15b0dc1ba1d88d0fdda87d0be60b233b421642ee3fe886d95c`; DGS3MO CSV
SHA-256 `61f911f9c5bfb1c3f644b1b09cddffb21fd37e4b418105699a24545dab01ce10`.
The exact tape can be pinned with `--archive-input` and reproduced later with
`--input`; archive identity, hourly grid, and content digest fail closed on any
mismatch.

The primary 2x stress-cost configuration was nominally positive but not good
enough economically or statistically:

| window | net after costs | cash reference | excess vs cash | annualized projection | max drawdown | Sharpe CI lower | walk-forward |
|---|---:|---:|---:|---:|---:|---:|---:|
| full observed tape | 2.148% | 2.290% | -0.142% | 3.809% | -0.341% | 1.221 | 4/5 |
| phase A | 0.996% | 1.416% | -0.420% | 2.760% | -0.365% | -0.836 | 4/5 |
| phase B holdout | 0.410% | 0.874% | -0.464% | 2.020% | -0.328% | -2.138 | 3/5 |

Decomposition in the holdout: funding contributed +0.915% of committed
capital, cross-venue basis +0.0078%, and entry/exit stress costs consumed
-0.514%. No liquidation-estimate breach occurred; worst margin headroom was
8.76x. Positive carry existed, but the fixed round-trip cost consumed more
than half of it and the remainder did not clear cash. The gate failed on cash
excess and bootstrap confidence.

### Weekly and monthly holdout returns, primary stress configuration

These are close-to-close returns on committed capital. The first week includes
entry costs; the final partial period includes the cost of liquidating at the
final close because the validation measures a closed round trip.

| week ending | net return |
|---|---:|
| 2026-10-04 | -0.268% |
| 2026-10-11 | +0.117% |
| 2026-10-18 | +0.086% |
| 2026-10-25 | +0.126% |
| 2026-11-01 | +0.132% |
| 2026-11-08 | +0.105% |
| 2026-11-15 | +0.089% |
| 2026-11-22 | +0.055% |
| 2026-11-29 | +0.021% |
| 2026-12-06 | +0.068% |
| 2026-12-13 | +0.053% |
| 2026-12-20 (partial) | -0.175% |

| month ending | net return |
|---|---:|
| 2026-10-31 | +0.180% |
| 2026-11-30 | +0.286% |
| 2026-12-31 (partial through 2026-12-14) | -0.056% |

There is no measured one-year return: the venue candle history is only 0.568
years. The annualized projection for the primary full tape is +3.809%, and for
the untouched holdout +2.020%; both are extrapolations, not observed annual
performance.

### Distribution sanity

Hourly returns are far from Gaussian. The full tape has skewness -7.51,
excess kurtosis 223.8, lag-1 autocorrelation -0.337, and a longest underwater
run of 1,003 hours. The holdout has skewness -12.00, excess kurtosis 295.2,
lag-1 autocorrelation -0.259, and a longest underwater run of 496 hours. The
large tail is dominated by terminal liquidation costs in the final partial
period, but the autocorrelation is still a warning against treating the tiny
hourly marks as independent Gaussian observations; the block bootstrap is the
relevant statistical check and it fails in the holdout.

### Leverage/cost sensitivities

| configuration | full net | full excess vs cash | holdout net | holdout excess vs cash |
|---|---:|---:|---:|---:|
| 1x base | +1.823% | -0.467% | +0.511% | -0.363% |
| 1x stress | +1.612% | -0.678% | +0.308% | -0.567% |
| 2x base | +2.430% | +0.140% | +0.681% | -0.193% |
| 2x stress | +2.148% | -0.142% | +0.410% | -0.464% |
| 4x base | +2.915% | +0.625% | +0.817% | -0.058% |
| 4x stress | +2.576% | +0.286% | +0.491% | -0.383% |

Leverage increases return on committed capital by reducing margin, not by
creating edge. Even 4x did not beat cash in the holdout. No sensitivity is a
validated candidate.

### Backtest-review verdict

VERDICT: UNPROVEN

Fatal issues: holdout net return does not beat cash, block-bootstrap Sharpe CI
lower bound is negative, execution/legging/liquidity and venue oracle funding
marks remain unpriced, and the margin model is an estimate rather than venue-
certified liquidation logic.

Statistics: holdout net +0.410%, excess versus cash -0.464%, observed Sharpe
1.743, CI lower -2.138, maximum drawdown -0.328%, longest underwater run 496
hours; hourly returns have skewness -12.00, excess kurtosis 295.2, and lag-1
autocorrelation -0.259.

Next test: collect a fresh untouched settlement-by-settlement paper tape with
realized quote/fill timing and venue margin fields, then evaluate the same
fixed configuration without changing parameters.

### Consequence

The fourth engine is implemented and reproducible, but the backward-looking
evidence does **not** validate it as a profit engine. It remains paper-only.
The correct next evidence is prospective: let the public-data paper book accrue
settlement-by-settlement records and compare realized funding, fees, spread,
margin headroom, and cash excess without refitting the hypothesis. A later
promotion decision needs a fresh untouched sample and an execution model that
prices legging and liquidity; this result does not license one. The separate
fixed-sleeve portfolio arithmetic and its evidence gaps are in
`carry-portfolio-comparison-2026-12-14.md`.
