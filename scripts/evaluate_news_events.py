#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# ///
"""Read-only first-seen ScaleDown event study against closed candles.

`scaledown_ops.db.events.created_at` is when the desk first saw an event, not
when the story was published. For each event with a ticker the study finds the
first candle on one venue whose open is strictly after that timestamp, then
measures close-to-close returns 1, 4, 12 and 24 hours later. It reports
coverage, overlapping event windows, an unconditional same-tape benchmark and
the benchmark's limits. It never writes, never trades and makes no alpha claim.

Run it against the live stores through ssh without copying them:

    ssh raspi 'cd ~/HedgeFund/backend && .venv/bin/python - \
      --events-db "$HOME/HedgeFund/backend/data/scaledown_ops.db" \
      --research-db "$HOME/HedgeFund/backend/data/research.db"' \
      < scripts/evaluate_news_events.py
"""

from __future__ import annotations

import argparse
import bisect
import datetime as dt
import json
import math
import sqlite3
import statistics
import sys
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_EVENTS_DB = ROOT / "backend" / "data" / "scaledown_ops.db"
DEFAULT_RESEARCH_DB = ROOT / "backend" / "data" / "research.db"
DEFAULT_VENUE = "binance-usdm"
TIMEFRAME = "1h"
HORIZONS = (1, 4, 12, 24)
BAR = dt.timedelta(hours=1)

PROMOTION = "none"
# What a round trip costs, as an ASSUMPTION rather than a reading: two taker
# sides at the venue's base 0.05%. Nothing is charged here — the returns stay
# gross close-to-close — but a horizon mean at or below this hurdle is inside
# the cost, which is the number 4B's "realistic costs" step needs and which the
# store cannot tell us.
COST_ROUND_TRIP = 0.001
DISCLAIMER = (
    "Descriptive event study only; not alpha. Do not promote, allocate, or "
    "wire this output into a paper or live gate."
)

LIMITATIONS = (
    "first-seen is the desk's collection time, not the story's publication time; "
    "the tape may already contain the reaction",
    "rows collected in one fetch share a first-seen timestamp and are not "
    "independent observations",
    "entry is the first bar opening strictly after first-seen; its close is the "
    "baseline, so the first bar's move is deliberately excluded",
    "a horizon needs an exact bar at entry open + h hours; gaps are counted "
    "missing, never filled or interpolated",
    "only symbols present on the selected venue/timeframe are measurable; blank "
    "symbols and venue names are not mapped to a price",
    "descriptive only: no significance test, no multiple-testing correction; "
    "returns are gross and the round-trip cost is a stated assumption, not a "
    "charge; do not promote or allocate",
)

BENCHMARK_LIMITATIONS = (
    "unconditional same-symbol returns pooled across event symbols; not matched "
    "on volatility, regime, time of day or event type",
    "covers the event accumulation window only, not a long-run baseline",
    "close-to-close only; no fees, slippage, funding, borrow or market impact",
    "overlapping windows and same-batch first-seen timestamps make observations "
    "non-independent",
)


def _connect_readonly(path: Path) -> sqlite3.Connection:
    if not path.is_file():
        raise FileNotFoundError(f"database not found: {path}")
    uri = f"file:{quote(path.resolve().as_posix())}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=5)
    conn.execute("PRAGMA query_only=ON")
    return conn


def _parse_first_seen(value: object) -> dt.datetime | None:
    try:
        stamp = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if stamp.tzinfo is None:
        return None
    return stamp.astimezone(dt.UTC)


def _candle_time(value: object) -> dt.datetime:
    stamp = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return stamp.replace(tzinfo=dt.UTC) if stamp.tzinfo is None else stamp.astimezone(dt.UTC)


def _sqlite_stamp(value: dt.datetime) -> str:
    return value.astimezone(dt.UTC).replace(tzinfo=None).strftime("%Y-%m-%d %H:%M:%S.%f")


def read_events(path: Path) -> tuple[list[dict], int]:
    """Valid events plus the count whose first-seen timestamp was unusable."""
    with closing(_connect_readonly(path)) as conn:
        try:
            rows = conn.execute(
                "SELECT symbol, created_at FROM events ORDER BY created_at, id"
            ).fetchall()
        except sqlite3.DatabaseError as exc:
            raise ValueError(f"events table unavailable in {path}: {exc}") from exc
    events: list[dict] = []
    invalid = 0
    for symbol, created_at in rows:
        first_seen = _parse_first_seen(created_at)
        if first_seen is None:
            invalid += 1
            continue
        events.append(
            {"symbol": str(symbol or "").strip().upper(), "first_seen": first_seen}
        )
    return events, invalid


def _on_tape(conn: sqlite3.Connection, symbol: str, venue: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM candles WHERE symbol=? AND timeframe=? AND venue=? LIMIT 1",
        (symbol, TIMEFRAME, venue),
    ).fetchone() is not None


def _read_bars(
    conn: sqlite3.Connection,
    symbol: str,
    venue: str,
    start: dt.datetime,
    end: dt.datetime,
) -> tuple[list[dt.datetime], list[float]]:
    rows = conn.execute(
        "SELECT open_time, close FROM candles "
        "WHERE symbol=? AND timeframe=? AND venue=? "
        "AND open_time>=? AND open_time<=? ORDER BY open_time",
        (symbol, TIMEFRAME, venue, _sqlite_stamp(start), _sqlite_stamp(end)),
    ).fetchall()
    return [_candle_time(open_time) for open_time, _ in rows], [
        float(close) for _, close in rows
    ]


def _entry_index(times: list[dt.datetime], first_seen: dt.datetime) -> int:
    """First bar whose open is strictly after the event; bisect_right, not left."""
    return bisect.bisect_right(times, first_seen)


def _forward_return(
    times: list[dt.datetime], closes: list[float], entry: int, hours: int
) -> float | None:
    target = times[entry] + dt.timedelta(hours=hours)
    exit_index = bisect.bisect_left(times, target, lo=entry + 1)
    if exit_index >= len(times) or times[exit_index] != target:
        return None
    base, final = closes[entry], closes[exit_index]
    if not (math.isfinite(base) and math.isfinite(final)) or base <= 0 or final <= 0:
        return None
    return final / base - 1.0


def _measure(
    events: list[dict],
    bars: dict[str, tuple[list[dt.datetime], list[float]]],
    on_tape: set[str],
) -> list[dict]:
    rows: list[dict] = []
    for event in events:
        symbol = event["symbol"]
        if not symbol:
            rows.append({**event, "state": "no_symbol"})
            continue
        if symbol not in on_tape:
            rows.append({**event, "state": "no_tape"})
            continue
        times, closes = bars[symbol]
        entry = _entry_index(times, event["first_seen"])
        if entry >= len(times):
            rows.append({**event, "state": "no_entry"})
            continue
        rows.append(
            {
                **event,
                "state": "measured",
                "entry_time": times[entry],
                "entry_close": closes[entry],
                "returns": {
                    hours: _forward_return(times, closes, entry, hours)
                    for hours in HORIZONS
                },
            }
        )
    return rows


def _coverage(rows: list[dict], invalid: int, after_as_of: int) -> dict:
    """What happened to every row read, including the ones out of scope.

    `rows` are the events at or before the cutoff; `after_as_of` counts the
    valid rows the cutoff excluded. They are reported rather than dropped, so
    `events_read` is the table and each row is in exactly one counter.
    """
    with_symbol = [row for row in rows if row["symbol"]]
    on_tape = [row for row in rows if row["state"] != "no_symbol" and row["state"] != "no_tape"]
    with_entry = [row for row in rows if row["state"] == "measured"]
    horizons = {}
    for hours in HORIZONS:
        measured = sum(1 for row in with_entry if row["returns"][hours] is not None)
        horizons[str(hours)] = {
            "measured": measured,
            "missing": len(with_entry) - measured,
            "coverage_of_entries": round(measured / len(with_entry), 6)
            if with_entry
            else None,  # nothing to cover is unknown, not 0% covered
        }
    return {
        "events_read": len(rows) + invalid + after_as_of,
        "events_valid_timestamp": len(rows) + after_as_of,
        "events_invalid_timestamp": invalid,
        "events_after_as_of": after_as_of,
        "events_with_symbol": len(with_symbol),
        "events_without_symbol": len(rows) - len(with_symbol),
        "events_on_tape": len(on_tape),
        "events_unmapped_no_tape": sum(1 for row in rows if row["state"] == "no_tape"),
        "events_with_entry": len(with_entry),
        "events_no_entry": sum(1 for row in rows if row["state"] == "no_entry"),
        "events_with_any_horizon": sum(
            1
            for row in with_entry
            if any(row["returns"][hours] is not None for hours in HORIZONS)
        ),
        "horizons": horizons,
    }


def _clusters(measured: list[dict]) -> list[list[dict]]:
    """Overlapping windows per symbol; first event of each cluster is kept."""
    by_symbol: dict[str, list[dict]] = defaultdict(list)
    for row in sorted(
        measured, key=lambda item: (item["symbol"], item["entry_time"], item["first_seen"])
    ):
        by_symbol[row["symbol"]].append(row)

    clusters: list[list[dict]] = []
    for group in by_symbol.values():
        current: list[dict] = []
        current_end: dt.datetime | None = None
        for row in group:
            start = row["entry_time"] + BAR
            end = row["entry_time"] + BAR + dt.timedelta(hours=max(HORIZONS))
            if current and start < current_end:
                current.append(row)
                current_end = max(current_end, end)
            else:
                if current:
                    clusters.append(current)
                current = [row]
                current_end = end
        if current:
            clusters.append(current)
    clusters.sort(key=lambda cluster: cluster[0]["entry_time"])
    return clusters


def _stats(values: list[float]) -> dict:
    if not values:
        return {"n": 0}
    return {
        "n": len(values),
        "mean": round(statistics.fmean(values), 6),
        "median": round(statistics.median(values), 6),
        "hit_rate": round(sum(value > 0 for value in values) / len(values), 6),
        "min": round(min(values), 6),
        "max": round(max(values), 6),
    }


def _aggregate(rows: list[dict]) -> dict:
    return {
        str(hours): _stats(
            [
                row["returns"][hours]
                for row in rows
                if row["returns"][hours] is not None
            ]
        )
        for hours in HORIZONS
    }


def _benchmark(
    bars: dict[str, tuple[list[dt.datetime], list[float]]],
    symbols: list[str],
    measured: list[dict],
) -> dict:
    if not any(
        row["returns"][hours] is not None for row in measured for hours in HORIZONS
    ):
        return {
            "status": "not computed: no measured event returns",
            "kind": "unconditional same-tape forward returns",
            "horizons": {},
            "limitations": list(BENCHMARK_LIMITATIONS),
        }
    values: dict[int, list[float]] = {hours: [] for hours in HORIZONS}
    for symbol in sorted(symbols):
        times, closes = bars[symbol]
        index = {stamp: i for i, stamp in enumerate(times)}
        for i, stamp in enumerate(times):
            base = closes[i]
            if not math.isfinite(base) or base <= 0:
                continue
            for hours in HORIZONS:
                exit_index = index.get(stamp + dt.timedelta(hours=hours))
                if exit_index is None or exit_index <= i:
                    continue
                final = closes[exit_index]
                if math.isfinite(final) and final > 0:
                    values[hours].append(final / base - 1.0)
    return {
        "status": "computed",
        "kind": (
            "unconditional same-symbol forward returns on the same venue/timeframe "
            "and event accumulation window"
        ),
        "symbols": sorted(symbols),
        "horizons": {str(hours): _stats(values[hours]) for hours in HORIZONS},
        "limitations": list(BENCHMARK_LIMITATIONS),
    }


def _comparison(returns: dict, benchmark: dict) -> dict:
    out = {}
    for hours in HORIZONS:
        key = str(hours)
        event_mean = returns[key].get("mean")
        benchmark_mean = benchmark["horizons"].get(key, {}).get("mean")
        out[key] = {
            "event_mean": event_mean,
            "benchmark_mean": benchmark_mean,
            "difference": round(event_mean - benchmark_mean, 6)
            if event_mean is not None and benchmark_mean is not None
            else None,
        }
    return out


def evaluate(
    events_db: Path | str,
    research_db: Path | str,
    *,
    venue: str = DEFAULT_VENUE,
    as_of: dt.datetime | None = None,
) -> dict:
    """Read both stores read-only and return the descriptive study."""
    events_path = Path(events_db)
    research_path = Path(research_db)
    if not events_path.is_file():
        raise FileNotFoundError(f"database not found: {events_path}")
    if not research_path.is_file():
        raise FileNotFoundError(f"database not found: {research_path}")
    if not venue.strip():
        raise ValueError("venue must be a non-empty candle venue")

    cutoff = as_of or dt.datetime.now(dt.UTC)
    if cutoff.tzinfo is None:
        raise ValueError("as_of must include a timezone")
    events, invalid = read_events(events_path)
    in_scope = [event for event in events if event["first_seen"] <= cutoff]
    # Rows first seen after the cutoff are out of scope, not unread: the count
    # travels in `coverage` so `events_read` still describes the table.
    events_after_as_of = len(events) - len(in_scope)
    events = in_scope
    symbols = sorted({event["symbol"] for event in events if event["symbol"]})
    bars: dict[str, tuple[list[dt.datetime], list[float]]] = {}
    on_tape: set[str] = set()
    if events:
        start = min(event["first_seen"] for event in events) - BAR
        end = max(event["first_seen"] for event in events) + dt.timedelta(
            hours=max(HORIZONS) + 2
        )
        end = min(end, cutoff - BAR)
        with closing(_connect_readonly(research_path)) as conn:
            try:
                on_tape = {
                    symbol
                    for symbol in symbols
                    if _on_tape(conn, symbol, venue)
                }
                bars = {
                    symbol: _read_bars(conn, symbol, venue, start, end)
                    for symbol in on_tape
                }
            except sqlite3.DatabaseError as exc:
                raise ValueError(
                    f"candles table unavailable in {research_path}: {exc}"
                ) from exc

    rows = _measure(events, bars, on_tape)
    coverage = _coverage(rows, invalid, events_after_as_of)
    measured = [row for row in rows if row["state"] == "measured"]
    clusters = _clusters(measured)
    independent = [cluster[0] for cluster in clusters]
    returns_all = _aggregate(measured)
    returns_independent = _aggregate(independent)
    benchmark = _benchmark(
        bars,
        sorted({row["symbol"] for row in measured}),
        measured,
    )
    first_seen_counts = Counter(row["first_seen"] for row in rows)

    if coverage["events_read"] == 0:
        status = "no_events"
    elif not rows:
        # Every row the cutoff excluded is a different answer from every row
        # whose timestamp could not be read.
        status = (
            "no_events_before_as_of"
            if coverage["events_after_as_of"]
            else "no_valid_events"
        )
    elif coverage["events_with_symbol"] == 0:
        status = "no_symbol_events"
    elif coverage["events_on_tape"] == 0:
        status = "no_tape_coverage"
    elif coverage["events_with_entry"] == 0:
        status = "no_forward_coverage"
    elif coverage["events_with_any_horizon"] == 0:
        status = "no_horizon_coverage"
    else:
        status = "descriptive_only"

    return {
        "study": "first-seen ScaleDown events vs strictly subsequent closed candle returns",
        "status": status,
        "sources": {
            "events_db": str(events_path),
            "research_db": str(research_path),
            "venue": venue,
            "timeframe": TIMEFRAME,
        },
        "method": {
            "as_of": cutoff.isoformat(),
            "event_time": "events.created_at, the row's first-seen timestamp",
            "entry": "first candle whose open_time is strictly after first_seen",
            "baseline": "close of the entry candle",
            "exit": "candle whose open_time equals entry open_time + horizon",
            "horizons_hours": list(HORIZONS),
            "candle_time": "UTC",
            "return_unit": "fraction (0.01 = 1%)",
            "closed_bars_only": True,
        },
        "coverage": coverage,
        "overlap": {
            "assessed": bool(measured),
            "measured_events": len(measured),
            "clusters": len(clusters),
            "overlapping_events": len(measured) - len(clusters),
            "max_cluster_size": max((len(cluster) for cluster in clusters), default=0),
            "same_first_seen_groups": sum(
                1 for count in first_seen_counts.values() if count > 1
            ),
            "max_events_at_one_first_seen": max(first_seen_counts.values(), default=0),
            "method": (
                "same symbol; a new cluster starts only when the next entry close is "
                "at or after the previous cluster's last exit close"
            ),
        },
        "returns": {
            "all": returns_all,
            "non_overlapping": returns_independent,
        },
        "benchmark": benchmark,
        "comparison": _comparison(returns_all, benchmark),
        "costs": {
            "charged": False,
            "round_trip_fraction": COST_ROUND_TRIP,
            "source": (
                "assumption: two taker sides at the venue's base 0.05% rate; "
                "not read from the venue, and charged to no return below"
            ),
            "note": (
                "returns are gross close-to-close; a horizon mean at or below "
                "this hurdle is inside the cost, not an edge"
            ),
        },
        "limitations": list(LIMITATIONS),
        "promotion": PROMOTION,
        "disclaimer": DISCLAIMER,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Read-only first-seen news event study over closed candles."
    )
    parser.add_argument("--events-db", type=Path, default=DEFAULT_EVENTS_DB)
    parser.add_argument("--research-db", type=Path, default=DEFAULT_RESEARCH_DB)
    parser.add_argument("--venue", default=DEFAULT_VENUE)
    args = parser.parse_args(argv)
    try:
        report = evaluate(args.events_db, args.research_db, venue=args.venue)
    except (FileNotFoundError, ValueError) as exc:
        print(f"evaluate_news_events: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
