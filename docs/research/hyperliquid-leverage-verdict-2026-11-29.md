# Hyperliquid leverage replay: no pass

**The primary portfolio did not support 12–20% average monthly net return or a
doubling over the unlevered benchmark.** The 1× trend rule was selected in
development, not after looking at its holdout result. From August to October
2026 it averaged **−0.69% per month** after base costs and **−1.82%** under
stress; adverse drawdown was **8.44% / 10.96%**, respectively. The rebalanced
1× long benchmark averaged **+1.00% / +0.77%**; every leveraged primary
variant lost money under stress. No paper desk promotion, deployment, or
funded order was made.

## Primary portfolio

The [locked protocol](hyperliquid-leverage-protocol.md) used Hyperliquid
SP500, XYZ100, NVDA, TSLA and GOLD perpetuals, with BTC as a separate
comparison. May–July selected the rule; August–October was the single holdout.
The selection returned **+0.18%** arithmetic monthly in development stress,
then **−3.59%, −1.90%, +0.03%** in the three holdout months, for **−5.40%**
cumulative. In holdout stress, fees and slippage cost $470.61 and signed
funding contributed +$11.15 on the $10,000 paper book.

All variants below are disclosed to show the search, not to pick a new winner.
Return columns are monthly after fees, slippage and modeled funding.
Drawdown is the adverse intrabar stress bound in the protocol. The final
column shows the 7-day / 14-day block resampling frequency of a 50% peak
drawdown under stress. Zero in both means no hit in either set of 2,000
conditional paths, not absence of risk.

| Rule | Base mean / geometric | Stress mean / geometric | Base / stress drawdown | Stress modeled ruin, 7d / 14d |
|---|---:|---:|---:|---:|
| **Trend 1× (frozen)** | −0.69% / −0.70% | −1.82% / −1.83% | 8.44% / 10.96% | 0% / 0% |
| Trend 2× | −0.62% / −0.67% | −2.89% / −2.94% | 13.93% / 18.46% | 10.55% / 5.30% |
| Trend 3× | +0.26% / +0.11% | −3.15% / −3.33% | 17.22% / 23.30% | 35.35% / 26.90% |
| Trend 5× | +4.33% / +3.67% | −1.52% / −2.32% | 23.50% / 28.93% | 63.25% / 55.15% |
| Breakout 1× | −2.93% / −2.93% | −4.72% / −4.72% | 9.99% / 13.80% | 9.80% / 8.35% |
| Breakout 2× | −5.79% / −5.79% | −9.28% / −9.29% | 18.72% / 25.74% | 99.80% / 99.85% |
| Breakout 3× | −8.56% / −8.56% | −13.68% / −13.68% | 26.38% / 36.05% | 100% / 100% |
| Breakout 5× | −13.86% / −13.87% | −21.98% / −21.99% | 39.14% / 52.63% | 100% / 100% |
| Reversion 1× | −1.02% / −1.02% | −2.90% / −2.90% | 5.34% / 8.94% | 0% / 0.05% |
| Reversion 2× | −2.30% / −2.31% | −6.06% / −6.08% | 10.69% / 18.03% | 73.30% / 71.95% |
| Reversion 3× | −3.87% / −3.90% | −9.51% / −9.55% | 16.00% / 27.17% | 98.95% / 98.90% |
| Reversion 5× | −7.99% / −8.06% | −17.25% / −17.35% | 26.68% / 45.03% | 100% / 100% |
| Rebalanced long 1× | +1.00% / +0.85% | +0.77% / +0.62% | 8.01% / 8.02% | 0% / 0% |
| Cash (zero yield) | 0% / 0% | 0% / 0% | 0% / 0% | 0% / 0% |

The 5× trend was the strongest primary base-case variant but did not reach
the original target, did not double the 1× long benchmark under stress, and
breached the 25% stress drawdown cap. A percentage improvement relative to
the negative 1× trend itself is not a useful success measure: the 5× trend
improved base geometric return by 4.37 percentage points, but worsened it by
0.49 points under stress. No historical sleeve hit the study's simplified
maintenance threshold. The 5× primary breakout crossed the separate 50%
portfolio loss threshold even in development stress (63.80% drawdown).

## BTC control (not eligible for selection)

BTC 5× breakout superficially reached the lower target on the base
arithmetic average, but its geometric return was 6.14%, drawdown exceeded
50% even under base assumptions, and its stressed compounded return fell
below the unlevered long control. BTC 2× trend went from +11.97% monthly
geometric return in development stress to −5.65% on holdout stress.

| Rule | Base mean / geometric | Stress mean / geometric | Base / stress drawdown | Stress modeled ruin, 7d / 14d |
|---|---:|---:|---:|---:|
| Trend 1× | −1.26% / −1.49% | −1.99% / −2.22% | 15.92% / 16.61% | 14.75% / 11.95% |
| Trend 2× | −3.18% / −4.12% | −4.69% / −5.65% | 30.59% / 32.94% | 82.35% / 80.15% |
| Trend 3× | −5.65% / −7.81% | −7.99% / −10.17% | 45.03% / 48.04% | 98.65% / 98.45% |
| Trend 5× | −11.80% / −18.01% | −15.76% / −21.96% | 69.07% / 72.27% | 100% / 100% |
| Breakout 1× | +2.94% / +2.69% | +2.32% / +2.05% | 12.51% / 13.32% | 0% / 0.05% |
| Breakout 2× | +5.68% / +4.66% | +4.37% / +3.28% | 23.97% / 25.79% | 11.80% / 10.60% |
| Breakout 3× | +8.19% / +5.89% | +6.14% / +3.71% | 34.61% / 37.26% | 47.45% / 45.60% |
| Breakout 5× | +12.45% / +6.14% | +8.73% / +2.17% | 53.49% / 56.96% | 93.70% / 93.50% |
| Reversion 1× | −0.36% / −0.52% | −1.49% / −1.65% | 16.57% / 16.88% | 11.15% / 8.30% |
| Reversion 2× | −1.27% / −1.95% | −3.54% / −4.23% | 31.40% / 31.95% | 66.50% / 66.45% |
| Reversion 3× | −2.72% / −4.32% | −6.13% / −7.74% | 44.52% / 45.26% | 91.50% / 91.50% |
| Reversion 5× | −7.21% / −11.93% | −12.80% / −17.45% | 65.86% / 66.81% | 99.45% / 99.60% |
| Rebalanced long 1× | +7.12% / +6.33% | +7.01% / +6.23% | 12.88% / 12.88% | 0% / 0.05% |
| Cash (zero yield) | 0% / 0% | 0% / 0% | 0% / 0% | 0% / 0% |

## Reproduce and interpret

Run from `backend/` using the locked environment; both phases were replayed
on Devin cloud with public Hyperliquid data only:

```sh
uv run --locked python -m scripts.hyperliquid_leverage development > development.json
uv run --locked python -m scripts.hyperliquid_leverage holdout \
  --development-lock development.json > holdout.json
uv run --locked pytest -q tests_trading/test_hyperliquid_leverage.py
```

The per-phase JSON contains per-market source fingerprints, all scenario
results, monthly breakdowns, opening/closing drawdown, turnover and funding.
The tapes were complete on their expected 4-hour candle and hourly funding
grids. The API caps candles to the latest 5,000 per interval; these exact
windows will eventually require archived input. The canonical holdout result
digest is `5eb690194954514af7328596667213cfd2004eb1af5810dd7219fee593eb9700`.

This is a retrospective, fixed-universe experiment, not a point-in-time
listing census, live fill study or estimate of an account's actual liquidation
probability. It does not model order size minima and rounding, market depth,
correlated trading halts, or venue mark/oracle liquidation paths. Only three
holdout months underpin the resampling; it cannot capture unseen regimes.
Keep this holdout closed for tuning. Before a successor is tested, freeze it
against the unlevered controls, collect prospective mark, spread and depth
data, and evaluate on new paper-only evidence across more regimes.
