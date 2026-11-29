# Phase-A strategy comparison with ARCH

The optional [ARCH SPA](https://bashtage.github.io/arch/multiple-comparison/multiple-comparison_examples.html) report asks whether any strategy in a single declared grid has higher expected net P&L per bar than a fixed benchmark. It accounts for comparing multiple candidates and uses the same sampled time blocks across candidates to preserve their dependence. It neither selects an individual winner nor changes any validation verdict, ledger write, or requirement for phase B.

From `backend/`, on a frozen copy of the research database:

```sh
uv run --locked python -m trading.sweep --family F1 --phase A \
  --symbols BTCUSDT --venue binance-usdm --db sqlite:////absolute/path/to/research.db \
  --spa-benchmark cash --spa-block-size 42 --spa-out f1-btc-spa.json
```

Choose the benchmark, symbol, venue and block length **before** looking at the results. `cash` assumes zero return; alternatively, name a candidate in the same grid to use its net results as the benchmark. The block size is in bars (42 four-hour bars span seven days), not a universal default. There must be at least ten expected blocks and two alternatives. The command tests the full declared grid on a symbol and venue compatible with every candidate, not a survivor subset. It refuses phase B, composite strategies, missing or misaligned bars, untestable runs and incompatible execution data rather than dropping them. If SPA cannot run, all sweep ledger writes still stand.

The input is the kernel's realized equity change on each bar divided by starting capital, including the first bar from opening capital. Loss is the negative of that value. Equity includes the costs and funding booked by the kernel; it is not mark-to-market or risk-adjusted, and it does not value exposure still open at the end. Coarse execution, when used throughout, is identified in the report. The JSON links each result to its ledger ID and records the window, costs, execution mode, and bootstrap settings.

Read `p_values.consistent` as the main family-level result; the lower and upper alternatives show sensitivity to recentering. The seeded stationary bootstrap uses 1,000 replications, counts draws that tie or exceed the observed statistic, and applies a plus-one correction for finite simulation. If no candidate has a positive observed mean advantage, the report records no evidence of superiority (p-values of 1), including an all-flat grid. Inference assumes reasonably stationary relative P&L and enough informative observations; sparse exits or regime shifts can make the p-values unreliable. The result does not adjust for trying different benchmarks, block sizes, tapes or families after inspecting results.
