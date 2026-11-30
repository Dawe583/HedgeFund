# Hyperliquid multi-source feature panel

First research-only slice: collect one row per day at **04:00 UTC** for
`xyz:SP500` from Nov 1 through Nov 28, 2026. This is a data-quality test on
a previously studied window, not a strategy replay or fresh return evidence.
No roster, sizing, signals or execution policies change.

| Input | Feature | Timing and quality |
| --- | --- | --- |
| Hyperliquid closed 4h candles | 24h realized volatility, active-bar count, 7-day volume z-score | Absolute log returns are squared and summed, then square-rooted. Volatility is missing unless all seven closes needed for six returns have positive volume. Volume is standardized against the preceding 42 bars only; zero variance yields missing. |
| Hyperliquid hourly funding | Sum of 24 settled rates in bps | Venue features are available one minute after their 4h bin ends in this model. The public venue tape must include all bar and settlement timestamps. |
| Yahoo Finance S&P 500 price index | Trailing five-session return | Prior US date or earlier only. Require complete source dates against the frozen XNYS calendar. |
| Yahoo Finance VIX | Latest session close | Same prior-date and calendar policy, evaluated independently from the price index. |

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
uv run --locked python -m scripts.hyperliquid_feature_panel > feature-panel.json
```

The JSON includes each source fingerprint, per-feature coverage and
timestamped values. Calendar fingerprint: ordered ISO session dates for
Oct 2–Nov 28 from [exchange-calendars 4.11.3](https://pypi.org/project/exchange-calendars/4.11.3/)
(`XNYS`). Data: [Hyperliquid public info API](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/info-endpoint),
[S&P 500 price index](https://finance.yahoo.com/quote/%5EGSPC/history/) and
[VIX](https://finance.yahoo.com/quote/%5EVIX/history/). A later strategy
test must compare this feature set to a no-feature baseline after costs
on new data before it affects the paper desk.
