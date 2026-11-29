# /// script
# requires-python = ">=3.12"
# dependencies = ["duckdb==1.4.4"]
# ///
"""Compare indexed SQLite and partitioned Parquet on the same research candles."""

import argparse
import csv
import hashlib
import json
import sqlite3
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter

import duckdb

COLUMNS = 'symbol, instrument_type, open_time, "open", high, low, "close", volume'
ORDER = "ORDER BY symbol, open_time"
TYPES = {
    "symbol": "VARCHAR", "instrument_type": "VARCHAR", "open_time": "VARCHAR",
    **dict.fromkeys(("open", "high", "low", "close", "volume"), "DOUBLE"),
}


def _compare_rows(sqlite, parquet):
    count = 0
    digest = hashlib.sha256()
    while True:
        old = sqlite.fetchmany(8192)
        new = parquet.fetchmany(8192)
        if old != new:
            raise ValueError(f"Parquet round-trip differs from SQLite in batch after row {count}")
        if not old:
            if not count:
                raise ValueError("no source candles in the declared scope")
            return count, digest.hexdigest()
        for row in old:
            digest.update(json.dumps(row, separators=(",", ":"), allow_nan=False).encode() + b"\n")
        count += len(old)


def _timings(old, new, repeats):
    expected = old()
    if not expected or expected != new():
        raise ValueError("benchmark query returned empty or different results")
    timings = {"sqlite": [], "duckdb_parquet": []}
    readers = [("sqlite", old), ("duckdb_parquet", new)]
    for i in range(repeats):
        for key, read in (readers if i % 2 == 0 else reversed(readers)):
            started = perf_counter()
            read()
            timings[key].append((perf_counter() - started) * 1_000)
    return {key: median(samples) for key, samples in timings.items()}


def benchmark(db: Path, venue: str, timeframe: str, start: date, end: date, symbol: str, repeats: int) -> dict:
    if start >= end or repeats < 1:
        raise ValueError("require start < end and at least one repeat")
    a, b = start.isoformat(), end.isoformat()
    first_month, last_month = a[:7], (end - timedelta(days=1)).isoformat()[:7]
    narrow = max(start, end - timedelta(days=7)).isoformat()
    old_from = "FROM candles WHERE venue = ? AND timeframe = ? AND open_time >= ? AND open_time < ?"
    new_from = ("FROM read_parquet(?, hive_partitioning = true, hive_types_autocast = false) "
                "WHERE month BETWEEN ? AND ? AND open_time >= ? AND open_time < ?")
    old_params = [venue, timeframe, a, b]
    with (
        TemporaryDirectory(prefix="hedgefund-candle-bench-") as tmp,
        closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)) as source,
        duckdb.connect(config={"threads": "1", "autoload_known_extensions": "false"}) as duck,
    ):
        scratch = Path(tmp)
        raw = scratch / "source.csv"
        partition = scratch / "partitioned"
        source.execute("BEGIN")
        started = perf_counter()
        with raw.open("w", newline="", encoding="utf-8") as stream:
            csv.writer(stream).writerows(source.execute(f"SELECT {COLUMNS} {old_from} {ORDER}", old_params))
        if not raw.stat().st_size:
            raise ValueError("no source candles in the declared scope")
        duck.execute(
            "COPY (SELECT *, substr(open_time, 1, 7) AS month "
            "FROM read_csv($raw, auto_detect = false, header = false, columns = $types, "
            "force_not_null = ['instrument_type']) ORDER BY symbol, open_time) "
            "TO $target (FORMAT PARQUET, COMPRESSION ZSTD, PARTITION_BY (month))",
            {"raw": str(raw), "types": TYPES, "target": str(partition)},
        )
        export_seconds = perf_counter() - started
        glob = str(partition / "*" / "*.parquet")
        new_params = [glob, first_month, last_month, a, b]
        count, digest = _compare_rows(
            source.execute(f"SELECT {COLUMNS} {old_from} {ORDER}", old_params),
            duck.execute(f"SELECT {COLUMNS} {new_from} {ORDER}", new_params),
        )
        aggregate = "SELECT symbol, count(*), min(open_time), max(open_time), min(low), max(high)"
        summary = "GROUP BY symbol ORDER BY symbol"
        broad_old = f"{aggregate} {old_from} {summary}"
        broad = _timings(
            lambda: source.execute(broad_old, old_params).fetchall(),
            lambda: duck.execute(f"{aggregate} {new_from} {summary}", new_params).fetchall(),
            repeats,
        )
        narrow_old = f"SELECT {COLUMNS} {old_from} AND symbol = ? {ORDER}"
        narrow_params = [venue, timeframe, narrow, b, symbol]
        narrow_new = f"SELECT {COLUMNS} {new_from} AND symbol = ? {ORDER}"
        replay = _timings(
            lambda: source.execute(narrow_old, narrow_params).fetchall(),
            lambda: duck.execute(narrow_new, [glob, narrow[:7], last_month, narrow, b, symbol]).fetchall(),
            repeats,
        )
        plans = {
            name: [row[3] for row in source.execute(f"EXPLAIN QUERY PLAN {query}", params)]
            for name, query, params in (
                ("broad_summary", broad_old, old_params), ("narrow_replay", narrow_old, narrow_params),
            )
        }
        files = list(partition.rglob("*.parquet"))
        return {
            "venue": venue, "timeframe": timeframe, "start_inclusive": a, "end_exclusive": b,
            "replay_symbol": symbol, "replay_start_inclusive": narrow, "repeats": repeats, "rows": count,
            "rows_sha256": digest, "parquet_files": len(files), "parquet_bytes": sum(p.stat().st_size for p in files),
            "export_seconds": export_seconds, "duckdb_version": duckdb.__version__,
            "sqlite_version": sqlite3.sqlite_version, "warm_median_ms": {"broad_summary": broad, "narrow_replay": replay},
            "sqlite_query_plan": plans,
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True, help="read-only research SQLite source")
    for key in ("venue", "timeframe", "symbol"):
        parser.add_argument(f"--{key}", required=True)
    for key in ("start", "end"):
        parser.add_argument(f"--{key}", type=date.fromisoformat, required=True)
    parser.add_argument("--repeats", type=int, default=7)
    try:
        print(json.dumps(benchmark(**vars(parser.parse_args())), indent=2, allow_nan=False))
    except (OSError, ValueError, sqlite3.Error, duckdb.Error) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
