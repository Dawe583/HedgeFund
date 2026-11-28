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