# Independent profitability check: Binance historical replay

**Not a capital-deployment pass.** Fully funded BTC and ETH carry earned positive
net P&L in the tested year, but neither beat the cash reference even before
trading costs. SOL lost money after costs. The directional controls do not
establish repeatable profitability.

## What was tested

Fixed window: **2025-11-01 00:00 through 2026-11-01 00:00 UTC (end exclusive)**.
This is the available 12-month subset of the program's phase B, after its
2025-11-01 tuning cutoff. It is an independently sourced and modeled replay,
**not a new untouched holdout**: the program had already seen this era when
selecting its always-on candidate. Binance's archive did not yet have the
November 2026 monthly funding file, and Binance's public futures REST endpoint
responded HTTP 451 from the test runner. No later tape was substituted.

### L-family: always long spot, short linear perpetual

Quote returns below are on **committed capital**, not on one leg's notional.
Base charged **14 / 9 bps** per side on spot / perp (10 / 5 bps taker fee
plus 4 bps slippage on each); stress charged **25 / 20 bps**, including
adverse execution. Both cases charged entry **and** exit against each leg's
traded value. These are scenarios, not account quotes or measured fills.

| Market | Funding before costs | Basis P&L | Base net | Stress net | Base max drawdown¹ | Base excess vs cash |
|---|---:|---:|---:|---:|---:|---:|
| BTCUSDT | +1.264% | +0.004% | **+1.07%** | +0.88% | −0.15% | −2.83 pp |
| ETHUSDT | +0.884% | −0.006% | **+0.70%** | +0.52% | −0.17% | −3.20 pp |
| SOLUSDT | +0.025% | +0.003% | **−0.15%** | −0.31% | −0.46% | −4.05 pp |

¹ Combined 4h mark path with modeled trading costs, starting from inception
capital. This understates some intrabar and single-leg risks; it is not a
liquidation or live drawdown estimate.

The [FRED 3-month US Treasury reference (DGS3MO)](https://fred.stlouisfed.org/series/DGS3MO)
was **+3.90%** using a daily accrual proxy at the prior available yield.
It is a USD opportunity-cost reference, not an executable bill total-return
series or an assertion of USD/USDT risk equivalence. Base carry was positive
in only three of four quarters for BTC and ETH. Paired 28-day circular-block
bootstrap intervals (5,000 draws; 95%, descriptive, in percentage points)
for base carry minus cash were BTC **[−3.42, −2.29]**, ETH **[−3.71, −2.74]**,
and SOL **[−4.67, −3.49]**. Using 14-day blocks did not change the sign.
Midnight funding belongs to the new UTC day; basis P&L goes to the interval
that ended at midnight. Bootstrap draws keep the observed round-trip cost fixed.
This cannot quantify rare losses or future regimes.

The independent book opens one base unit on each leg at the first bar open,
uses separate 1x perp collateral, does not rebalance, and closes both legs at
the final pre-cutoff close. Funding is signed rate × base units × the venue's
scheduled mark-open proxy, excluding the entry and exit settlements. All three
tapes contained 1,095 eight-hour events (including the excluded entry event).
Recorded settlement timestamps differed from the nominal grid by up to 26 ms;
the independent book uses the scheduled marks rather than pushing a late event
to the next 4h bar. Legging/latency, market depth and capacity, collateral and
margin operations, exchange failure, stablecoin risk and taxes are not modeled.

### Directional controls and existing ledger

Two fixed default BTC controls used the fork's Nautilus kernel and rails on
[the baseline commit](https://github.com/Dawe583/HedgeFund/commit/577d1c21f997ff8f344efa260665cb03e7270bf5):
4h signals, 1h execution, signed funding, and bar-dependent slippage.
Base used 5 bps fee plus the 2 bps slippage floor; stress used 7.5 plus 6 bps.
The fixed final 12h switched signals to flat to close any residual position
before the cutoff. The engine's published return curve is realized-only;
the table does not treat it as a mark-to-market risk measure.

| Control | Base net (closed trades) | Stress net (closed trades) | Interpretation |
|---|---:|---:|---|
| ScalpTrend | −1.47% (22) | −1.88% (21) | Four protective exits shared a bar with settlement in each run; funding attribution is not certifiable. |
| TrendMomentum | +6.75% (1) | +6.69% (1) | One position closed at the test cutoff; no basis for repeatability. |

BTC spot buy-and-hold fell 29.22% before costs over the same sample; one short
in a falling market is not robust directional evidence.

The [retained search ledger at the baseline](https://github.com/Dawe583/HedgeFund/blob/577d1c21f997ff8f344efa260665cb03e7270bf5/backend/data/ledger_snapshot.json)
records **0/42** phase-B passes outside L-carry and **8/15** among L-carry
configurations. These are rows, not independent experiments. The latter,
including BTC always-on row 714 (+3.78% per leg notional), predate the
identified L-family settlement timing defect. Their metric, cost basis, window
and capital denominator are different from this replay. This check does not
re-certify those rows or test a repaired engine; it leaves the ledger,
production strategies and admission gates unchanged.
The [corrected-engine ledger](corrected-l-carry-2026-11-29.md) is a separate
remeasurement, not an input to these controls.

## Reproduce

From `backend/`, with the repository's locked dependencies:

```sh
uv run --locked python -m scripts.independent_profitability
uv run --locked pytest -q tests_trading/test_independent_profitability.py
```

The replay uses [Binance Public Data](https://github.com/binance/binance-public-data)
spot and USD-M klines, USD-M funding rates and mark-price klines, with exchange
SHA-256 verification. The 2026-06-29 mark-price bars missing from the monthly
files were recovered from Binance's checksummed daily files; no bars were
interpolated. It fails on missing settlement/candle coverage. JSON includes
cost decomposition, both intervals and fingerprints:

| Input | SHA-256 |
|---|---|
| Sorted mapping of 159 Binance archive paths to verified digests | `c35fa2b0d6e6cad7ca5fbc46904aa253ac2e52245b1dba6ee4bd9eec9c2e03d0` |
| FRED CSV | `f2097b6fcf904728507eb0c7bc3bec3b980a9756e15e6907de46be21c0b8d67e` |

## Next evidence needed

Start a prospective, frozen BTC-carry paper comparison after the engine fix:
log both legs, actual fee tier and spread, funding, collateral and cash yield.
Measure realized excess return on all capital reserved and margin headroom
across regimes. A positive transfer by itself is not evidence to use leverage,
retune the strategy on the reported window, or deploy it live.
