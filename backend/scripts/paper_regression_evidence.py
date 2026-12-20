"""Build isolated W04-W06 browser evidence from owner-supplied replay data.

The script writes only the scratch directory named on the command line. Prices
come from a local candle/funding archive supplied by the owner; entries and exits
are deterministic paper fills at archived bar closes, not venue executions.
Do not commit or redistribute the input archive unless its data terms permit it.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
from pathlib import Path

from trading.models import BotStatus, Candle, EquityPoint, OpenPosition, Trade, init_schema, make_engine, make_session_factory
from trading.portfolio_replay import build_report, fingerprint

BAR = dt.timedelta(hours=4)
INITIAL_EQUITY = 10_000.0
ONE_WAY_COST_RATE = 0.001
BOT = "histreplay-v1"
REPLAY_START = "2026-12-01"
REPLAY_END = "2026-12-16"
DEFAULT_TAPE = Path(__file__).resolve().parents[2] / "fixtures" / "trading" / "hyperliquid-portfolio-replay-tape.local.json"

CLOSED_REPLAYS = [
    {"symbol": "BTC", "side": "short", "qty": 0.02, "entry_open": "2026-12-01T04:00:00+00:00", "exit_open": "2026-12-08T04:00:00+00:00"},
    {"symbol": "xyz:SP500", "side": "long", "qty": 1.0, "entry_open": "2026-12-01T04:00:00+00:00", "exit_open": "2026-12-08T04:00:00+00:00"},
]
OPEN_REPLAYS = [
    {"symbol": "BTC", "side": "short", "qty": 0.015, "entry_open": "2026-12-14T20:00:00+00:00"},
    {"symbol": "xyz:SP500", "side": "long", "qty": 1.2, "entry_open": "2026-12-14T20:00:00+00:00"},
]


def _ms(iso: str) -> int:
    parsed = dt.datetime.fromisoformat(iso)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.UTC)
    return int(parsed.timestamp() * 1000)


def _utc(ms: int) -> dt.datetime:
    return dt.datetime.fromtimestamp(ms / 1000, tz=dt.UTC)


def _load_tape(path: Path, expected_sha256: str | None = None) -> tuple[bytes, dict]:
    raw = path.read_bytes()
    if expected_sha256 is not None and fingerprint(raw) != expected_sha256:
        raise ValueError("tape digest differs from the expected owner-supplied archive")
    payload = json.loads(raw)
    if set(payload) != {"BTC", "xyz:SP500"}:
        raise ValueError("tape must contain exactly BTC and xyz:SP500")
    return raw, payload


def _bars(payload: dict) -> dict[str, dict[int, list]]:
    return {symbol: {int(row[0]): row for row in rows} for symbol, rows in payload.items()}


def _close_at(bars: dict[str, dict[int, list]], symbol: str, open_iso: str) -> tuple[float, dt.datetime]:
    opened_ms = _ms(open_iso)
    row = bars[symbol].get(opened_ms)
    if row is None:
        raise ValueError(f"{symbol}: archived bar missing at {open_iso}")
    close = float(row[4])
    if close <= 0:
        raise ValueError(f"{symbol}: non-positive archived close at {open_iso}")
    return close, _utc(opened_ms) + BAR


def _levels(side: str, entry: float) -> tuple[float, float]:
    if side == "long":
        return entry * 0.95, entry * 1.08
    return entry * 1.05, entry * 0.92


def write_evidence(scratch: Path, tape_path: Path = DEFAULT_TAPE, *, expected_sha256: str | None = None, force: bool = False) -> dict:
    scratch = scratch.resolve()
    scratch.mkdir(parents=True, exist_ok=True)
    targets = [
        scratch / "trading.db", scratch / "trading.db-wal", scratch / "trading.db-shm",
        scratch / "research.db", scratch / "research.db-wal", scratch / "research.db-shm",
        scratch / "portfolio-replay.json", scratch / "paper-regression-manifest.json",
    ]
    existing = [path for path in targets if path.exists()]
    if existing and not force:
        names = ", ".join(path.name for path in existing)
        raise FileExistsError(f"scratch evidence already exists ({names}); pass --force to replace it")
    for path in existing:
        path.unlink()

    raw, payload = _load_tape(tape_path, expected_sha256)
    bars = _bars(payload)
    report = build_report(raw, _ms(REPLAY_START), _ms(REPLAY_END), synthetic=False)
    report_json = json.dumps(report, allow_nan=False, indent=2)
    (scratch / "portfolio-replay.json").write_text(report_json, encoding="utf-8")

    research_engine = make_engine(f"sqlite:///{scratch / 'research.db'}")
    init_schema(research_engine)
    research = make_session_factory(research_engine)()
    ingested_at = dt.datetime.now(dt.UTC)
    for symbol, rows in payload.items():
        for row in rows:
            research.add(Candle(
                symbol=symbol, timeframe="4h", venue="hyperliquid", instrument_type="perp",
                open_time=_utc(int(row[0])), open=float(row[1]), high=float(row[2]), low=float(row[3]),
                close=float(row[4]), volume=float(row[5]),
            ))
    research.commit()

    trading_engine = make_engine(f"sqlite:///{scratch / 'trading.db'}")
    init_schema(trading_engine)
    trading = make_session_factory(trading_engine)()
    run_at = dt.datetime.now(dt.UTC)
    closed_results = []
    realized = 0.0
    open_entry_fees = 0.0

    for spec in CLOSED_REPLAYS:
        entry, entry_time = _close_at(bars, spec["symbol"], spec["entry_open"])
        exit_price, exit_time = _close_at(bars, spec["symbol"], spec["exit_open"])
        sign = 1 if spec["side"] == "long" else -1
        gross = (exit_price - entry) * spec["qty"] * sign
        fees = ONE_WAY_COST_RATE * spec["qty"] * (entry + exit_price)
        pnl = gross - fees
        realized += pnl
        trading.add(Trade(
            bot=BOT, symbol=spec["symbol"], side=spec["side"], qty=spec["qty"],
            entry_price=entry, exit_price=exit_price, entry_time=entry_time, exit_time=exit_time,
            pnl=pnl, fees=fees, confidence=0.0, mode="paper", gate_source="simulated",
            entry_dev_ticks=0.0, exit_dev_ticks=0.0, entry_lag_bars=0,
            signal_time=None, exit_reason="replay_end", stop_loss_at_exit=None, take_profit_at_exit=None,
        ))
        closed_results.append({**spec, "entry_price": entry, "exit_price": exit_price, "gross_pnl": gross, "fees": fees, "net_pnl": pnl})

    open_results = []
    for spec in OPEN_REPLAYS:
        entry, entry_time = _close_at(bars, spec["symbol"], spec["entry_open"])
        stop, target = _levels(spec["side"], entry)
        open_entry_fees += ONE_WAY_COST_RATE * spec["qty"] * entry
        trading.add(OpenPosition(
            bot=BOT, symbol=spec["symbol"], side=spec["side"], qty=spec["qty"],
            entry_price=entry, stop_loss=stop, take_profit=target,
            opened_at=entry_time, confidence=0.0, gate_source="simulated", signal_time=None,
            entry_dev_ticks=0.0, entry_ref_price=entry, entry_lag_bars=0,
        ))
        mark = float(bars[spec["symbol"]][max(bars[spec["symbol"]])][4])
        sign = 1 if spec["side"] == "long" else -1
        open_results.append({
            **spec, "entry_price": entry, "mark_price": mark,
            "mark_time": (_utc(max(bars[spec["symbol"]])) + BAR).isoformat(),
            "unrealized_pnl": (mark - entry) * spec["qty"] * sign,
            "entry_fee": ONE_WAY_COST_RATE * spec["qty"] * entry,
        })

    trading.add(EquityPoint(bot="portfolio", ts=run_at - dt.timedelta(seconds=1), equity=INITIAL_EQUITY))
    trading.add(EquityPoint(bot="portfolio", ts=run_at, equity=INITIAL_EQUITY + realized - open_entry_fees))
    trading.add(BotStatus(
        name=BOT, running=False, mode="paper", last_heartbeat=None,
        note="deterministic historical replay evidence; no live engine or orders",
    ))
    trading.commit()

    manifest = {
        "created_at": run_at.isoformat(),
        "scratch": str(scratch),
        "price_source": {
            "venue": "Hyperliquid public candleSnapshot/fundingHistory",
            "tape": str(tape_path),
            "tape_sha256": fingerprint(raw),
            "replay_window": {"start": REPLAY_START, "end": REPLAY_END, "end_exclusive": True},
        },
        "fill_model": {
            "kind": "simulated paper fills at archived 4h closes",
            "one_way_cost_rate": ONE_WAY_COST_RATE,
            "not_venue_executions": True,
            "no_live_orders": True,
        },
        "portfolio_replay": {
            "path": str(scratch / "portfolio-replay.json"),
            "sha256": hashlib.sha256(report_json.encode()).hexdigest(),
            "evidence": report["evidence"],
            "missing_outcome": "descriptive cached replay only; insufficient evidence for strategy promotion and trend books stayed flat in this window",
        },
        "paper_positions": {
            "initial_equity": INITIAL_EQUITY,
            "closed_realized_net_pnl": realized,
            "open_entry_fees": open_entry_fees,
            "closed": closed_results,
            "open": open_results,
        },
    }
    (scratch / "paper-regression-manifest.json").write_text(json.dumps(manifest, allow_nan=False, indent=2), encoding="utf-8")
    research.close(); research_engine.dispose()
    trading.close(); trading_engine.dispose()
    return manifest


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scratch", type=Path)
    parser.add_argument("--tape", type=Path, default=DEFAULT_TAPE)
    parser.add_argument("--expected-sha256")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)
    manifest = write_evidence(args.scratch, args.tape, expected_sha256=args.expected_sha256, force=args.force)
    print(json.dumps({
        "manifest": str(args.scratch.resolve() / "paper-regression-manifest.json"),
        "tape_sha256": manifest["price_source"]["tape_sha256"],
        "closed_realized_net_pnl": manifest["paper_positions"]["closed_realized_net_pnl"],
        "open_positions": len(manifest["paper_positions"]["open"]),
    }, indent=2))


if __name__ == "__main__":
    main()
