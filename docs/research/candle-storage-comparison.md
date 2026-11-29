# Candle storage benchmark: SQLite vs DuckDB/Parquet

Keep SQLite as the ledger and the default replay source. A scratch Parquet
snapshot can help repeated scans across symbols; this run does not justify
a replay or storage migration.

From the repo root, on a frozen research SQLite database:

```sh
uv run --script scripts/benchmark_candle_storage.py \
  --db /absolute/path/to/research.db --venue binance --timeframe 1m \
  --symbol BTCUSDT --start 2024-01-01 --end 2024-04-01
```

The bounds are UTC dates, inclusive start and exclusive end. The script
opens a read-only transaction, exports the selected venue and timeframe into
Zstandard Parquet partitioned by candle month, and compares every ordered
OHLCV row and instrument label before it records any timing. The temporary
files are deleted; production storage and dependencies are unchanged.

The measured input was **393,120** Binance Public Data spot minute candles
for BTCUSDT, ETHUSDT, and SOLUSDT in January–March 2024. All nine monthly
archives matched their published SHA-256 checksums. The source used the same
candle indexes as the research database. DuckDB 1.4.4 used one thread;
each query was warmed, and then timed seven times, alternating engines
and including Python result fetches.

| Workload | SQLite 3.54.1 | DuckDB/Parquet |
|---|---:|---:|
| All-symbol OHLC bounds, coverage, and counts | 211 ms | 29 ms |
| Last seven days of BTCUSDT OHLCV | 10 ms | 15 ms |

SQLite used `ix_candles_open_time` with a temporary B-tree for the
broad `GROUP BY`. The narrow replay used
`ix_candles_sym_tf_venue_time` for the symbol and time range without
a sort. The script includes both plans in its JSON output; these
timings compare the chosen query plans, not just the storage formats.

Export took 1.77 s and produced three files totaling 6.06 MB. The input
row fingerprint was
`270e84b6829cd2e32941db1b3ecabb92b34c69633ab038117ac5e3710bf53b42`.
These are one cloud VM's warm medians, not Pi results, cold-start results,
or end-to-end replay speed. This compares already-recorded candles;
it measures neither tick storage nor queue/fill fidelity.

Run focused tests with:

```sh
uv run --python 3.12 --with duckdb==1.4.4 python -m unittest scripts.test_benchmark_candle_storage
```
