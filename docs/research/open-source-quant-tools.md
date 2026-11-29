# Open-source tools for the HedgeFund engine

Keep Nautilus as the execution authority and SQLite as the append-only
research ledger. Prioritize reliable measurements over more strategies or
another execution stack. These are recommendations, not measured speed or
performance improvements.

| Priority | Tool and provenance | Fit and acceptance test |
|---|---|---|
| Integrated | [Statsmodels](https://github.com/statsmodels/statsmodels) (BSD), inspired by [ML4T Diagnostic](https://github.com/ml4t/diagnostic) (MIT) | Repair significance in the existing alpha screen without importing another factor stack. The test suite checks overlapping and missing bars and family-wide correction. |
| Next: selection | [ARCH](https://github.com/bashtage/arch) (NCSA), Kevin Sheppard | Use [SPA/StepM](https://arch.readthedocs.io/en/stable/multiple-comparison/multiple-comparison_examples.html) for a predeclared family of synchronized, net strategy returns against one explicit benchmark. Export the full comparable return matrix first; ledger summary rows alone cannot supply it. Check rejection rates on correlated nulls before treating it as a gate. |
| Next: portfolio | [skfolio](https://skfolio.org/) (BSD) and [pysystemtrade](https://github.com/pst-group/pysystemtrade) (GPLv3), Rob Carver's independent system | Test constrained allocation versus equal-weight and inverse-volatility baselines in one shared book, after fees, funding, turnover, and liquidity. Use Carver's risk design as a reference; do not vendor GPL code into the MIT repo or replace Nautilus. |
| Next: execution | [HftBacktest](https://github.com/nkaz001/hftbacktest) (MIT) | An independent L2/tick replay oracle for queue position and latency. Compare fills, not strategy returns, against Nautilus on identical recorded events. An OHLC tape cannot validate either queue model. |
| Measured: data | [DuckDB + Parquet](https://duckdb.org/docs/stable/data/parquet/overview) (MIT for DuckDB); [Man Group ArcticDB](https://github.com/man-group/ArcticDB) | [Candle-storage benchmark](candle-storage-comparison.md): Parquet sped up broad summaries, not the narrow replay tested. Keep SQLite for indexed replay and the transactional ledger. ArcticDB is a versioned-storage design reference; current releases use [BSL terms](https://github.com/man-group/ArcticDB/blob/master/LICENSE.txt). |
| Not now | Two Sigma's [Flint](https://github.com/twosigma/flint) (Apache 2.0); Quantopian's [Alphalens](https://github.com/quantopian/alphalens) (Apache 2.0) | Flint targets distributed Spark, which this single-host workload does not need today. Alphalens is a factor-report design reference; its core IC workflow already exists here. |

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
universe. It runs the full vendored zoo for one universe and horizon. The
bench refuses a continuous spot/perp tape if a bar is missing across all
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
