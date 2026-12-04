"""Paper shadow: the desk's paper book, read-only, beside a backtest run.

The desk file is opened with `mode=ro` and only SELECTed — the shadow cannot
place an order or move a position even by accident, and it never creates a book
that is not there. An absent book, an unreadable file, or a run that was never
persisted is an answer, not an error.

The comparison is honest about windows: the desk rows are bounded to the
backtest run's own first/last bar, so both sides describe the same span of
wall-clock time. A metric one side cannot report stays absent rather than zero.
"""

from __future__ import annotations

import datetime as dt
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

from quant import backtest

VERSION = "quant-shadow-v1"


def desk_paths() -> dict[str, Path]:
    """Where the desk's paper books live, the same convention the overview uses."""
    base = Path(os.getenv("TRADING_DATA_DIR",
                          str(Path(__file__).resolve().parents[1] / "data")))
    return {
        "main": base / "hyperliquid-paper" / "desk.db",
        "crypto": base.parent / "data-crypto" / "hyperliquid-paper" / "desk.db",
    }


def _stamp(ts: int) -> str:
    """The desk stores datetimes as SQLite text; compare on that clock, not epoch."""
    return dt.datetime.fromtimestamp(int(ts), dt.UTC).strftime("%Y-%m-%d %H:%M:%S.%f")


def _rows(con: sqlite3.Connection, sql: str, params: tuple = ()) -> list[Any]:
    try:
        return con.execute(sql, params).fetchall()
    except sqlite3.Error:  # a book without that table reports nothing, not an error
        return []


def _drawdown(equity: list[float]) -> float | None:
    peak, worst = None, 0.0
    for value in equity:
        peak = value if peak is None or value > peak else peak
        if peak and peak > 0:
            worst = max(worst, (peak - value) / peak)
    return worst if equity else None


def _bounds(column: str, since: str | None, until: str | None) -> tuple[list[str], list[str]]:
    parts, params = [], []
    if since:
        parts.append(f"{column}>=?")
        params.append(since)
    if until:
        parts.append(f"{column}<=?")
        params.append(until)
    return parts, params


def _book_metrics(con: sqlite3.Connection, since: str | None,
                  until: str | None) -> dict[str, Any] | None:
    parts, params = _bounds("ts", since, until)
    equity_rows = _rows(
        con, "select ts,equity from equity_points where "
             + " and ".join(["bot='portfolio'", *parts]) + " order by ts, id",
        tuple(params),
    )
    equity = [float(value) for _, value in equity_rows if value is not None]
    start, end = (equity[0], equity[-1]) if equity else (None, None)

    trade_parts, trade_params = _bounds("exit_time", since, until)
    trade_where = f" where {' and '.join(trade_parts)}" if trade_parts else ""
    trades = _rows(con, "select pnl,fees,qty,entry_price from trades"
                        f"{trade_where} order by id", tuple(trade_params))
    positions = _rows(con, "select count(*) from open_positions")

    if not equity_rows and not trades and not positions:
        return None
    pnls = [float(row[0] or 0) for row in trades]
    notional = sum(abs(float(row[2] or 0) * float(row[3] or 0)) for row in trades)
    mean_equity = sum(equity) / len(equity) if equity else None
    return {
        "equity_start": start, "equity_end": end,
        "return": (end / start - 1) if start else None,
        "max_drawdown": _drawdown(equity),
        "trades": len(trades),
        "turnover": (notional / mean_equity) if mean_equity else None,
        "win_rate": (sum(1 for pnl in pnls if pnl > 0) / len(pnls)) if pnls else None,
        "pnl": sum(pnls) if pnls else None,
        "fees": sum(float(row[1] or 0) for row in trades) if trades else None,
        "open_positions": int(positions[0][0]) if positions else None,
        "points": len(equity),
        "first_ts": equity_rows[0][0] if equity_rows else None,
        "last_ts": equity_rows[-1][0] if equity_rows else None,
    }


def read_book(book: str = "main", *, desk_path: Any = None, since: str | None = None,
              until: str | None = None) -> dict[str, Any]:
    """The paper book's own numbers, opened read-only and never created."""
    path = Path(desk_path) if desk_path else desk_paths()[book]
    base = {"version": VERSION, "book": book, "path": str(path),
            "window": {"since": since, "until": until}}
    if not path.exists():
        return {**base, "available": False, "reason": "absent", "paper": None}
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            con.execute("select count(*) from sqlite_master").fetchone()  # not a database?
            paper = _book_metrics(con, since, until)
        finally:
            con.close()
    except sqlite3.Error as exc:
        return {**base, "available": False, "reason": "invalid", "note": str(exc),
                "paper": None}
    if paper is None:
        return {**base, "available": False, "reason": "empty", "paper": None}
    return {**base, "available": True, "reason": None, "paper": paper}


def _difference(paper: Any, backtest_value: Any) -> float | None:
    if paper is None or backtest_value is None:
        return None
    return float(paper) - float(backtest_value)


def _divergence(paper: dict[str, Any], metrics: dict[str, Any]) -> dict[str, Any]:
    return {
        "return": _difference(paper.get("return"), metrics.get("total_return")),
        "max_drawdown": _difference(paper.get("max_drawdown"), metrics.get("max_drawdown")),
        "trades": _difference(paper.get("trades"), metrics.get("trades")),
        "turnover": _difference(paper.get("turnover"), metrics.get("turnover")),
    }


def _run_summary(run: dict[str, Any]) -> dict[str, Any]:
    return {key: run.get(key) for key in
            ("id", "created_at", "symbol", "timeframe", "version", "first_ts", "last_ts")}


def compare(*, run_id: int | None = None, symbol: str | None = None,
            book: str = "main", since: str | None = None, until: str | None = None,
            desk_path: Any = None, path: Any = None) -> dict[str, Any]:
    """The paper book over a backtest's own window, and where the two differ."""
    run = (backtest.get(run_id, path=path) if run_id is not None
           else backtest.latest(symbol=symbol, path=path))
    if run is not None:
        if since is None and run.get("first_ts") is not None:
            since = _stamp(run["first_ts"])
        if until is None and run.get("last_ts") is not None:
            until = _stamp(run["last_ts"])

    reading = read_book(book, desk_path=desk_path, since=since, until=until)
    body: dict[str, Any] = {
        "version": VERSION, "book": book, "path": reading["path"],
        "window": {"since": since, "until": until},
        "run": _run_summary(run) if run else None,
        "paper": reading["paper"],
        "backtest": ({key: run["metrics"].get(key) for key in
                      ("total_return", "max_drawdown", "trades", "turnover")}
                     if run else None),
        "divergence": None,
    }
    if not reading["available"]:
        return {**body, "available": False, "reason": reading["reason"]}
    if run is None:
        reason = "run_not_found" if run_id is not None else "no_backtest"
        return {**body, "available": False, "reason": reason}
    return {**body, "available": True, "reason": None,
            "divergence": _divergence(reading["paper"], run["metrics"])}
