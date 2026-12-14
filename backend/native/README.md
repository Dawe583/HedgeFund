# Optional Rust accelerator

The first-party Rust module accelerates the ATR-band training labels used by
the legacy ML pipeline. It does not change NautilusTrader, fills, risk rails,
or the model target. If the module is absent, Python still computes the labels.

Build and test from `backend/` with CPython 3.12 and a Rust toolchain:

```sh
uv sync --locked --dev --group research
uvx --from maturin==1.9.6 maturin build --release --locked \
  --manifest-path native/Cargo.toml --interpreter .venv/bin/python
uv pip install --python .venv/bin/python --no-deps native/target/wheels/*.whl
.venv/bin/python -c 'from hedgefund_native import barrier_labels'
.venv/bin/python -m pytest -q tests_trading/test_features.py tests_trading/test_hardening.py
```

Use the environment's Python directly (or `uv run --no-sync`) after installation;
an exact `uv sync` can remove the wheel. Nothing is published or required by the
default app install.

On 6,576 archived Binance BTCUSDT USD-M 4h candles (Nov 2023–Oct 2026),
`make_labels` at the default horizon took 95.0 ms in Python and 2.0 ms in Rust,
including ATR computation. A NumPy sliding-window prototype took 2.3 ms.
Dataset preparation and four-fold legacy training took 176.4 ms without the
wheel and 85.7 ms with it (median per call with one BLAS thread, same input).
The label series matched exactly at horizons 6, 24, 96, and 300. This measures
offline training speed, not strategy returns or execution latency.

## Raspberry Pi 4 feature benchmark

The NautilusTrader kernel already uses Rust. Keep the shared Python/NumPy
feature path unless profiling identifies a kernel worth moving into the
optional extension. A native change must match the same historical and live
inputs, including warm-up and missing-value behavior.

On the Pi, rebuilding the feature frame over 1,500 actual closed hourly
Hyperliquid candles per market took the following median wall times over
seven calls per implementation, with one OpenBLAS thread:

| Market | Scalar rolling Hurst | Batched NumPy Hurst |
| --- | ---: | ---: |
| `xyz:GOLD` | 509 ms | 370 ms |
| `xyz:SILVER` | 512 ms | 323 ms |
| `xyz:XYZ100` | 512 ms | 329 ms |

All feature columns matched exactly on the three measured frames. This
measures feature computation, not network, order execution, or profitability.

## Signed-flow replay benchmark

`scripts/benchmark_native_flow.py` measures only the hourly aggregation kernel.
`scripts/benchmark_shadow_replay.py` measures the pipeline around it: JSON
parsing, venue-print validation/deduplication, Decimal aggregation, integer
tick conversion and the native aggregation call across the Python boundary.
The end-to-end harness uses the production `trading.shadow_tape` validation
and aggregation stages, proves buyer/seller integer-tick parity, records machine
and wheel metadata, and can read a captured SQLite tape read-only:

```sh
.venv/bin/python ../scripts/benchmark_shadow_replay.py --events 50000 --hours 24 --repeat 7
.venv/bin/python ../scripts/benchmark_shadow_replay.py \
  --sqlite /path/to/shadow.sqlite --symbol xyz:GOLD \
  --start-ms START --end-ms END --json-out result.json
```

The native-assisted number is an upper-bound candidate, not a production
replacement: forensic IDs, issues, persistence, frame construction, signals,
risk and policy remain in Python. If even that upper-bound pipeline is less
than 20% faster, the signed-flow native cutover fails the roadmap release gate.

The first matched CI measurement is recorded in
`../../docs/research/native-shadow-replay-profile-2026-12-14.md`: the candidate was
5.7% slower on x86-64 and 8.3% slower on aarch64 because validation,
parsing and tick conversion dominate the tiny aggregation kernel. The current
signed-flow port is therefore rejected; Python remains the implementation.
