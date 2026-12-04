"""Point-in-time dataset over the quant store: one row per bar close.

Each row carries only what was known at that close — bars up to it, and the
last funding/order-book/option prints stamped at or before it. Nothing later
can move an earlier row, so a backtest built on this cannot look ahead.

Optional tables are read when they exist and reported absent when they do not;
nothing is invented to fill a column. Their contracts, all keyed by
(venue, symbol, ts):

  funding    rate, mark_price, oracle_price, open_interest   -> funding_z, basis, oi_change
  orderbook  bid_price, ask_price                            -> spread
  options    expiry, strike, implied_vol                     -> iv (nearest-spot strike)

`funding` is part of the store schema; the other two are external feeds.
"""

from __future__ import annotations

import bisect
from contextlib import closing
from typing import Any, Iterable, Sequence

from quant import features, store

VERSION = "quant-dataset-v1"
WINDOW = 120  # bars each row's features may see; enough for ema_26, rsi_14, vol_20
MAX_ROWS = 2000
MAX_PEERS = 3

OPTIONAL_TABLES: dict[str, tuple[str, ...]] = {
    "funding": ("ts", "rate", "mark_price", "oracle_price", "open_interest"),
    "orderbook": ("ts", "bid_price", "ask_price"),
    "options": ("ts", "strike", "implied_vol"),
}

_ANY_TS = 2 ** 62


class _Series:
    """Rows ascending by ts, sliced to a cutoff without rescanning per row."""

    def __init__(self, rows: Sequence[dict[str, Any]]):
        self.rows = list(rows)
        self.stamps = [int(row["ts"]) for row in self.rows]

    def upto(self, cutoff: int) -> list[dict[str, Any]]:
        return self.rows[:bisect.bisect_right(self.stamps, cutoff)]


def _dedupe(rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """One bar per ts: the last ingested wins when two venues print the same time."""
    by_ts: dict[int, dict[str, Any]] = {}
    for row in rows:
        ts = int(row["ts"])
        kept = by_ts.get(ts)
        if kept is None or str(row.get("ingested_at") or "") >= str(kept.get("ingested_at") or ""):
            by_ts[ts] = row
    return [by_ts[ts] for ts in sorted(by_ts)]


def _spellings(symbol: str) -> list[str]:
    """The common venue spellings, as `store.latest_mark` already resolves them.

    A venue prints funding for `BTC` while the bar is stored as `BTC-USD`; an
    exact-match join would report the derivative as absent when it is there.
    """
    base = symbol.upper().replace("-USD", "").replace("USDT", "")
    return list(dict.fromkeys(
        name for name in (symbol, symbol.upper(), base, base + "USDT",
                          base + "-USD", base + "-PERP") if name
    ))


def load_bars(symbol: str, timeframe: str = "1d", *, as_of: int | None = None,
              path: Any = None) -> list[dict[str, Any]]:
    """Stored bars up to as_of, ascending, one per timestamp."""
    cutoff = _ANY_TS if as_of is None else int(as_of)
    with closing(store.connect(path)) as con:
        rows = con.execute(
            "select ts,open,high,low,close,volume,ingested_at from bars "
            "where symbol=? and timeframe=? and ts<=? order by ts",
            (symbol, timeframe, cutoff),
        ).fetchall()
    return _dedupe(dict(row) for row in rows)


def _read_optional(con, table: str, symbol: str, cutoff: int) -> tuple[str, list[dict[str, Any]]]:
    columns = OPTIONAL_TABLES[table]
    tables = {row[0] for row in con.execute(
        "select name from sqlite_master where type='table'")}
    if table not in tables:
        return "absent", []
    have = {row[1] for row in con.execute(f"pragma table_info({table})")}
    if not set(columns) <= have:
        return "missing_columns", []
    names = _spellings(symbol)
    rows = con.execute(
        f"select {','.join(columns)} from {table} "
        f"where symbol in ({','.join('?' * len(names))}) and ts<=? order by ts",
        (*names, cutoff),
    ).fetchall()
    return ("ok" if rows else "empty"), [dict(row) for row in rows]


def read_optional(table: str, symbol: str, *, as_of: int | None = None,
                  path: Any = None) -> tuple[str, list[dict[str, Any]]]:
    """Status and rows of one optional table, bounded to as_of."""
    cutoff = _ANY_TS if as_of is None else int(as_of)
    with closing(store.connect(path)) as con:
        return _read_optional(con, table, symbol, cutoff)


def build(symbol: str, timeframe: str = "1d", *, as_of: int | None = None,
          limit: int = 200, peers: Iterable[str] = (), path: Any = None) -> dict[str, Any]:
    """The last `limit` bar closes up to as_of, each with its own known features.

    `truncated` says the store holds more history than the window returned —
    the response is bounded, the dataset is not pretended to be complete.
    """
    limit = max(1, min(int(limit), MAX_ROWS))
    cutoff = _ANY_TS if as_of is None else int(as_of)
    peer_names = [name for name in dict.fromkeys(peers) if name and name != symbol][:MAX_PEERS]

    with closing(store.connect(path)) as con:
        # shortcut: the symbol's whole history up to as_of is loaded, then the
        # window is sliced; bound the scan if a 1m history passes a few hundred
        # thousand bars.
        bars = _dedupe(dict(row) for row in con.execute(
            "select ts,open,high,low,close,volume,ingested_at from bars "
            "where symbol=? and timeframe=? and ts<=? order by ts",
            (symbol, timeframe, cutoff),
        ))
        sources: dict[str, Any] = {"bars": len(bars)}
        optional = {}
        for table in OPTIONAL_TABLES:
            status, rows = _read_optional(con, table, symbol, cutoff)
            sources[table] = status
            optional[table] = _Series(rows)
        peers_series = {}
        for name in peer_names:
            series = _Series(_dedupe(dict(row) for row in con.execute(
                "select ts,open,high,low,close,volume,ingested_at from bars "
                "where symbol=? and timeframe=? and ts<=? order by ts",
                (name, timeframe, cutoff),
            )))
            peers_series[name] = series
            sources.setdefault("peers", {})[name] = len(series.rows)

    window = bars[-limit:] if bars else []
    first = len(bars) - len(window)
    out_rows = []
    for offset, bar in enumerate(window):
        index = first + offset
        cutoff_ts = int(bar["ts"])
        out_rows.append({
            "ts": cutoff_ts,
            "close": float(bar["close"]),
            "features": features.compute(
                bars[max(0, index - WINDOW + 1):index + 1],
                derivatives=optional["funding"].upto(cutoff_ts),
                orderbook=optional["orderbook"].upto(cutoff_ts),
                options=optional["options"].upto(cutoff_ts),
                peers={name: series.upto(cutoff_ts) for name, series in peers_series.items()},
            ),
        })
    return {
        "symbol": symbol, "timeframe": timeframe, "as_of": as_of, "version": VERSION,
        "window": WINDOW, "count": len(out_rows), "truncated": len(bars) > len(out_rows),
        "sources": sources, "rows": out_rows,
    }


def latest(symbol: str, timeframe: str = "1d", *, peers: Iterable[str] = (),
           path: Any = None) -> dict[str, Any]:
    """The feature vector as of the last stored close, or an honest empty one."""
    built = build(symbol, timeframe, limit=1, peers=peers, path=path)
    row = built["rows"][-1] if built["rows"] else None
    return {
        "symbol": symbol, "timeframe": timeframe, "version": VERSION,
        "ts": row["ts"] if row else None,
        "features": row["features"] if row else {},
        "sources": built["sources"],
    }
