"""What a shock would do to the positions on record. Arithmetic, no orders.

`run` reads the two places the desk keeps a position — the paper engines'
`open_positions` and the app's projected holdings — and answers what a
percentage move in each of them would be worth, per position and in total. It
writes no position, calls no model and reaches no engine: the whole module is
a reading, a multiplication and a row.

The figures are the ones the desk already stands on, not a live mark:

* a paper position is valued at `qty * entry_price`, the price on its row;
* a holding is valued at `Position.current_value` — the market where the
  market can price it, its last observation where it cannot — which is the one
  definition `app/positions.py` gives for "what it is worth now".

A long loses when the shock is negative and a short gains, so the sign follows
`trading/paper.py`'s own convention (`1 if side == "long" else -1`). The
assumptions travel with the answer, because a scenario is only as honest as
what it says it left out.

Each run is kept in `backend/data/scaledown_ops.db` (table `scenarios`) so a
reader can see what was asked and what it came to.
"""

from __future__ import annotations

import datetime as dt
import json
import math
import pathlib
from contextlib import closing
from typing import Any, Sequence

from app import positions as app_positions
from app.database import SessionLocal
from scaledown.store import DATA_DIR, connect
from scaledown import tools as scaledown_tools

OPS_DB = DATA_DIR / "scaledown_ops.db"

# Half the notional either way is the bound: a bigger "what if" is a different
# position, not a shock to this one.
MIN_SHOCK = -0.5
MAX_SHOCK = 0.5
MAX_SYMBOLS = 50

ASSUMPTIONS = (
    "Each position's recorded notional moves by the shock; nothing else changes.",
    "Paper positions are valued at their recorded entry price, not a live mark.",
    "Holdings are valued where the market can price them, at their last "
    "observation where it cannot.",
    "No order is placed and no position changes: this is arithmetic on the record.",
)


def _stamp() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def _shock(value: Any) -> float:
    """`value` as a shock inside the bound, or ValueError.

    NaN is refused explicitly: it compares false against every bound, so it
    would otherwise pass a range check and turn every figure into NaN.
    """
    try:
        shock = float(value)
    except (TypeError, ValueError):
        raise ValueError("shock_pct must be a number") from None
    if not math.isfinite(shock) or not MIN_SHOCK <= shock <= MAX_SHOCK:
        raise ValueError(f"shock_pct must be between {MIN_SHOCK} and {MAX_SHOCK}")
    return shock


def _wanted(symbols: Sequence[str] | None) -> list[str] | None:
    """The symbols a run is limited to, upper-cased, or None for all of them."""
    if symbols is None:
        return None
    if isinstance(symbols, (str, bytes)) or not isinstance(symbols, Sequence):
        raise ValueError("symbols must be a list of tickers")
    wanted: list[str] = []
    for raw in symbols:
        symbol = scaledown_tools._symbol(raw)
        if symbol is None:
            raise ValueError(f"not a ticker: {raw!r}")
        if symbol not in wanted:
            wanted.append(symbol)
    if len(wanted) > MAX_SYMBOLS:
        raise ValueError(f"at most {MAX_SYMBOLS} symbols")
    return wanted


def _paper() -> list[dict]:
    """The paper engines' open positions, valued at their recorded entry."""
    rows = scaledown_tools._rows(
        scaledown_tools._trading_db_path(),
        "select symbol, side, qty, entry_price from open_positions order by id",
    )
    held = []
    for symbol, side, qty, entry_price in rows or []:
        if not symbol or qty is None or entry_price is None:
            continue
        notional = abs(float(qty) * float(entry_price))
        if notional <= 0:
            continue
        # The desk's own convention, and the side is reported in the same
        # words the arithmetic used, so the two can never disagree.
        held.append(
            {
                "symbol": str(symbol),
                "side": "long" if side == "long" else "short",
                "notional": notional,
            }
        )
    return held


def _holdings() -> list[dict]:
    """The app's current investment positions, at `current_value`."""
    with SessionLocal() as db:
        held = app_positions.project(db)
    rows = []
    for position in held:
        name = (position.symbol or position.isin or position.asset_name or "").strip()
        notional = abs(float(position.current_value))
        if not name or notional <= 0:
            continue
        rows.append({"symbol": name, "side": "long", "notional": notional})
    return rows


def positions() -> list[dict]:
    """Every position a shock may be applied to: the desk's, then the app's."""
    return _paper() + _holdings()


def ensure(db: pathlib.Path | str) -> None:
    with closing(connect(db)) as conn, conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS scenarios ("
            " id INTEGER PRIMARY KEY,"
            " created_at TEXT NOT NULL,"
            " shock_pct REAL NOT NULL,"
            " symbols TEXT,"
            " total_pnl REAL NOT NULL,"
            " positions TEXT NOT NULL,"
            " assumptions TEXT NOT NULL)"
        )


def save(run: dict, db: pathlib.Path | str | None = None, symbols: Any = None) -> None:
    db = db or OPS_DB
    ensure(db)
    with closing(connect(db)) as conn, conn:
        conn.execute(
            "INSERT INTO scenarios"
            " (created_at, shock_pct, symbols, total_pnl, positions, assumptions)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (
                run["at"],
                run["shock_pct"],
                json.dumps(symbols) if symbols is not None else None,
                run["total_pnl"],
                json.dumps(run["positions"]),
                json.dumps(run["assumptions"]),
            ),
        )


def run(
    shock_pct: float,
    symbols: Sequence[str] | None = None,
    *,
    db: pathlib.Path | str | None = None,
) -> dict:
    """What a `shock_pct` move would be worth, per position and in total."""
    shock = _shock(shock_pct)
    wanted = _wanted(symbols)

    held = positions()
    if wanted is not None:
        held = [row for row in held if row["symbol"] in wanted]

    rows = []
    for row in held:
        direction = 1.0 if row["side"] == "long" else -1.0
        notional = round(row["notional"], 2)
        rows.append(
            {
                "symbol": row["symbol"],
                "side": row["side"],
                "notional": notional,
                "pnl": round(notional * shock * direction, 2),
            }
        )

    assumptions = list(ASSUMPTIONS)
    if wanted is not None:
        assumptions.append("Only the named symbols are included.")
    if not rows:
        assumptions.append("No open position was on record, so every figure is zero.")

    result = {
        "at": _stamp(),
        "shock_pct": shock,
        "total_pnl": round(sum(row["pnl"] for row in rows), 2),
        "positions": rows,
        "assumptions": assumptions,
    }
    save(result, db, wanted)
    return result


__all__ = [
    "ASSUMPTIONS",
    "MAX_SHOCK",
    "MAX_SYMBOLS",
    "MIN_SHOCK",
    "OPS_DB",
    "positions",
    "run",
    "save",
]
