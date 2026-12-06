# Open-source tools for the HedgeFund engine

Keep Nautilus as the execution authority and SQLite as the append-only
research ledger. Prioritize reliable measurements over more strategies or
another execution stack. These are recommendations, not measured speed or
performance improvements.

The [HftBacktest fill comparison](l2-fill-comparison.md) now compares both
simulators on recorded L2 events; it does not test latency.

| Priority | Tool and provenance | Fit and acceptance test |
|---|---|---|
| Integrated | [Statsmodels](https://github.com/statsmodels/statsmodels) (BSD), inspired by [ML4T Diagnostic](https://github.com/ml4t/diagnostic) (MIT) | Repair significance in the existing alpha screen without importing another factor stack. The test suite checks overlapping and missing bars and family-wide correction. |
| Integrated: selection | [ARCH](https://github.com/bashtage/arch) (NCSA), Kevin Sheppard | [SPA reports](arch-strategy-comparison.md) compare synchronized net strategy returns against an explicit benchmark. Check rejection rates on correlated nulls before treating it as a gate. |
| Integrated: spot prototype | [skfolio](https://skfolio.org/) (BSD) and [pysystemtrade](https://github.com/pst-group/pysystemtrade) (GPLv3), Rob Carver's independent system | A costed, shared-cash spot benchmark compares capped minimum variance with equal weight and inverse volatility. Perp positions, funding, execution replay and aggregate deployment limits remain out of scope. Use Carver's risk design as a reference; do not vendor GPL code into the MIT repo or replace Nautilus. |
| Integrated: recorded fills | [HftBacktest](https://github.com/nkaz001/hftbacktest) (MIT) | An independent L2 replay compares fills with Nautilus on the same recorded depth and trades. The benchmark does not validate exchange latency or real queue position. |
| Measured: data | [DuckDB + Parquet](https://duckdb.org/docs/stable/data/parquet/overview) (MIT for DuckDB); [Man Group ArcticDB](https://github.com/man-group/ArcticDB) | [Candle-storage benchmark](candle-storage-comparison.md): Parquet sped up broad summaries, not the narrow replay tested. Keep SQLite for indexed replay and the transactional ledger. ArcticDB is a versioned-storage design reference; current releases use [BSL terms](https://github.com/man-group/ArcticDB/blob/master/LICENSE.txt). |
| Integrated: factor diagnostics | [Alphalens Reloaded](https://github.com/stefan-jansen/alphalens-reloaded) (Apache 2.0), maintained fork of Quantopian's Alphalens | [Factor quantiles](factor-quantiles.md) show next-open gross returns and changes in bucket membership for declared scores. Keep Statsmodels IC and multiple-testing inference separate. |
| Rejected: data platform | [OpenBB](https://github.com/openbq-org/OpenBB) (Apache 2.0) | The [measured M1 experiment](openbb-evaluation-2026-11-26.md) found no coverage gain over yfinance for the concrete universe, no free UCITS composition coverage, dividend-currency loss, broken/narrow free fallbacks, and a disproportionate dependency cost. Re-test only for a concrete macro/fundamentals reader. |
| Rejected: research framework | Microsoft [qlib](https://github.com/microsoft/qlib) (MIT) | [External repository evaluation](external-quant-repo-evaluation-2026-12-06.md): useful benchmark concepts, but the framework's 191-package/1096 MiB install, qlib-specific daily data plane, non-authoritative execution model, and lack of perpetual funding/margin semantics do not fit the HedgeFund contract. |
| Rejected: LLM stock product | [daily_stock_analysis](https://github.com/ZhuLinsen/daily_stock_analysis) (MIT) | [External repository evaluation](external-quant-repo-evaluation-2026-12-06.md): a broad long-only daily equity LLM-reporting product, not an execution or validation engine; adopt only small local evidence-contract ideas if a proven hole appears. |
| Not now | Two Sigma's [Flint](https://github.com/twosigma/flint) (Apache 2.0) | Flint targets distributed Spark, which this single-host workload does not need today. |

## Run the revised alpha screen

From `backend/`, with an existing research database:

```sh
uv run --locked python -m trading.alpha_bench \
  --db sqlite:////absolute/path/to/research.db \
  --symbols BTCUSDT,ETHUSDT,SOLUSDT,BNBUSDT,XRPUSDT,DOGEUSDT \
  --timeframe 4h --horizon 6 --venue binance-usdm > alpha-bench.json
```

To use this specific artifact in a researcher-agent run, pass
`--alpha-bench alpha-bench.json` to `python -m trading.researcher_agent`.

Declare the universe, sample and factor family before looking at results.
The command requires one explicit venue and rejects an incomplete declared
universe. It runs the full vendored zoo for one universe and horizon. Both
factor inputs and forward-return endpoints use only candles whose scheduled
close is strictly before the fixed phase-B split. Yahoo daily bars for
SPY, QQQ, IWM, DIA, GLD and SLV are US session-date labels and retain the
last session before the split. The researcher agent skips
legacy alpha-bench artifacts without those phase-A bounds; rerun the command
to replace them. The bench refuses a continuous spot/perp tape if a bar is missing across all
symbols, rather than compressing time. Equity tapes are measured in
observed sessions, and per-symbol forward fill is unchanged. The Python API can
screen a declared subset, but the correction then applies only to that
subset, not to any prior search or other universes or horizons.

- Compute per-bar Spearman IC on at least four jointly observed assets.
- Estimate two-sided zero-mean IC p-values with [Newey–West HAC](https://www.statsmodels.org/stable/generated/statsmodels.regression.linear_model.RegressionResults.get_robustcov_results.html).
  Lags cover at least the overlapping forward return window; missing ICs
  contribute no residual but keep their position in bar time.
- Apply [Holm](https://www.statsmodels.org/stable/generated/statsmodels.stats.multitest.multipletests.html)
  across the declared family, counting untestable factors as non-rejections.
  Shortlist only at adjusted p ≤ 0.05, absolute mean IC > 0.02, and at
  least 55% of periods with the corresponding IC sign.

The output records the methodology, tape (venues, symbols, timeframe
and first/last bar), horizon, family size and (when testable) HAC lags
and raw/adjusted p-values. HAC is asymptotic; the
sample floor is not a power calculation. An IC shortlist is not
out-of-sample confirmation, evidence of net profitability, or a
promotion. The [historical bench](alpha-bench-2026-11-26.md) and its
ledger results retain their original methodology and have not been rerun.

## Run the spot allocation benchmark

From `backend/`, on a frozen research SQLite database with complete Binance
**spot** daily candles for every declared USDT symbol:

```sh
uv run --locked --group research python -m trading.allocation_bench \
  --db /absolute/path/to/research.db --symbols BTCUSDT,ETHUSDT,SOLUSDT \
  --start 2024-01-01 --end 2025-10-31 --train-bars 90 --rebalance-bars 7 \
  --max-weight 0.50 --cost-bps 12 --initial-cash 10000 --max-participation 0.001
```

Declare the universe, dates, and settings before inspecting the results. All
dates, including the last mark, are strictly before the phase-B split. The
rolling fit uses open-to-open returns ending at the **previous** day's open.
Each model rebalances on the same schedule from its own shared cash balance:
equal weight, capped inverse volatility, and capped minimum variance using
skfolio with Ledoit–Wolf covariance. The cap applies to target weights; actual
weights can drift or miss target when trading capacity binds.

The simulation charges the declared one-way fee/slippage proxy on purchases
and sales, including entry. It scales the whole rebalance down when any
order exceeds its limit: a fraction of **prior-day** base volume times the
prior close. This is a capacity proxy, not executable depth at the open.
Unspent cash earns no interest, spot has no funding, fills are fractional at
the modeled open, and the final portfolio is marked without liquidation.
Report output includes input fingerprints, daily equity, post-cost NAV, cash,
position units, turnover and cost. The database is opened read-only; the
command does not write the ledger, consume the phase-B holdout, or run Nautilus.
It is not evidence of achievable fills, historical profitability, or permission
to change paper or live portfolios.
