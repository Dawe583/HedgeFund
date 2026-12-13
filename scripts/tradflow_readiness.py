"""Read-only TradFlow input-completeness diagnostic for roadmap stage 2A.

For each xyz market this splits the 96 hours ending at `--end` into four
adjacent 24-hour windows and asks the stored 1h tape the same question
`trading.research certify-tradflow-tape` asks
(`certify_orderflow_event_tape`: trade count and volume reconciled against the
official candle). Independently of that certification it measures, from the
official candle volume and the measured flow rows:

- continuity: whether every one of the 96 hours has an official candle;
- feature coverage: `(buy_volume + sell_volume) / official candle volume`
  against the existing inclusive `[0.80, 1.000001]` feature rule.

Certification proves count and volume, never sign: an inverted side or an
equal-size substitution reconciles identically, so every report is labelled
volume-only. Nothing is written, fetched or invented; a gap stays a gap, and a
zero-volume hour, missing count or unknown side gets an explicit status.

Run from the repository root (needs the backend environment):

    cd backend && uv run python ../scripts/tradflow_readiness.py \
        --db data/research.db --end 2026-12-13T00:00:00Z
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

import pandas as pd
from sqlalchemy import create_engine

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(ROOT / "backend"))

from trading.storage import (
    attach_orderflow,
    certify_orderflow_event_tape,
    load_candles_df,
    make_session_factory,
)

MARKETS = ("xyz:GOLD", "xyz:SILVER", "xyz:XYZ100")
VENUE = "hyperliquid"
TIMEFRAME = "1h"
HOUR_NS = 3_600_000_000_000
WINDOW_HOURS = 24
WINDOWS = 4
SPAN_HOURS = WINDOW_HOURS * WINDOWS
COVERAGE_RULE = (0.80, 1.000001)
SIGN_REASON = (
    "count and volume reconcile identically under an inverted side or an "
    "equal-size trade substitution; no side or trade-ID evidence here is "
    "independent of the collector, so sign is not verified"
)


def _iso(ns: int) -> str:
    return pd.Timestamp(ns, unit="ns", tz="UTC").isoformat().replace("+00:00", "Z")


def _end_ns(value: str) -> int:
    try:
        stamp = pd.Timestamp(value)
        if pd.isna(stamp) or stamp.tzinfo is None or stamp != stamp.floor("h"):
            raise ValueError
        return int(stamp.value)
    except (ValueError, OverflowError) as exc:
        raise SystemExit("--end must be an explicit, timezone-aware whole hour") from exc


def _hour_status(row) -> tuple[str, float | None]:
    """One hour's honest state; the coverage denominator is official volume."""
    if row is None:
        return "missing_candle", None
    volume = row.get("volume")
    if volume is None or not math.isfinite(float(volume)) or float(volume) <= 0:
        return "zero_volume", None
    buy, sell = row.get("buy_volume"), row.get("sell_volume")
    if buy is None or sell is None or pd.isna(buy) or pd.isna(sell):
        return "missing_flow", None
    signed = row.get("signed_volume")
    if signed is None or not math.isfinite(float(signed)):
        return "missing_flow", None
    if min(buy, sell) < 0 or not math.isclose(buy - sell, signed, rel_tol=1e-8, abs_tol=1e-9):
        return "inconsistent_flow", None
    ratio = (float(buy) + float(sell)) / float(volume)
    if not math.isfinite(ratio):
        return "missing_flow", None
    low, high = COVERAGE_RULE
    if ratio < low:
        return "coverage_low", ratio
    if ratio > high:
        return "coverage_high", ratio
    return "ok", ratio


def _hour_rows(session, symbol: str, start_ns: int, end_ns: int) -> dict[int, pd.Series]:
    from sqlalchemy import inspect

    if not inspect(session.get_bind()).has_table("candles"):
        return {}  # a fresh store has no official tape, not an empty one
    frame = load_candles_df(
        session, symbol, TIMEFRAME, venue=VENUE,
        open_before=pd.Timestamp(end_ns, unit="ns", tz="UTC"),
    )
    frame = attach_orderflow(frame, session, symbol, TIMEFRAME, venue=VENUE)
    if frame.empty:
        return {}
    frame.index = pd.to_datetime(frame.index, utc=True)
    return {
        int(stamp.value): frame.iloc[position]
        for position, stamp in enumerate(frame.index)
        if start_ns <= int(stamp.value) < end_ns
    }


def _market(session, symbol: str, start_ns: int, end_ns: int) -> dict:
    rows = _hour_rows(session, symbol, start_ns, end_ns)
    slots = [start_ns + slot * HOUR_NS for slot in range(SPAN_HOURS)]
    statuses = {ns: _hour_status(rows.get(ns)) for ns in slots}

    windows = []
    for index in range(WINDOWS):
        w_start = start_ns + index * WINDOW_HOURS * HOUR_NS
        w_end = w_start + WINDOW_HOURS * HOUR_NS
        cert = certify_orderflow_event_tape(
            session, symbol, TIMEFRAME, venue=VENUE, start_ns=w_start, end_ns=w_end,
        )
        window_statuses = [statuses[w_start + slot * HOUR_NS] for slot in range(WINDOW_HOURS)]
        windows.append({
            "start": _iso(w_start),
            "end": _iso(w_end),
            "certified": bool(cert["certified"]),
            "certified_bars": int(cert["certified_bars"]),
            "bars": int(cert["bars"]),
            "events": int(cert["events"]),
            "reason": cert["reason"],
            "official_hours": sum(1 for status, _ in window_statuses if status != "missing_candle"),
            "coverage_qualified_hours": sum(1 for status, _ in window_statuses if status == "ok"),
        })

    all_statuses = [statuses[ns] for ns in slots]
    missing = [ns for ns, (status, _) in zip(slots, all_statuses) if status == "missing_candle"]
    zero = [ns for ns, (status, _) in zip(slots, all_statuses) if status == "zero_volume"]
    failed = [
        {
            "hour": _iso(ns),
            "status": status,
            **({"coverage": round(ratio, 6)} if ratio is not None else {}),
        }
        for ns, (status, ratio) in zip(slots, all_statuses)
        if status != "ok"
    ]
    qualified = sum(1 for status, _ in all_statuses if status == "ok")
    certified = all(window["certified"] for window in windows)
    continuous = not missing
    coverage_ok = qualified == SPAN_HOURS
    return {
        "symbol": symbol,
        "venue": VENUE,
        "windows": windows,
        "tape": {
            "windows_certified": sum(1 for window in windows if window["certified"]),
            "windows_expected": WINDOWS,
            "certified": certified,
        },
        "continuity": {
            "hours_expected": SPAN_HOURS,
            "official_hours": SPAN_HOURS - len(missing),
            "missing_hours": [_iso(ns) for ns in missing],
            "zero_volume_hours": [_iso(ns) for ns in zero],
            "continuous": continuous,
        },
        "coverage": {
            "rule": list(COVERAGE_RULE),
            "denominator": "official candle volume",
            "hours_expected": SPAN_HOURS,
            "qualified_hours": qualified,
            "cvd_last_24h_qualified": all(status == "ok" for status, _ in all_statuses[-24:]),
            "qualified": coverage_ok,
            "failed_hours": failed,
        },
        "ready": certified and continuous and coverage_ok,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tradflow_readiness", description=__doc__)
    parser.add_argument("--db", required=True, help="research SQLite database (opened read-only)")
    parser.add_argument(
        "--end", required=True,
        help="exclusive end of the 96-hour span: explicit, timezone-aware whole hour",
    )
    args = parser.parse_args(argv)

    path = Path(args.db).expanduser().resolve()
    if not path.is_file():
        raise SystemExit(f"research database not found: {path}")
    end_ns = _end_ns(args.end)
    if end_ns > pd.Timestamp.now(tz="UTC").floor("h").value:
        raise SystemExit("--end must contain only closed bars")
    start_ns = end_ns - SPAN_HOURS * HOUR_NS

    # Same read-only URI as `certify-tradflow-tape`: never make_engine, whose
    # tuning assumes a writer-owned WAL database.
    engine = create_engine(f"sqlite:///{path.as_uri()}?mode=ro&uri=true")
    try:
        with make_session_factory(engine)() as session:
            session.connection().exec_driver_sql("BEGIN")
            markets = [_market(session, symbol, start_ns, end_ns) for symbol in MARKETS]
    finally:
        engine.dispose()

    report = {
        "start": _iso(start_ns),
        "end": _iso(end_ns),
        "venue": VENUE,
        "timeframe": TIMEFRAME,
        "windows_hours": WINDOW_HOURS,
        "windows": WINDOWS,
        "coverage_rule": list(COVERAGE_RULE),
        "signed_flow_verified": False,
        "ready_scope": "count, volume and coverage only; not a trading admission",
        "signed_flow_evidence": "volume-only",
        "signed_flow_reason": SIGN_REASON,
        "markets": markets,
        "ready": all(market["ready"] for market in markets),
    }
    print(json.dumps(report, indent=2))
    return 0 if report["ready"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
