# Trading research and execution: quantitative audit

Scope: every declared research family, the four production-catalog
strategies, and the paper control. This is an evidence audit, not a
new sweep. Source: local append-only `search_ledger` through row 608 and
current research, basket, and kernel code. Historical verdicts were not
rewritten. **No strategy has a confirmed phase-B pass.** An in-sample
pass is not authorization to trade.

| Family | Phase A (pass / reject / error) | Phase B (pass / reject) | Interpretation |
|---|---:|---:|---|
| F1 Trend | 0 / 119 / 0 | — | Explored; historical venue/cost model caveats |
| F2 Funding carry | 0 / 16 / 0 | — | Void as economic evidence: perp funding on spot candles; G is the replacement |
| F3 Cross-sectional basket | 0 / 12 / 0 | — | Historical independent-sleeve screen, not portfolio risk |
| F4 Volatility breakout | 0 / 16 / 0 | — | No candidate cleared the screen |
| F5 Mean reversion | 0 / 96 / 0 | — | No candidate cleared the screen |
| F6 Catalog control | 0 / 4 / 0 | — | Ported defaults rejected; separate from the random-entry paper control |
| F7 Continuation | 6 / 138 / 0 | 0 / 8 | All six passes in voided `dev_z` era (IDs 242–261); no valid pass |
| F8 Regime continuation | 0 / 32 / 0 | 0 / 20 | No recorded confirmation; B counts alone do not establish power or ancestry |
| F9 ML forecast | 0 / 12 / 7 | 0 / 4 | Seven execution/data errors are not statistical rejections |
| F10 Alpha signals | 0 / 20 / 0 | — | No standalone candidate cleared the screen |
| F11 Alpha basket | 0 / 12 / 0 | 0 / 2 | No recorded confirmation; sleeves are not a shared portfolio |
| F12 Rolling ML | 0 / 8 / 0 | 0 / 8 | No recorded confirmation; retain feature/target embargo and venue caveats |
| F13 Alpha-augmented ML | — | — | Declared but not run; the program conditions it on an F12 result |
| G Perp funding carry | 0 / 16 / 0 | — | Corrected venue; all configurations rejected under the measured model |
| H Multiweek trend | 0 / 24 / 6 | — | No pass; historical grid versions and errors remain separate from evidence |
| J Fast daily trend | 1 / 17 / 0 | — | BTC row 604 passed A; unconfirmed, legacy funding and power model |
| K Fast-trend portfolio | 2 / 2 / 0 | — | Both passes failed the predeclared latest-window criterion |

Totals: 608 raw rows; 9 phase-A passes, 6 voided; 42 phase-B rows,
zero passes. A row is a trial, not a unique strategy or an independent
statistical observation. Several B rows were exploratory or inherited
from earlier methodology; zero recorded passes does not show that every
hypothesis had an adequately powered confirmation. The production
catalog is `ScalpTrend`, `HFTMomentum`, `BreakoutVol`, and `MeanRev` in
`trading/research.py:STRATEGIES`; no result above promotes one. `randomctl`
is an instrumentation control, not alpha; its lifecycle label does not
count as a research pass.

## Mathematical blockers and acceptance criteria

1. **Cash flows at event time.** `join_funding` only matches bar opens;
   for K each of BTC, ETH and SOL had 2,112 stored pre-split settlements,
   704 in the midnight minute, and 530 joined to daily candles. No funding
   history covers the early years of those price tapes. The kernel also
   uses entry price to compute funding notional. The correction must use
   actual settlement timestamps and mark-price notional, applying signed
   funding only to positions open at the settlement instant. Daily
   strategy signals need a finer execution/event stream where a stop
   and a settlement can occur in the same day. Acceptance: known event
   sequences for long and short positions, including coinciding entry or
   exit timestamps, and explicit coverage failures when history is absent.
2. **Uncertainty in the same units as the claim.** `min_detectable_sharpe`
   computes `2.487 / sqrt(n_trades)` in an independent-trade approximation;
   the research verdict compares it to an annualized Sharpe of bar returns.
   Those observation units are not interchangeable. Test power using the
   same return frequency and statistic as the verdict, preserving serial
   dependence; for baskets preserve cross-asset dependence as well. Report
   effective out-of-sample span, uncertainty and the number of trials.
   Calibrate false-positive rates and detection rates against specified
   null and alternative processes before trusting a label. Preserve OOS
   for row 604 until this and the funding instrument are addressed.
3. **Stress is not significance.** Synthetic bar blocks preserve some
   historical drift and dependence. A corrected exceedance estimate is
   not proof of a no-alpha null. Separate path stress (including joint
   resampling across symbols), a calibrated entry null and parameter
   selection correction. Independent slot simulations are insufficient
   for portfolio risk. Compare net returns and drawdowns to declared
   passive/risk-matched baselines under the same cost model.
4. **One book for deployment evidence.** Require one time-ordered execution
   trace with position quantity, mark, signed fees/funding, realized and
   unrealized P&L, and reconciled equity. Use simultaneous exposure,
   liquidity/rounding and aggregate drawdown limits on that book. Verify
   real mark/tick/lot conventions and stress fill delays and costs, then
   demonstrate backtest-to-paper parity and reconciliation under the
   random-entry control before considering any trading mandate.

Priority is funding/event correctness, then calibrated inference, then
one-shot OOS and a shared paper book if evidence warrants it. A faster
kernel cannot remove bias from any of these measurements.

## Instrument revision — funding-events-v1 / annualized bootstrap-v1

The audit findings above describe the historical rows. New backtests use
the venue's dated settlement, signed decimal rate, and settlement mark
(`quantity × mark × rate`, long debit and short credit for a positive
rate). The [Binance historical response](https://developers.binance.com/docs/derivatives/usds-margined-futures/market-data/rest-api/Get-Funding-Rate-History)
supplies all three. Settlement precedes a modeled fill at the same
timestamp. Trade P&L includes funding; the equity curve books it at the
first observed close at or after settlement, including when a position
is still open at the end, without booking it again at exit.

Historical research refuses to certify a perp window with missing data,
unverified cadence, or a bar containing both a settlement and a protective
exit of unknown intrabar time. The [pinned Nautilus engine](https://github.com/nautechsystems/nautilus_trader/blob/v1.231.0/nautilus_trader/backtest/engine.pyx)
simulates OHLC order flow; an OHLC timestamp cannot establish the real order
of those events. This revision does not implement finer execution data or
settlement ingestion for the live/paper desk.

The power estimate uses the same period returns, annualizer, and stationary
blocks as the Sharpe interval. It centers these returns for a fitted null,
then finds the annualized mean shift crossing the null critical value in
80% of draws. The threshold matches the upper-tail probability of the
reported interval (2.5% for a two-sided 95% interval). This is conditional
power under a stationary location-shift model, not calibrated across market
regimes or corrected for selection across strategies. Missing, too-short
or degenerate power estimates cannot decide phase B. A B result needs a
comparable current-model A pass; a rejection below resolution is
`untestable`. The legacy report is preserved; the report command no longer
reconstructs power or DSR from trade counts alone. No J/K evidence rows
were rerun or altered.

## Phase-A data backfill and diagnostic rerun

The Binance USD-M funding-rate API returns rates before 2023-10-31,
but its `markPrice` field is empty for those earlier settlements. The
first populated mark for BTCUSDT, ETHUSDT, and SOLUSDT is 2023-10-31
08:00 UTC. An additional 83 dated settlements with actual positive marks
were imported per symbol, giving 2,195 pre-split settlements each. No
missing marks were replaced with zeros or minute-candle estimates.
The imported funding still does not cover the earlier daily-price history.

Hourly Binance USD-M trade candles were backfilled only before the fixed
2025-11-01 split. The resulting pre-split series have no internal hourly
gaps: BTC 52,968 bars from 2019-10-17 00:00 UTC, ETH 51,977 from
2019-11-27 07:00 UTC, and SOL 44,969 from 2020-09-14 07:00 UTC, all
through 2025-10-31 23:00 UTC. The first daily bars for ETH and SOL start
seven hours before their first hourly bars. One-minute mark-price candles
are not proof of the exact mark at a millisecond-stamped settlement.

The fixed J and K phase-A grids were rerun with seed 42 and the current
funding-events-v1 engine; the original ledger rows remain intact. Rows
609–626 (18 J cells) and 627–630 (four K baskets) are all `untestable`:
settlement coverage is incomplete, and some protective exits share a
daily bar with a settlement. The hourly candles were **not** used for
execution: the engine still has a single signal/execution bar stream.
The rerun is a diagnostic, not a valid corrected phase-A screen or an
authorization to select candidates or enter phase B. Its statistics
are not complete-funding performance estimates.
## Amendment 2 — instrument revision funding-events-v1 + fine-exec-v1

Written before the revised phase-A rerun completed; the audit's own
acceptance criteria, applied to the instrument rather than the catalog.

**Certifiable measurement window.** Binance USD-M funding marks exist only
from 2023-10-31 08:00 UTC; 2023-10-31 00:00 UTC is the last unmarked
settlement in store. Every measurement on a funding-bearing tape now clips
to `CERTIFIABLE_FUNDING_START` = 2023-11-01 00:00 UTC
(`trading/research.py`): a window reaching back across the boundary cannot
be certified by any procedure, because the marks were never published.
The clip costs each strategy its in-window warm-up honestly and is a
data-availability boundary, never a result-dependent choice. Windows that
never cross the boundary pass through untouched and stand or fall on the
coverage certification as before.

**Fine execution stream.** The kernel now streams the hourly candle tape
(`exec_df`/`exec_timeframe`) alongside the coarse signal frame: protective
stops and take-profits fill intrabar at hourly resolution, funding settles
at fine-close cadence, and the settlement/exit ambiguity window shrinks
from one day to one hour. Entries, signal and timeout exits, rails marking
and the reported equity curve keep the coarse cadence exactly — those are
the cadences the live desk runs. Single-stream behavior is byte-identical
for every caller that passes no exec pair; the live desk is untouched.
`validate_core` and basket legs wire the pair automatically whenever the
store holds a covering tape, degrade to coarse with an explicit payload
note when it does not, and the entries-null control runs under the same
execution stream as its candidate. The synthetic-path tier regenerates
price action at the signal cadence only — no honest fine tape exists for
a path that never happened — so its exceedance compares a fine-measured
observation against a coarse-measured null, stated in the payload.

**What the revised measurement can certify.** On the clipped in-sample
window (2023-11-01 → 2025-10-31, 731 daily bars) with 2,192 settlement
events per symbol, a protective exit is ambiguous only when it fills in
the exact settlement hour. Smoke verification on the frozen J grid
(j-trend-L5-e0.5-x0.5, BTCUSDT, seed 42): fine mode engaged with zero
tape gaps, zero late reveals, zero ambiguous exits, funding coverage
complete, verdict computed rather than untestable.

**Budget accounting.** Rows 631+ are instrument-revision re-measurements
of previously declared, frozen grids — not new exploration. The ledger's
budget counter still increments per evaluation and will flag them; the
flag records the count honestly, and this amendment records why the
spend is re-measurement, not selection.
