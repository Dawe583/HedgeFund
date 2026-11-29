# Hyperliquid price-spread reversal: frozen protocol

**Hypothesis:** after an unusually large move in the relative price of
related contracts, a one-week hedge can earn more from convergence than it
pays in funding, fees and slippage. This is a price signal, not a funding
signal or a bet on outright direction.

- **Universe:** `xyz:NVDA / xyz:XYZ100`, `xyz:TSLA / xyz:XYZ100`, and
  `xyz:GOLD / xyz:SILVER`. Equity trades hedge a stock with a technology
  index; metals represent related assets, not identical claims. These are
  separate pair books, not independent trials or a pooled portfolio.
  A timestamp-only probe showed `xyz:SP500` starts March 18 on the unused
  pre-April tape; exclude it rather than test a shorter bespoke window.
- **Untuned evaluation:** twelve fixed weeks from January 6 16:00 UTC through
  March 31 16:00 UTC, 2026, both dates Tuesdays, end exclusive. No use of the
  April–November data from the prior replays. Before each entry, use the
  12:00 UTC aligned pair log close ratio versus the ten preceding calendar
  days' same-clock ratios. Require at least eight reference days with trades
  on both legs, and a traded observation. If the current ratio exceeds the
  prior mean by more than 1.5 population standard deviations, short the first
  leg and go long the second; reverse below −1.5; otherwise stay flat. A zero
  standard deviation or insufficient signal observations stays flat.
- **Execution:** each pair starts flat at $10,000 with equal starting
  collateral and equal entry notionals, at 1× gross. Enter at the scheduled
  16:00 open and exit at the last 4-hour close before the next entry. A gap
  in candle or funding timestamps, or zero traded volume on an active entry
  or exit bar, makes that pair unevaluable. Do not replace it. No trades on
  real accounts.
- **Costs and risk:** the [funding-spread protocol](hyperliquid-funding-spread-protocol.md)
  supplies the same isolated-margin simulator, 14/47 bps HIP-3 base/stress
  per side for each leg, signed hourly funding, adverse-price and wipe
  handling. Report net over 84 days, costs/basis/funding, marked and adverse
  drawdown, wipes, and 7-/14-day resampled 50% drawdown frequency. Spot and
  crypto are out of scope for this test.
- **Decision:** compare with cash, disclosing every frozen pair. A positive
  stress result with at least four active weeks, no wipe and adverse drawdown
  under 25% merits only a new preregistered replication. This short screen
  cannot establish profitability or justify promotion; no retuning on it.
