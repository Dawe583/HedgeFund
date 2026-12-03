# ScaleDown forecaster tuning

The `agent_predictions` table is empty in this checkout, so this harness uses
real BTCUSDT 4h candles from `backend/data/research.db` and realized 4-bar
direction as the baseline label. It is a proxy for the forecaster's direction
decision, not the frontier model's own label.

## Run

```bash
cd HedgeFund
uv run python scaledown-eval/build_samples.py
SCALEDOWN_API_KEY=... uv run python scaledown-eval/eval.py
```

## Results

| prompt | accuracy | macro-F1 | note |
|---|---|---|---|
| v1 (0.5% threshold rubrics) | 0.475 | 0.434 | flat-biased, best of the two |
| v2 (momentum rubrics) | 0.300 | 0.263 | collapsed to down, worse |

## Conclusion

`sd_classify` on this feature set does not beat a weak baseline for 3-class
direction. Do **not** enable `SCALEDOWN_FORECAST=1` for live trading on this
evidence. The integration stays available, but the frontier model remains the
direction source until a larger labeled set and better features are available.

`results_v1.json` and `results_v2.json` keep the raw runs.

## Engine backtest

`backtest_engines.py` compares the deterministic forecaster heuristic with
`sd_classify` on both engines, 20 samples each, and writes both rows into
`agent_predictions` in the scratch DB `/tmp/hedgefund-scaledown-test.db`.

| engine | timeframe | heuristic accuracy | ScaleDown accuracy |
|---|---|---|---|
| HFT | 1h | 0.40 | 0.35 |
| SCALP | 4h | 0.40 | 0.35 |

Both predictions are flat-biased and `sd_classify` is slightly worse than the
heuristic on this sample. Do **not** enable `SCALEDOWN_FORECAST=1` for live
trading on this evidence. `engine_backtest.json` keeps the raw run.
