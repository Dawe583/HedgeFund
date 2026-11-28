# G/H re-read under the synthetic-path tier — the positive cells examined

Date: 2026-11-28. Companion to `boundary-synthesis-2026-11-27.md`.
This note separates the recorded phase-A rejections of G and H from
the descriptive synthetic stress results for two H configurations.

## 1. What the H ledger actually contains

| cell | sym | trades | Sharpe | historical MDS heuristic |
|---|---|---|---|---|
| h-trend-L63-e1.0-crypto | BTCUSDT | 3 | +1.24 | 1.44 |
| h-trend-L5-e1.0-crypto | ETHUSDT | 27 | +1.00 | 0.48 |
| h-trend-L63-e0.5-crypto | BTCUSDT | 18 | +0.92 | 0.59 |
| h-trend-L5-e0.5-gld | GLD | 531 | −1.48 | 0.11 |
| h-trend-L10-e0.5-gld | GLD | 382 | −0.87 | 0.13 |
| h-trend-L21-e0.5-gld | GLD | 259 | −0.61 | 0.16 |

Positive historical Sharpe was not exclusive to short lookbacks: the
earlier L63 crypto configurations also had positive readings, with only
3 and 18 trades. The cited GLD rows were negative. None passed validation.
The MDS column records the historical independent-trade heuristic; it is
not a power calculation in the annualized-Sharpe units of the table.

## 2. The generalization measurement

32 synthetic paths per cell, stationary bootstrap mean block 15, full kernel
per path, daily bars:

| cell | observed | ensemble mean | p05…p95 | frac pos | p-gen |
|---|---|---|---|---|---|
| h-trend-L5-e1.0-ETH | +1.00 | +0.35 | −0.97…+1.42 | 0.69 | **0.21** |
| h-trend-L63-e0.5-BTC | +0.92 | −0.10 | −1.49…+1.00 | 0.50 | **0.12** |

Both observed values fall within the central 90% of the sampled model.
The 0.21 and 0.12 figures are corrected exceedance fractions, not tests of
a no-edge null: resampling source blocks can preserve the structure a
strategy exploits. Both configurations separately failed the minimum-trade
and bootstrap checks on the original history.

## 3. What survives, honestly

L5-ETH's +0.35 ensemble mean is descriptive of the fitted resampling
model, not proof of positive out-of-sample expectancy. It motivated a
separate declaration, J, without changing the H rows or their verdicts.

## 4. G-funding-carry — nothing to re-read

All 16 G rows were rejected, with observed Sharpe −3.22 to −2.03 in
phase A. No positive cell was selected for synthetic stress. Net returns
alone do not decompose how much of the loss came from funding, price
movement or other costs.
