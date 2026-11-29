# Hyperliquid leveraged strategy replay protocol

This is a paper-only research experiment, not an allocation recommendation or
an admission to the paper desk. The benchmark is a 12–20% average monthly net
return; the comparison also reports compounding, drawdown, and modeled ruin.

- **Portfolio:** XYZ100 and SP500, NVDA and TSLA, and GOLD on the Hyperliquid XYZ
  dex. Start with $10,000 of hypothetical collateral; indices, stocks and gold
  each receive one third, equally split within a class. Each sleeve keeps its
  own capital. Native BTC is a separate comparison, never part of selection.
- **Windows (UTC, end exclusive):** warm-up from April 1, 2026; development May 1
  to August 1; holdout August 1 to November 1. Start flat in each evaluation
  window, then close all residual positions on its last candle. Select from
  development only. The holdout has three complete calendar months; it cannot
  establish repeatability across regimes.
- **Signals:** price trend (7-day versus 28-day SMA); channel breakout (close
  beyond the previous 20 daily closes, then hold until crossing the 10-day
  mean or reversing on the opposite breakout); mean reversion (fade closes
  beyond ±1.5 population standard deviations from the prior 10 closes, exit at
  the mean or reverse at the opposite threshold). Signals are evaluated on
  completed UTC days and targets rebalance at the 04:00 UTC 4-hour open.
  Each rule runs at 1×, 2×, 3× and 5× target sleeve leverage. Controls are
  rebalanced 1× long and uninvested cash (zero yield).
- **Costs:** actual hourly funding rates; buy/sell turnover (both sides) charged
  9 bps XYZ / 4.5 bps BTC taker plus 5 bps slippage in base, 27 / 4.5 bps taker
  plus 20 bps slippage in stress. These are scenarios, not historical fee
  quotes or measured fills. Opening-hour funding applies to carried size at the
  bar open before rebalancing; other hours use the modeled bar's worst observed
  trade price for the direction of the funding transfer. Historical oracle/mark
  premiums, market depth, partial fills, latency and actual account tiers are
  not replayed.
- **Risk:** size against sleeve equity after trade costs; test 5% maintenance
  against the adverse 4-hour trade high/low and accumulated funding debits. A
  modeled breach permanently wipes the sleeve. Track peak-to-trough loss at
  opening/closing marks and against simultaneous adverse sleeve extremes (a
  stress bound, not a synchronized price). Report any sleeve breach and the
  frequency of at least 50% portfolio peak-to-trough loss in 2,000 circular block
  resamples of joint daily net returns over 365 days (7- and 14-day blocks,
  seed 14). This frequency is conditional on the observed sample and omits
  liquidation mechanics, unobserved gaps and regime shifts; it is not a
  forecast of true ruin probability.
- **Decision:** pick the highest development stress geometric monthly return
  among strategy variants with no wiped sleeves and at most 25% adverse
  drawdown (lower leverage breaks ties). If none pass, make no selection.
  Show all holdout results to disclose the search, not to replace the selected
  rule. Report whether the selected rule reaches 12% monthly on arithmetic
  and geometric means under stress and remains inside the development risk
  limits; even a numerical pass is not grounds to promote a strategy on
  three months. Do not modify any live or paper desk roster or rules here.

Sources: [public candle and funding API](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/info-endpoint),
[Hyperliquid fees](https://hyperliquid.gitbook.io/hyperliquid-docs/trading/fees),
[liquidations](https://hyperliquid.gitbook.io/hyperliquid-docs/trading/liquidations).

## Development lock (before holdout replay)

Selected **trend at 1×**: +0.16% geometric monthly under stress,
7.81% adverse drawdown, and zero wiped sleeves. The canonical development
JSON SHA-256 is
`4adb411d097f19489272988fff10180908532129f26f4bbd2e4fc269c2028bb6`.
The replay script SHA-256 is
`1abc578fdd9f1439a9f5bb89f164722d24127cce7b3d10fec4b7b4e90b201509`.
The first holdout fetch was rate-limited and returned no scores. Pacing the
API requests changed the script hash; development was rerun and all input
hashes, scores and the selection matched before retrying the holdout.
