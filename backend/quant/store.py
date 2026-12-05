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
create table if not exists derivatives (
  venue text not null, symbol text not null, ts integer not null,
  funding_rate real, funding_next integer, mark_price real, index_price real,
  oracle_price real, open_interest real, open_interest_value real,
  basis real, basis_pct real, day_volume real, source text not null,
  primary key (venue, symbol, ts)
);
create index if not exists derivatives_lookup on derivatives(symbol, ts desc);
create table if not exists trades (
  venue text not null, symbol text not null, ts integer not null, tid text not null,
  price real not null, size real not null, side text not null, source text not null,
  primary key (venue, symbol, tid)
);
create index if not exists trades_lookup on trades(symbol, ts desc);
create table if not exists orderbook (
  venue text not null, symbol text not null, ts integer not null,
  bid real, ask real, mid real, spread real, spread_bps real,
  bid_depth real, ask_depth real, levels integer, source text not null,
  primary key (venue, symbol, ts)
);
create index if not exists orderbook_lookup on orderbook(symbol, ts desc);
create table if not exists options (
  venue text not null, symbol text not null, expiry text not null, strike real not null,
  kind text not null, ts integer not null, iv real, mark_price real,
  open_interest real, volume real, underlying real, source text not null,
  primary key (venue, symbol, expiry, strike, kind)
);
create index if not exists options_lookup on options(symbol, expiry, strike);
create table if not exists onchain (
  metric text not null, entity text not null, ts text not null, value real not null,
  source text not null, primary key (metric, entity, ts)
);
create index if not exists onchain_lookup on onchain(metric, entity, ts desc);
create table if not exists filings (
  symbol text not null, source text not null, form text not null, filed text not null,
  accession text not null default '', cik text, title text, url text,
  primary key (symbol, source, form, filed, accession)
);
create index if not exists filings_lookup on filings(symbol, filed desc);
create table if not exists ingest_runs (
  id integer primary key autoincrement, started_at text not null, finished_at text,
  status text not null, rows integer not null default 0, error text
);
"""

# The optional columns of the P0-P4 tables, so a provider that leaves one out
# lands as NULL instead of failing the whole batch on a missing dict key.
TRADE_COLUMNS = ("venue", "symbol", "ts", "tid", "price", "size", "side", "source")
DERIVATIVE_COLUMNS = ("venue", "symbol", "ts", "funding_rate", "funding_next", "mark_price",
                      "index_price", "oracle_price", "open_interest", "open_interest_value",
                      "basis", "basis_pct", "day_volume", "source")
ORDERBOOK_COLUMNS = ("venue", "symbol", "ts", "bid", "ask", "mid", "spread", "spread_bps",
                     "bid_depth", "ask_depth", "levels", "source")
OPTION_COLUMNS = ("venue", "symbol", "expiry", "strike", "kind", "ts", "iv", "mark_price",
                  "open_interest", "volume", "underlying", "source")
ONCHAIN_COLUMNS = ("metric", "entity", "ts", "value", "source")
FILING_COLUMNS = ("symbol", "source", "form", "filed", "accession", "cik", "title", "url")


def _complete(rows: list[dict[str, Any]], columns: tuple[str, ...]) -> list[dict[str, Any]]:
    return [{column: row.get(column) for column in columns} for row in rows]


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


def upsert_derivatives(rows: Iterable[dict[str, Any]], path: Path | str | None = None) -> int:
    rows = _complete(list(rows), DERIVATIVE_COLUMNS)
    if not rows:
        return 0
    with closing(connect(path)) as con, con:
        con.executemany(
            """insert into derivatives(venue,symbol,ts,funding_rate,funding_next,mark_price,
                 index_price,oracle_price,open_interest,open_interest_value,basis,basis_pct,
                 day_volume,source)
               values(:venue,:symbol,:ts,:funding_rate,:funding_next,:mark_price,:index_price,
                 :oracle_price,:open_interest,:open_interest_value,:basis,:basis_pct,
                 :day_volume,:source)
               on conflict(venue,symbol,ts) do update set
                 funding_rate=excluded.funding_rate, funding_next=excluded.funding_next,
                 mark_price=excluded.mark_price, index_price=excluded.index_price,
                 oracle_price=excluded.oracle_price, open_interest=excluded.open_interest,
                 open_interest_value=excluded.open_interest_value, basis=excluded.basis,
                 basis_pct=excluded.basis_pct, day_volume=excluded.day_volume,
                 source=excluded.source""",
            rows,
        )
    return len(rows)


def upsert_trades(rows: Iterable[dict[str, Any]], path: Path | str | None = None) -> int:
    rows = _complete(list(rows), TRADE_COLUMNS)
    if not rows:
        return 0
    with closing(connect(path)) as con, con:
        con.executemany(
            """insert into trades(venue,symbol,ts,tid,price,size,side,source)
               values(:venue,:symbol,:ts,:tid,:price,:size,:side,:source)
               on conflict(venue,symbol,tid) do nothing""", rows)
    return len(rows)


def upsert_orderbook(rows: Iterable[dict[str, Any]], path: Path | str | None = None) -> int:
    rows = _complete(list(rows), ORDERBOOK_COLUMNS)
    if not rows:
        return 0
    with closing(connect(path)) as con, con:
        con.executemany(
            """insert into orderbook(venue,symbol,ts,bid,ask,mid,spread,spread_bps,
                 bid_depth,ask_depth,levels,source)
               values(:venue,:symbol,:ts,:bid,:ask,:mid,:spread,:spread_bps,
                 :bid_depth,:ask_depth,:levels,:source)
               on conflict(venue,symbol,ts) do update set
                 bid=excluded.bid, ask=excluded.ask, mid=excluded.mid, spread=excluded.spread,
                 spread_bps=excluded.spread_bps, bid_depth=excluded.bid_depth,
                 ask_depth=excluded.ask_depth, levels=excluded.levels, source=excluded.source""",
            rows,
        )
    return len(rows)


def upsert_options(rows: Iterable[dict[str, Any]], path: Path | str | None = None) -> int:
    rows = _complete(list(rows), OPTION_COLUMNS)
    if not rows:
        return 0
    with closing(connect(path)) as con, con:
        con.executemany(
            """insert into options(venue,symbol,expiry,strike,kind,ts,iv,mark_price,
                 open_interest,volume,underlying,source)
               values(:venue,:symbol,:expiry,:strike,:kind,:ts,:iv,:mark_price,
                 :open_interest,:volume,:underlying,:source)
               on conflict(venue,symbol,expiry,strike,kind) do update set
                 ts=excluded.ts, iv=excluded.iv, mark_price=excluded.mark_price,
                 open_interest=excluded.open_interest, volume=excluded.volume,
                 underlying=excluded.underlying, source=excluded.source""",
            rows,
        )
    return len(rows)


def upsert_onchain(rows: Iterable[dict[str, Any]], path: Path | str | None = None) -> int:
    rows = _complete(list(rows), ONCHAIN_COLUMNS)
    if not rows:
        return 0
    with closing(connect(path)) as con, con:
        con.executemany(
            """insert into onchain(metric,entity,ts,value,source)
               values(:metric,:entity,:ts,:value,:source)
               on conflict(metric,entity,ts) do update set value=excluded.value,
                 source=excluded.source""",
            rows,
        )
    return len(rows)


def upsert_filings(rows: Iterable[dict[str, Any]], path: Path | str | None = None) -> int:
    rows = _complete(list(rows), FILING_COLUMNS)
    if not rows:
        return 0
    with closing(connect(path)) as con, con:
        con.executemany(
            """insert into filings(symbol,source,form,filed,accession,cik,title,url)
               values(:symbol,:source,:form,:filed,:accession,:cik,:title,:url)
               on conflict(symbol,source,form,filed,accession) do update set
                 cik=excluded.cik, title=excluded.title, url=excluded.url""",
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
    names = [symbol, symbol.upper(), symbol + "-USD", symbol + "USDT", symbol.replace("-USD", ""),
             symbol.replace("-USD", "USDT"), symbol.upper().replace("USDT", "")]
    if symbol.upper().endswith("USDT"):
        names.append(symbol[:-4] + "-USD")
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


def health(path: Path | str | None = None, stale_seconds: int = 0) -> dict[str, Any]:
    """Per-symbol freshness with a threshold appropriate to each timeframe."""
    now = int(__import__("time").time())
    thresholds = {"1m": 300, "5m": 900, "15m": 1800, "1h": 7200, "1d": 172800}
    with closing(connect(path)) as con:
        rows = [dict(r) for r in con.execute(
            """select symbol,timeframe,count(*) as bars,max(ts) as last_ts
               from bars group by symbol,timeframe order by symbol,timeframe"""
        )]
    for row in rows:
        threshold = int(stale_seconds or thresholds.get(row["timeframe"], 7200))
        row["age_seconds"] = now - int(row["last_ts"] or 0)
        row["stale_seconds"] = threshold
        row["stale"] = row["age_seconds"] > threshold
    return {"now": now, "stale_seconds": stale_seconds or 0,
            "stale": sum(1 for row in rows if row["stale"]), "feeds": rows}


def coverage(path: Path | str | None = None) -> dict[str, Any]:
    with closing(connect(path)) as con:
        bars = [dict(r) for r in con.execute(
            """select symbol,timeframe,count(*) as bars,min(ts) as first_ts,max(ts) as last_ts,
                      count(distinct source) as sources from bars group by symbol,timeframe
               order by symbol,timeframe"""
        )]
        counts = {table: con.execute(f"select count(*) from {table}").fetchone()[0]
                  for table in ("instruments", "bars", "funding", "marks", "macro", "features",
                                "derivatives", "orderbook", "options", "onchain", "filings")}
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


def latest_macro(series: str, limit: int = 100,
                 path: Path | str | None = None) -> list[dict[str, Any]]:
    with closing(connect(path)) as con:
        rows = con.execute(
            "select series,ts,value,source from macro where series=? order by ts desc limit ?",
            (series, limit),
        ).fetchall()
        return [dict(r) for r in rows]


def latest_derivatives(symbol: str | None = None, venue: str | None = None, limit: int = 200,
                       path: Path | str | None = None) -> list[dict[str, Any]]:
    where, args = [], []
    if symbol:
        where.append("symbol=?")
        args.append(symbol)
    if venue:
        where.append("venue=?")
        args.append(venue)
    clause = f" where {' and '.join(where)}" if where else ""
    with closing(connect(path)) as con:
        rows = con.execute(
            "select venue,symbol,ts,funding_rate,funding_next,mark_price,index_price,"
            "oracle_price,open_interest,open_interest_value,basis,basis_pct,day_volume,source "
            f"from derivatives{clause} order by ts desc, venue limit ?", (*args, limit),
        ).fetchall()
        return [dict(r) for r in rows]


def latest_orderbook(symbol: str | None = None, limit: int = 200,
                     path: Path | str | None = None) -> list[dict[str, Any]]:
    with closing(connect(path)) as con:
        if symbol:
            rows = con.execute(
                "select venue,symbol,ts,bid,ask,mid,spread,spread_bps,bid_depth,ask_depth,"
                "levels,source from orderbook where symbol=? order by ts desc, venue limit ?",
                (symbol, limit),
            ).fetchall()
        else:
            rows = con.execute(
                "select venue,symbol,ts,bid,ask,mid,spread,spread_bps,bid_depth,ask_depth,"
                "levels,source from orderbook order by ts desc, venue limit ?", (limit,),
            ).fetchall()
        return [dict(r) for r in rows]


def latest_options(symbol: str | None = None, expiry: str | None = None, limit: int = 200,
                   path: Path | str | None = None) -> list[dict[str, Any]]:
    where, args = [], []
    if symbol:
        where.append("symbol=?")
        args.append(symbol)
    if expiry:
        where.append("expiry=?")
        args.append(expiry)
    clause = f" where {' and '.join(where)}" if where else ""
    with closing(connect(path)) as con:
        rows = con.execute(
            "select venue,symbol,expiry,strike,kind,ts,iv,mark_price,open_interest,volume,"
            f"underlying,source from options{clause} order by ts desc, expiry, strike limit ?",
            (*args, limit),
        ).fetchall()
        return [dict(r) for r in rows]


def latest_onchain(metric: str | None = None, entity: str | None = None, limit: int = 200,
                   path: Path | str | None = None) -> list[dict[str, Any]]:
    where, args = [], []
    if metric:
        where.append("metric=?")
        args.append(metric)
    if entity:
        where.append("entity=?")
        args.append(entity)
    clause = f" where {' and '.join(where)}" if where else ""
    with closing(connect(path)) as con:
        rows = con.execute(
            "select metric,entity,ts,value,source from onchain"
            f"{clause} order by ts desc, metric, entity limit ?", (*args, limit),
        ).fetchall()
        return [dict(r) for r in rows]


def latest_filings(symbol: str | None = None, limit: int = 100,
                   path: Path | str | None = None) -> list[dict[str, Any]]:
    with closing(connect(path)) as con:
        if symbol:
            rows = con.execute(
                "select symbol,source,form,filed,accession,cik,title,url from filings "
                "where symbol=? order by filed desc limit ?", (symbol, limit),
            ).fetchall()
        else:
            rows = con.execute(
                "select symbol,source,form,filed,accession,cik,title,url from filings "
                "order by filed desc limit ?", (limit,),
            ).fetchall()
        return [dict(r) for r in rows]
