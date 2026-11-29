# Hyperliquid funding-spread screen: frozen protocol

**Hypothesis:** offsetting contracts on the same underlying can earn a
funding differential without relying on directional trend. That differential
is not profit if basis changes, fees and slippage exceed it.

- **Frozen universe:** same-label stock or equity-index ETF pairs
  `xyz:NVDA / io:NVDA`, `xyz:AAPL / io:AAPL`, and `xyz:SMH / para:SMH`;
  separately `xyz:GOLD / PAXG` as a gold proxy pair, and native
  `BTC / @142` (UBTC/USDC spot) as the crypto control. The instruments were
  matched from public active-contract metadata, not ranked by past P&L.
  No active equivalent broad SP500/XYZ100 contract was found in the listed
  peer dexes checked. Gold perps and the token are not interchangeable.
- **Test only:** 2026-11-01 to 2026-11-29 (end exclusive): four fixed 7-day
  UTC holds. No parameters or pairs selected on returns; the preceding
  seven days are only signal warm-up. A missing expected price or funding
  timestamp invalidates that pair, not the rest; do not replace it.
- **Rules:** fixed control shorts the first perp and goes long the second
  contract. Funding rule uses the previous week's signed hourly spread
  ending four hours before entry, takes the higher-funding perp short and
  lower-funding leg long only when the magnitude exceeds a base round trip
  at unchanged reference prices. BTC spot may be long only; negative
  funding spreads leave that rule flat. Each week closes both legs before
  the next week. Test 1× and 2× gross on perps; BTC spot/perp only 1×.
  Each pair is a standalone $10,000 paper book, not a diversified portfolio.
- **Costs and capital:** isolated equal starting collateral per leg;
  equal USD notionals sized against the higher entry cost. Charge both
  entry and exit; base/stress per side are HIP-3 14/47 bps, native perp
  9.5/24.5 bps, native spot 12/27 bps, including slippage. Both scenarios
  use the same funding signal. Observe hourly funding rates; signed debits
  use the 4-hour trade high and credits the low. Funding at entry hour
  belongs to the prior position, not the new one.
- **Risk:** test perp leg equity against 5% maintenance at the adverse bar
  extreme after funding debits; a wiped leg is written off and its hedge
  unwound at its own adverse price, then the run stays flat. Track peak-to-
  trough loss at opening/closing marks and simultaneous adverse highs/lows.
  Report any leg wipe and 50% portfolio drawdown frequency in 2,000 365-day
  circular block resamples of daily returns (7- and 14-day blocks, seed 14).
  Four weeks cannot calibrate actual ruin or establish persistently positive
  return; do not annualize P&L or promote these variants on this screen.

Sources: [Hyperliquid public market data](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/info-endpoint),
[fees](https://hyperliquid.gitbook.io/hyperliquid-docs/trading/fees) and
[liquidations](https://hyperliquid.gitbook.io/hyperliquid-docs/trading/liquidations).
