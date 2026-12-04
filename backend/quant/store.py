"""Normalized quant store: bars, funding, marks, macro and features.

One SQLite file, WAL, upserts keyed by venue/symbol/time. It is a data plane:
nothing here writes to the ledger, the paper books or an order path.
"""

from __future__ import annotations

import os
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any, Iterable

DATA_DIR = Path(__file__).resolve().parents[1] / "data"
DB_PATH = Path(os.getenv("QUANT_DB", str(DATA_DIR / "quant_data.db")))

SCHEMA = """
create table if not exists instruments (
  venue text not null, symbol text not null, asset_class text not null,
  base text, quote text, updated_at text not null,
  primary key (venue, symbol)
);
create table if not exists bars (
  venue text not null, symbol text not null, timeframe text not null, ts integer not null,
  open real not null, high real not null, low real not null, close real not null,
  volume real not null default 0, trades integer, source text not null, ingested_at text not null,
  primary key (venue, symbol, timeframe, ts)
);
create index if not exists bars_lookup on bars(symbol, timeframe, ts desc);
create table if not exists funding (
  venue text not null, symbol text not null, ts integer not null,
  rate real, mark_price real, oracle_price real, open_interest real, day_volume real, premium real,
  source text not null, primary key (venue, symbol, ts)
);
create index if not exists funding_lookup on funding(symbol, ts desc);
create table if not exists marks (
  venue text not null, symbol text not null, ts integer not null, price real not null,
  source text not null, primary key (venue, symbol, ts)
);
create index if not exists marks_lookup on marks(symbol, ts desc);
create table if not exists macro (
  series text not null, ts text not null, value real not null, source text not null,
  primary key (series, ts)
);
create table if not exists features (
  symbol text not null, timeframe text not null, ts integer not null, feature text not null,
  value real, version text not null, primary key (symbol, timeframe, ts, feature)
);
create index if not exists features_lookup on features(symbol, ts desc);
create table if not exists ingest_runs (
  id integer primary key autoincrement, started_at text not null, finished_at text,
  status text not null, rows integer not null default 0, error text
);
"""


def connect(path: Path | str | None = None) -> sqlite3.Connection:
    db = Path(path or DB_PATH)
    db.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(db, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("pragma journal_mode=wal")
    con.execute("pragma busy_timeout=30000")
    con.executescript(SCHEMA)
    return con


def upsert_instruments(rows: Iterable[dict[str, Any]], path: Path | str | None = None) -> int:
    rows = list(rows)
    if not rows:
        return 0
    with closing(connect(path)) as con, con:
        con.executemany(
            """insert into instruments(venue,symbol,asset_class,base,quote,updated_at)
               values(:venue,:symbol,:asset_class,:base,:quote,:updated_at)
               on conflict(venue,symbol) do update set asset_class=excluded.asset_class,
                 base=excluded.base, quote=excluded.quote, updated_at=excluded.updated_at""",
            rows,
        )
    return len(rows)


def upsert_bars(rows: Iterable[dict[str, Any]], path: Path | str | None = None) -> int:
    rows = list(rows)
    if not rows:
        return 0
    with closing(connect(path)) as con, con:
        con.executemany(
            """insert into bars(venue,symbol,timeframe,ts,open,high,low,close,volume,trades,source,ingested_at)
               values(:venue,:symbol,:timeframe,:ts,:open,:high,:low,:close,:volume,:trades,:source,:ingested_at)
               on conflict(venue,symbol,timeframe,ts) do update set
                 open=excluded.open, high=excluded.high, low=excluded.low, close=excluded.close,
                 volume=excluded.volume, trades=excluded.trades, source=excluded.source,
                 ingested_at=excluded.ingested_at""",
            rows,
        )
    return len(rows)


def upsert_funding(rows: Iterable[dict[str, Any]], path: Path | str | None = None) -> int:
    rows = list(rows)
    if not rows:
        return 0
    with closing(connect(path)) as con, con:
        con.executemany(
            """insert into funding(venue,symbol,ts,rate,mark_price,oracle_price,open_interest,day_volume,premium,source)
               values(:venue,:symbol,:ts,:rate,:mark_price,:oracle_price,:open_interest,:day_volume,:premium,:source)
               on conflict(venue,symbol,ts) do update set
                 rate=excluded.rate, mark_price=excluded.mark_price, oracle_price=excluded.oracle_price,
                 open_interest=excluded.open_interest, day_volume=excluded.day_volume, premium=excluded.premium""",
            rows,
        )
    return len(rows)


def upsert_marks(rows: Iterable[dict[str, Any]], path: Path | str | None = None) -> int:
    rows = list(rows)
    if not rows:
        return 0
    with closing(connect(path)) as con, con:
        con.executemany(
            """insert into marks(venue,symbol,ts,price,source) values(:venue,:symbol,:ts,:price,:source)
               on conflict(venue,symbol,ts) do update set price=excluded.price, source=excluded.source""",
            rows,
        )
    return len(rows)


def upsert_macro(rows: Iterable[dict[str, Any]], path: Path | str | None = None) -> int:
    rows = list(rows)
    if not rows:
        return 0
    with closing(connect(path)) as con, con:
        con.executemany(
            """insert into macro(series,ts,value,source) values(:series,:ts,:value,:source)
               on conflict(series,ts) do update set value=excluded.value, source=excluded.source""",
            rows,
        )
    return len(rows)


def upsert_features(rows: Iterable[dict[str, Any]], path: Path | str | None = None) -> int:
    rows = list(rows)
    if not rows:
        return 0
    with closing(connect(path)) as con, con:
        con.executemany(
            """insert into features(symbol,timeframe,ts,feature,value,version)
               values(:symbol,:timeframe,:ts,:feature,:value,:version)
               on conflict(symbol,timeframe,ts,feature) do update set value=excluded.value, version=excluded.version""",
            rows,
        )
    return len(rows)


def record_run(started: str, status: str, rows: int = 0, error: str | None = None,
               finished: str | None = None, path: Path | str | None = None) -> None:
    with closing(connect(path)) as con, con:
        con.execute(
            "insert into ingest_runs(started_at,finished_at,status,rows,error) values(?,?,?,?,?)",
            (started, finished, status, rows, error),
        )


def latest_mark(symbol: str, path: Path | str | None = None) -> float | None:
    """A mark for a desk symbol, trying the common venue spellings."""
    names = [symbol, symbol.upper(), symbol + "-USD", symbol + "USDT", symbol.replace("-USD", ""), symbol.replace("-USD", "USDT"), symbol.upper().replace("USDT", "")]
    with closing(connect(path)) as con:
        for name in dict.fromkeys(names):
            row = con.execute(
                "select price from marks where symbol=? order by ts desc limit 1", (name,)
            ).fetchone()
            if row:
                return float(row["price"])
            row = con.execute(
                "select close from bars where symbol=? order by ts desc limit 1", (name,)
            ).fetchone()
            if row:
                return float(row["close"])
    return None


def coverage(path: Path | str | None = None) -> dict[str, Any]:
    with closing(connect(path)) as con:
        bars = [dict(r) for r in con.execute(
            """select symbol,timeframe,count(*) as bars,min(ts) as first_ts,max(ts) as last_ts,
                      count(distinct source) as sources from bars group by symbol,timeframe
               order by symbol,timeframe"""
        )]
        counts = {table: con.execute(f"select count(*) from {table}").fetchone()[0]
                  for table in ("instruments", "bars", "funding", "marks", "macro", "features")}
        last = con.execute(
            "select started_at,finished_at,status,rows,error from ingest_runs order by id desc limit 1"
        ).fetchone()
        return {"counts": counts, "bars": bars, "last_run": dict(last) if last else None}


def latest_features(symbol: str | None = None, limit: int = 100,
                    path: Path | str | None = None) -> list[dict[str, Any]]:
    with closing(connect(path)) as con:
        if symbol:
            rows = con.execute(
                "select symbol,timeframe,ts,feature,value,version from features where symbol=? "
                "order by ts desc, feature limit ?", (symbol, limit)
            ).fetchall()
        else:
            rows = con.execute(
                "select symbol,timeframe,ts,feature,value,version from features "
                "order by ts desc, symbol, feature limit ?", (limit,)
            ).fetchall()
        return [dict(r) for r in rows]
