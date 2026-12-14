"""Compare two independently collected HIP-3 trade streams hour by hour.

The immutable shadow capture (`trading.shadow_capture`) and the research-store
collector (`scripts/collect_trad_asset_quant.py`) open separate websocket
connections. Hour by hour this compares the exact trade identities and taker
sides each stream recorded. `match` means the same ids with the same sides and
sizes — agreement of two independent observers, never venue completeness.
Anything else means the streams disagree; it never proves which stream dropped
or corrupted a print, and both can be wrong at once. Venue truth still comes
from official candle counts/volumes (`certify-tradflow-tape`). Both stores are
opened read-only.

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
    raw: dict[int, dict] = {}
    for event_ms, payload in rows:
        trade = json.loads(payload)
        tid = trade.get("tid")
        if type(tid) is not int:
            continue
        hour = event_ms - event_ms % HOUR
        facts = raw.setdefault(hour, {})
        # Identity is (timestamp, tid), as in shadow_tape: a tid alone is not
        # venue-certified unique across different millisecond prints.
        key = (event_ms, tid)
        fact = (trade.get("side"), Decimal(str(trade["sz"])))
        if key in facts:
            if facts[key] is not None and facts[key] != fact:
                facts[key] = None  # same identity, contradictory facts
        else:
            facts[key] = fact
    hours: dict[int, dict] = {}
    for hour, facts in raw.items():
        bucket = {"ids": {}, "conflicts": set(), "count": 0, "buy": Decimal(0), "sell": Decimal(0)}
        for key, fact in facts.items():
            if fact is None:
                bucket["conflicts"].add(key)
                continue
            side, size = fact
            bucket["ids"][key] = fact
            bucket["count"] += 1
            if side == "B":
                bucket["buy"] += size
            elif side == "A":
                bucket["sell"] += size
        hours[hour] = bucket
    return hours


def research_hours(path: Path, symbol: str, start_ms: int, end_ms: int) -> dict[int, dict]:
    """Aggregate the research store's orderflow events into hourly signed totals."""
    conn = _readonly(path)
    try:
        rows = conn.execute(
            "SELECT ts_event, size, side, event_key FROM orderflow_events"
            " WHERE symbol=? AND event_type='trade' AND ts_event>=? AND ts_event<?"
            " AND source='hyperliquid_ws:trades'"
            " ORDER BY ts_event,id",
            (symbol, start_ms * 1_000_000, end_ms * 1_000_000),
        ).fetchall()
    finally:
        conn.close()
    hours: dict[int, dict] = {}
    for ts_event, size, side, event_key in rows:
        event_ms = ts_event // 1_000_000
        hour = event_ms - event_ms % HOUR
        bucket = hours.setdefault(hour, {"ids": {}, "count": 0, "buy": Decimal(0), "sell": Decimal(0)})
        # event_key is "<ts_ms in ns>:<tid>"; identity is (timestamp, tid).
        try:
            ns_part, tid_part = str(event_key).rsplit(":", 1)
            key = (int(ns_part) // 1_000_000, int(tid_part))
        except (IndexError, ValueError):
            continue
        if key in bucket["ids"]:
            continue
        amount = Decimal(str(size))
        shadow_side = {"buyer": "B", "seller": "A"}.get(side)
        bucket["ids"][key] = (shadow_side, amount)
        bucket["count"] += 1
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
        elif left["conflicts"]:
            row["verdict"] = "conflicting_duplicates"
            row["conflicting"] = sorted(left["conflicts"])[:5]
        elif left["ids"] != right["ids"]:
            if set(left["ids"]) != set(right["ids"]):
                row["verdict"] = "id_mismatch"
                row["only_shadow"] = sorted(set(left["ids"]) - set(right["ids"]))[:5]
                row["only_research"] = sorted(set(right["ids"]) - set(left["ids"]))[:5]
            else:
                row["verdict"] = "fact_mismatch"
                row["conflicting"] = sorted(
                    tid for tid in left["ids"] if left["ids"][tid] != right["ids"][tid]
                )[:5]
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
        if row["verdict"] in ("id_mismatch", "fact_mismatch", "one_stream_absent", "conflicting_duplicates"):
            worst = 1
    print("note: match means the two collectors recorded identical ids/sides/sizes;")
    print("a mismatch only proves the streams disagree, never which one is wrong")
    return worst


if __name__ == "__main__":
    sys.exit(main())
