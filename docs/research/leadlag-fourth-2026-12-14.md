# Fourth engine: cross-asset lead-lag validation protocol (2026-12-14)

**Status: paper research protocol. Nothing here promotes, routes, or trades
live.** This document is written before the primary validation output is read.
The implementation is `trading/leadlag_engine.py`,
`scripts/validate_leadlag_engine.py`, and the Rust kernels
`hedgefund_native.leadlag_fit` / `hedgefund_native.leadlag_replay`.

## Why this is a distinct engine

The existing carry work is a fully paid spot-long/perp-short funding and basis
book. This engine shares none of that position construction or economic
mechanism. It is a cross-asset information-transmission model:

> Forecast each Hyperliquid crypto perpetual's next 4h return using only the
> other two assets' current and previous 4h returns; size the resulting
> long/short positions by volatility under strict gross caps.

It uses no spot leg, no funding-rate carry signal, no basis spread, no
cointegration hedge, and no target-asset momentum feature. BTC, ETH and SOL
are the universe because their public Hyperliquid hourly candles and realized
funding are complete in the cloud environment. The target's own return is
excluded by construction so this is not simply the previously failed momentum
family in another wrapper. It is also not pairs mean reversion: there is no
equilibrium spread, hedge ratio, ADF gate, or convergence exit.

## Declared primary configuration

- Universe: Hyperliquid BTC, ETH and SOL perpetuals.
- Data: complete consecutive public 1h candles and hourly funding settlements,
  aggregated into UTC-aligned 4h bars.
- Start: 2026-05-21 00:00 UTC, the first complete common hourly point in this
  environment.
- Split: phase A before 2026-10-01 00:00 UTC; phase B from that timestamp to
  the end of the tape. Phase A is the only regression fitting window and is
  in-sample context. Phase B is the untouched fixed-model holdout with a fresh
  equity start and no refit.
- Model: separate ridge regression per target asset. Features are the other
  two assets' current and previous close-close 4h returns; intercept is
  unpenalized, features are standardized inside the training window, ridge is
  1.0, and coefficients are converted back to raw feature units.
- Signal timing: at a 4h boundary only completed closes are used. The position
  is changed at that boundary's bar open and held until the next boundary.
- Sizing: predicted return divided by twice the target asset's trailing 20-bar
  population volatility, capped at ±25% notional per asset; scale all sleeves
  down proportionally if gross exceeds 60%.
- Cost model, primary gate: 24.5 bps one-way per native perp, including
  position changes and terminal liquidation. Base 9.5 bps is sensitivity only.
- Funding: realized hourly Hyperliquid funding. Funding at a bar open is
  charged to the position carried into the boundary before rebalancing; the
  following three settlements use the post-rebalance position. Positive rates
  cost longs and pay shorts.
- Cash reference: FRED DGS3MO, lagged one calendar day and accreted exactly by
  elapsed time.
- Context benchmark: passive equal-gross long BTC/ETH/SOL perp basket at the
  same 60% gross cap and stress cost. It is context, not an alternate
  candidate.

## Tape integrity

A replay is valid only when all three assets form the same consecutive UTC
hourly grid, every 4h group is complete, every funding settlement is present
inside its settlement minute, all prices are positive and finite, and no candle
is inverted. No forward filling, interpolation, symbol substitution, or repair
is allowed. The sealed BTC/SP500 portfolio holdout is unrelated and remains
untouched.

## Declared holdout gates

The primary stress-cost configuration is validated only if **all** hold:

1. At least 300 holdout 4h bars.
2. At least 100 active bars and 20 position changes, so a passive accident or
   no-trade artifact cannot pass.
3. Net return after costs and realized funding is positive.
4. Net return exceeds the cash reference.
5. Block-bootstrap annualized 4h Sharpe CI lower bound is positive.
6. A majority of five sequential walk-forward windows is profitable for the
   fixed parameters.
7. Maximum drawdown is strictly below 10%.

A failure is rejection, not permission to tune the date split, ridge, windows,
assets, caps, costs, or thresholds on the same holdout. Sensitivities are
reported but never selected after inspection.

## Known limitations

- Boundary fills are idealized: no latency, spread/depth observation, partial
  fills, outage, or queue behavior. The 24.5 bps stress cost is a haircut, not
  measured market impact.
- Funding marks use the hourly public candle open as the settlement-mark proxy,
  not the venue oracle price.
- Shared-cash accounting is fully collateralized and conservative; it is not
  venue-certified margin or liquidation logic. Gross is capped at 60%, but
  exact cross-margin liquidation behavior is unmodeled.
- Three correlated crypto assets and one compressed 2026 window are a narrow
  sample. Lead-lag can invert by regime and may reflect microstructure or
  common-beta timing rather than persistent information transmission.
- The activity gate is weak evidence of independent bets: continuous volatility
  resizing can produce a weight change at almost every boundary even when the
  economic position is persistent. A future positive candidate would need a
  stricter episode/independence definition before validation.
- The regression is fixed from phase A by design. That prevents holdout
  refitting but does not remove the broader repository-level multiple-testing
  problem; many directional families have already been tried historically.
- There is no measured one-year window because complete common venue history
  begins 2026-05-21. Annual figures are geometric projections only.

## Result read after the declared run

**Verdict: rejected by the declared holdout gates.** The tape ran from
2026-05-21 00:00 UTC through 2026-12-14 12:00 UTC (exclusive), 1,245 4h bars
per asset, with 447 phase-B bars. Source digest
`b893e10f0123770654eea3d6f86dc06582b20f12bb14e64d35b15472674eb714`; DGS3MO CSV
SHA-256 `61f911f9c5bfb1c3f644b1b09cddffb21fd37e4b418105699a24545dab01ce10`.

Primary stress-cost results:

| window | net after costs/funding | cash reference | excess vs cash | annualized projection | max drawdown | Sharpe CI lower | walk-forward |
|---|---:|---:|---:|---:|---:|---:|---:|
| full observed tape | -18.975% | +2.288% | -21.263% | -30.952% | -19.335% | -11.606 | 0/5 |
| phase A fit window | -10.940% | +1.416% | -12.356% | -27.253% | -10.949% | -12.764 | 0/5 |
| phase B holdout | -8.754% | +0.872% | -9.626% | -36.183% | -9.159% | -12.837 | 0/5 |

The activity gates passed mechanically (426 active bars and 426 position
changes in 447 holdout bars), but every economic/statistical gate failed.
Drawdown stayed just inside the declared 10% limit; that does not rescue the
negative return. The longest underwater run was 426 bars, about 71 days.

Holdout decomposition: close-mark trading PnL was **-1.150%**, realized funding
cost another **-0.055%**, and modeled transaction costs consumed **-7.549%**,
for the -8.754% total. The zero-cost diagnostic was still **-1.216%** in the
holdout, so this is not a good strategy merely hidden by fees: the fixed
phase-A model had no positive frictionless holdout economics either. Base-cost
sensitivity remained negative at -4.210% holdout net and is not a candidate.

### Weekly and monthly holdout returns, primary stress configuration

These are close-to-close returns on normalized initial equity. The final partial
period includes terminal liquidation cost because validation measures a closed
round trip.

| week ending | net return |
|---|---:|
| 2026-10-04 | -0.026% |
| 2026-10-11 | -1.476% |
| 2026-10-18 | -0.790% |
| 2026-10-25 | -0.741% |
| 2026-11-01 | -1.244% |
| 2026-11-08 | -0.320% |
| 2026-11-15 | -1.065% |
| 2026-11-22 | -1.421% |
| 2026-11-29 | -0.649% |
| 2026-12-06 | -1.570% |
| 2026-12-13 | +0.265% |
| 2026-12-20 (partial) | -0.067% |

| month ending | net return |
|---|---:|
| 2026-10-31 | -4.157% |
| 2026-11-30 | -3.683% |
| 2026-12-31 (partial through 2026-12-14) | -1.155% |

There is no measured one-year return: common venue history covers only 0.568
years. The annualized projection for the primary holdout is -36.183%; it is an
extrapolation of a loss, not observed annual performance.

### Fixed phase-A coefficients and forecast quality

Rows are BTC, ETH, SOL; columns are intercept, first-other current, first-other
previous, second-other current, second-other previous, in raw return units:

| target | coefficients |
|---|---|
| BTC | +0.000142, -0.061995, +0.004380, +0.030487, -0.004717 |
| ETH | +0.000377, +0.016212, +0.088047, -0.024896, -0.037845 |
| SOL | +0.000492, +0.031334, -0.024251, -0.059475, +0.018945 |

Holdout forecast correlations were weak and unstable across assets: BTC +0.098,
ETH -0.001, SOL +0.094, pooled +0.052 over 1,278 asset-bar observations. The
positive BTC/SOL correlations are far too small to imply economic edge after
volatility scaling, funding, and transaction costs. Phase-A pooled correlation
was only +0.048, so the problem was not merely a good in-sample model decaying;
the fitted mechanism was weak from the start.

### Distribution, exposure, and benchmark context

Holdout 4h returns had skewness -0.826, excess kurtosis 12.891, and lag-1
autocorrelation -0.094. The fat tail means the Sharpe point estimate is fragile;
the block bootstrap is the appropriate check and was deeply negative. Mean gross
exposure was only 6.65% and mean net exposure +4.73%, versus the 60% gross cap.
The passive equal-gross long basket lost -29.179% with -32.920% drawdown in the
same holdout, but that comparison is not alpha evidence: the engine was mostly
in cash, so outperforming a fixed 60%-gross directional basket is de-risking,
not proof of a return stream.

### Backtest-review verdict

VERDICT: LIKELY ARTIFACT / REJECTED

Fatal issues: negative holdout return even at zero modeled cost, stress cost
several times larger than any gross edge, weak pooled forecast correlation,
negative bootstrap confidence, zero profitable walk-forward windows, idealized
boundary execution, oracle-mark approximation, and a close-close training
target whose replayed entry occurs at the next bar open.

Statistics: holdout net -8.754%, excess versus cash -9.626%, observed Sharpe
-9.342, CI lower -12.837, maximum drawdown -9.159%, longest underwater run 426
bars; skewness -0.826, excess kurtosis 12.891, lag-1 autocorrelation -0.094.

Next test: none on this holdout. Any materially different model must be treated
as a new hypothesis and validated on future untouched data or a genuinely
independent market universe, with execution-realistic boundary fills measured
before promotion is even discussed.

### Consequence

This is a genuinely distinct fourth-engine candidate, but the evidence is
negative. It remains unregistered, off by default, and paper-research-only.
The correct durable outcome is the negative validation and reusable native
lead-lag harness, not activation. The separate carry PR remains validation of
the pre-existing carry experiment and must not be counted as this fourth
engine. The explicitly labeled 75/25 research-proxy overlay in
`leadlag-portfolio-comparison-2026-12-14.md` also makes the baseline portfolio
worse (-3.171% versus -1.237% over the pre-seal 67-day window), so it provides
no portfolio-level rescue.
