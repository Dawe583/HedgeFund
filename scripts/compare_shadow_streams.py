"""Compare two independently collected HIP-3 trade streams hour by hour.

The immutable shadow capture (`trading.shadow_capture`) and the research-store
collector (`scripts/collect_trad_asset_quant.py`) open separate websocket
connections. If both count the same prints in a closed hour, collector loss in
either one is unlikely; a mismatch is evidence that exactly one stream dropped
prints — never proof of which one, and never venue completeness. Venue truth
still comes from official candle counts/volumes (`certify-tradflow-tape`); this
tool only catches collector-side loss that candle reconciliation cannot
attribute. Both stores are opened read-only.

Usage:

    python3 scripts/compare_shadow_streams.py \
      --shadow /path/shadow.sqlite --research /path/research.db \
      --symbol xyz:GOLD --start-ms 1797282000000 --end-ms 1797285600000
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from decimal import Decimal
from pathlib import Path

HOUR = 3_600_000


def _readonly(path: Path) -> sqlite3.Connection:
    if not path.is_file():
        raise FileNotFoundError(f"database not found: {path}")
    conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    conn.execute("PRAGMA query_only=ON")
    return conn


def shadow_hours(path: Path, symbol: str, start_ms: int, end_ms: int) -> dict[int, dict]:
    """Aggregate the immutable capture's raw payloads into hourly signed totals."""
    conn = _readonly(path)
    try:
        rows = conn.execute(
            "SELECT event_ms, payload FROM events WHERE symbol=? AND channel='trades'"
            " AND event_ms>=? AND event_ms<? ORDER BY event_ms,id",
            (symbol, start_ms, end_ms),
        ).fetchall()
    finally:
        conn.close()
    hours: dict[int, dict] = {}
    seen: set[tuple[int, int]] = set()
    for event_ms, payload in rows:
        trade = json.loads(payload)
        tid = trade.get("tid")
        if type(tid) is not int or (event_ms, tid) in seen:
            continue
        seen.add((event_ms, tid))
        hour = event_ms - event_ms % HOUR
        bucket = hours.setdefault(hour, {"count": 0, "buy": Decimal(0), "sell": Decimal(0)})
        bucket["count"] += 1
        size = Decimal(str(trade["sz"]))
        if trade.get("side") == "B":
            bucket["buy"] += size
        elif trade.get("side") == "A":
            bucket["sell"] += size
    return hours


def research_hours(path: Path, symbol: str, start_ms: int, end_ms: int) -> dict[int, dict]:
    """Aggregate the research store's orderflow events into hourly signed totals."""
    conn = _readonly(path)
    try:
        rows = conn.execute(
            "SELECT ts_event, size, side, event_key FROM orderflow_events"
            " WHERE symbol=? AND event_type='trade' AND ts_event>=? AND ts_event<?"
            " ORDER BY ts_event,id",
            (symbol, start_ms * 1_000_000, end_ms * 1_000_000),
        ).fetchall()
    finally:
        conn.close()
    hours: dict[int, dict] = {}
    seen: set[str] = set()
    for ts_event, size, side, event_key in rows:
        if event_key in seen:
            continue
        seen.add(event_key)
        event_ms = ts_event // 1_000_000
        hour = event_ms - event_ms % HOUR
        bucket = hours.setdefault(hour, {"count": 0, "buy": Decimal(0), "sell": Decimal(0)})
        bucket["count"] += 1
        amount = Decimal(str(size))
        if side == "buyer":
            bucket["buy"] += amount
        elif side == "seller":
            bucket["sell"] += amount
    return hours


def compare(shadow: dict[int, dict], research: dict[int, dict], start_ms: int, end_ms: int) -> list[dict]:
    """One verdict per whole hour in the window; missing streams are not zero activity."""
    rows = []
    for hour in range(start_ms, end_ms, HOUR):
        left, right = shadow.get(hour), research.get(hour)
        row = {"open_ms": hour, "shadow": left, "research": right}
        if left is None and right is None:
            row["verdict"] = "both_absent"
        elif left is None or right is None:
            row["verdict"] = "one_stream_absent"
        elif left["count"] != right["count"]:
            row["verdict"] = "count_mismatch"
        elif left["buy"] != right["buy"] or left["sell"] != right["sell"]:
            row["verdict"] = "volume_mismatch"
        else:
            row["verdict"] = "match"
        rows.append(row)
    return rows


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--shadow", type=Path, required=True)
    parser.add_argument("--research", type=Path, required=True)
    parser.add_argument("--symbol", required=True)
    parser.add_argument("--start-ms", type=int, required=True)
    parser.add_argument("--end-ms", type=int, required=True)
    args = parser.parse_args(argv)
    if args.start_ms % HOUR or args.end_ms % HOUR or not args.start_ms < args.end_ms:
        parser.error("window must be whole hours with start < end")
    shadow = shadow_hours(args.shadow, args.symbol, args.start_ms, args.end_ms)
    research = research_hours(args.research, args.symbol, args.start_ms, args.end_ms)
    rows = compare(shadow, research, args.start_ms, args.end_ms)
    worst = 0
    for row in rows:
        left, right = row["shadow"], row["research"]
        detail = ""
        if left is not None and right is not None:
            detail = (
                f" shadow={left['count']} prints buy {left['buy']} sell {left['sell']}"
                f" research={right['count']} prints buy {right['buy']} sell {right['sell']}"
            )
        print(f"{row['open_ms']}: {row['verdict']}{detail}")
        if row["verdict"] in ("count_mismatch", "volume_mismatch", "one_stream_absent"):
            worst = 1
    print("note: a match is collector-integrity evidence only, never venue completeness")
    return worst


if __name__ == "__main__":
    sys.exit(main())
