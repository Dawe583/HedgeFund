# Hyperliquid multi-source feature panel

First research-only slice: collect one row per day at **04:00 UTC** for
`xyz:SP500` from Nov 1 through Nov 28, 2026. This is a data-quality test on
a previously studied window, not a strategy replay or fresh return evidence.
No roster, sizing, signals or execution policies change.

| Input | Feature | Timing and quality |
| --- | --- | --- |
| Hyperliquid closed 4h candles | 24h realized volatility, active-bar count, 7-day volume z-score | Log returns are squared and summed, then square-rooted. Volatility is missing unless all seven closes needed for six returns have positive volume. Volume is standardized against the preceding 42 bars only; zero variance yields missing. |
| Hyperliquid hourly funding | Sum of 24 settled rates in bps | Uses settlements from the 24h window starting inclusive and ending exclusive. Venue features are available one minute after their 4h bin ends in this model. The public venue tape must include all bar and settlement timestamps. |
| Yahoo Finance S&P 500 price index | Trailing five-session return | Prior US date or earlier only. Require complete source dates against the frozen XNYS calendar. |
| Cboe VIX index | Latest published close | Prior US date or earlier only. Validate against its own frozen date list, including Thanksgiving when XNYS was closed. |

The backward join requires availability strictly before the decision. It
preserves timestamps and marks releases stale after eight hours (venue) or
five calendar days (cash indices); stale and unavailable values remain null,
not zero. For daily references the observation timestamp is a calendar label,
not the exact close. These are conservative modeled availability times,
not measured receipts or a historical vintage archive. Later research
using revisions, filings or macro releases needs publication timestamps
and first-seen records rather than this daily convention.

Run from `backend/`:

```sh
(
  set -e
  uv run --locked python -m scripts.hyperliquid_feature_panel --save-input panel-inputs.json > feature-panel.json
  uv run --locked python -m scripts.hyperliquid_feature_panel --read-input panel-inputs.json > feature-panel-replayed.json
  test -s feature-panel.json
  cmp feature-panel.json feature-panel-replayed.json
)
```

The JSON includes SHA-256 per source, per-feature coverage and timestamped values.
The archive contains the exact normalized inputs to the panel, not the original
provider responses. Live ingestion checks exact venue settlement timestamps before
normalizing them to hourly bins; offline replay verifies the bins but cannot audit
the original settlement times. Keep the archive private if redistribution terms require it.

Data: [Hyperliquid public info API](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/info-endpoint),
[Yahoo S&P 500 prices](https://finance.yahoo.com/quote/%5EGSPC/history/) and
[Cboe VIX history](https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv).
The S&P 500 calendar fingerprint uses ISO session dates from
[exchange-calendars 4.11.3](https://pypi.org/project/exchange-calendars/4.11.3/) (XNYS).
The VIX fingerprint uses the same dates plus Nov 26: both Cboe and Yahoo
listed that close, and Cboe [published](https://www.cboe.com/about/hours/us-options/)
a shortened global options session despite regular trading being closed.

The Nov 30 cloud run produced non-missing values for all six fields on all
28 decisions. Replaying the archived data reproduced the report byte-for-byte.

Not tested: after-cost returns, drawdown or risk of ruin. Before use in the paper
desk, compare the original signals against one added family at a time on a new
holdout (same execution costs, starting exposure and benchmark). Historical
L2, mark/oracle snapshots, vintage macro releases and filing-time fundamentals
are not represented in this panel; do not backfill them from current snapshots.
