# S&P 500 risk overlay: frozen paper protocol

**Hypothesis:** keeping S&P 500 exposure but reducing it in a long downtrend
can offset trading costs and missed rebounds. The hurdle is a **3 percentage
point** difference between net strategy CAGR and the S&P 500 total-return
index CAGR, not 3% of the index return. Test one untuned rule; no live orders.

- **Rule:** target 100% long when the latest completed SPY session close is
  at or above its 200-session simple moving average (including that close),
  and 50% long otherwise. No leverage, no shorts, idle USD earns zero.
  Rebalance once per day to the target, charging costs on turnover only.
- **Historical test:** 2007–2025 inclusive, with 2006 (and earlier if needed)
  for indicator warm-up only. Use Yahoo Finance dividend/split-adjusted SPY
  OHLC and S&P 500 Total Return (`^SP500TR`, dividends reinvested). Require
  matched session dates during evaluation; do not forward-fill a missing row.
  Start both accounts at the first common session close, use only the
  preceding session's completed signal to trade the current close, and exit
  at the last close. Deduct 5/15 bps per side on base/stress SPY turnover;
  the total-return index is a frictionless benchmark. Also compare with
  investable SPY buy-and-hold (same charges, no daily resizing needed).
- **Venue check:** `xyz:SP500`, Nov 1–29, 2026 UTC, end exclusive, untouched
  for this contract: the earlier directional replay ended on Nov 1, the
  funding screen did not include it, and the price-spread screen excluded
  it. Apply the same SPY signal from the most recent completed US session
  strictly before each UTC date, filling at 04:00 UTC. Compare with a daily
  rebalanced 1× long in the same contract. Require complete venue candles
  and hourly funding and a trade indication on any simulated fill; if
  unavailable, report no venue result. Charge 14/47 bps base/stress plus
  hourly funding per the [existing replay](hyperliquid-leverage-protocol.md).
  Do not annualize this four-week check or use it to assess the CAGR hurdle.
- **Risk and decision:** report marked and adverse peak-to-trough drawdown
  (price lows while holding, versus peaks in marked equity), perpetual
  maintenance breaches, and conditional frequencies of a 50% peak loss in
  2,000 circular resamples with 7- and 14-observation blocks, fixed seed 14.
  Use one year of observations per path (252 sessions or 365 UTC days).
  The index lacks tradable intraday lows, so report its close drawdown only.
  A historical pass needs the CAGR hurdle under stress and no worse adverse
  drawdown than passive SPY; even a pass needs fresh venue data for validation.
  Resampling past returns does not estimate the true probability of ruin.

The historical window precedes the other Hyperliquid evaluations. It is an
untuned proxy test, not proof of venue execution or isolation from public
knowledge of past market regimes. Data sources: [SPY](https://finance.yahoo.com/quote/SPY/history/),
[S&P 500 Total Return](https://finance.yahoo.com/quote/%5ESP500TR/history/),
[Hyperliquid market-data API](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/info-endpoint).

Session completeness is checked against hashes of the ordered ISO session dates
from [exchange-calendars v4.11.3](https://github.com/gerrymanoim/exchange_calendars/tree/4.11.3)
(`XNYS`), for the fixed SPY history and venue signal windows, including warm-up.
