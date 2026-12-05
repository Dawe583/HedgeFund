"""Read-only API over the quant store.

Every handler answers from SQLite and nothing else: no provider is called, no
path or key leaves the process, and each list is capped by its own `limit`.
"""

from __future__ import annotations

from fastapi import APIRouter, Query

from quant import correlation, providers, store

router = APIRouter(prefix="/api/quant", tags=["quant"])


@router.get("/status")
def status() -> dict:
    data = store.coverage()
    return {
        "available": data["counts"]["bars"] > 0,
        "counts": data["counts"],
        "last_run": data["last_run"],
        # A closed feed is said to be closed, so an empty table is not read
        # as "nothing happened".
        "unavailable": providers.unavailable_features(),
    }


@router.get("/health")
def health(stale_seconds: int = Query(0, ge=0, le=86400)) -> dict:
    return store.health(stale_seconds=stale_seconds)


@router.get("/coverage")
def coverage() -> dict:
    return store.coverage()


@router.get("/bars")
def bars(symbol: str = Query(..., min_length=1, max_length=32),
         timeframe: str = Query("1d", pattern="^(1m|5m|15m|1h|1d)$"),
         limit: int = Query(200, ge=1, le=2000)) -> dict:
    with store.connect() as con:
        rows = con.execute(
            "select ts,open,high,low,close,volume,source from bars "
            "where symbol=? and timeframe=? order by ts desc limit ?",
            (symbol, timeframe, limit),
        ).fetchall()
    return {"symbol": symbol, "timeframe": timeframe, "bars": [dict(r) for r in reversed(rows)]}


@router.get("/correlation")
def correlation_matrix(timeframe: str = Query("1h", pattern="^(1m|5m|15m|1h|1d)$"),
                       window: int = Query(168, ge=20, le=1000),
                       limit: int = Query(20, ge=2, le=50)) -> dict:
    return correlation.matrix(timeframe=timeframe, window=window, limit=limit)


@router.get("/cross-section")
def cross_section(timeframe: str = Query("1h", pattern="^(1m|5m|15m|1h|1d)$")) -> dict:
    with store.connect() as con:
        rows = con.execute(
            """select f.symbol,f.ts,f.feature,f.value from features f
               join (select symbol,max(ts) as ts from features
                     where timeframe=? and feature like 'xs_%' group by symbol) x
                 on f.symbol=x.symbol and f.ts=x.ts
               where f.timeframe=? and f.feature like 'xs_%' order by f.feature,f.value desc""",
            (timeframe, timeframe),
        ).fetchall()
    return {"timeframe": timeframe, "rows": [dict(row) for row in rows]}


@router.get("/features")
def features(symbol: str | None = Query(None, max_length=32),
             limit: int = Query(100, ge=1, le=1000)) -> dict:
    return {"features": store.latest_features(symbol, limit)}


@router.get("/marks")
def marks(symbol: str = Query(..., min_length=1, max_length=32)) -> dict:
    price = store.latest_mark(symbol)
    return {"symbol": symbol, "price": price}


@router.get("/macro")
def macro(series: str | None = Query(None, max_length=32),
          limit: int = Query(100, ge=1, le=1000)) -> dict:
    with store.connect() as con:
        if series:
            rows = con.execute(
                "select series,ts,value,source from macro where series=? order by ts desc limit ?",
                (series, limit),
            ).fetchall()
        else:
            rows = con.execute(
                "select series,ts,value,source from macro order by ts desc limit ?", (limit,)
            ).fetchall()
    return {"macro": [dict(r) for r in rows]}


@router.get("/derivatives")
def derivatives(symbol: str | None = Query(None, max_length=32),
                venue: str | None = Query(None, max_length=16),
                limit: int = Query(200, ge=1, le=1000)) -> dict:
    return {"derivatives": store.latest_derivatives(symbol, venue, limit)}


@router.get("/trades")
def trades(symbol: str = Query(..., min_length=1, max_length=32),
           limit: int = Query(100, ge=1, le=1000)) -> dict:
    with store.connect() as con:
        rows = con.execute(
            "select ts,tid,price,size,side,source from trades where symbol=? order by ts desc limit ?",
            (symbol, limit),
        ).fetchall()
    return {"symbol": symbol, "rows": [dict(row) for row in rows]}


@router.get("/orderbook")
def orderbook(symbol: str | None = Query(None, max_length=32),
              limit: int = Query(200, ge=1, le=1000)) -> dict:
    return {"orderbook": store.latest_orderbook(symbol, limit)}


@router.get("/options")
def options(symbol: str | None = Query(None, max_length=32),
            expiry: str | None = Query(None, max_length=10),
            limit: int = Query(200, ge=1, le=1000)) -> dict:
    return {"options": store.latest_options(symbol, expiry, limit)}


@router.get("/onchain")
def onchain(metric: str | None = Query(None, max_length=32),
            entity: str | None = Query(None, max_length=64),
            limit: int = Query(200, ge=1, le=1000)) -> dict:
    return {"onchain": store.latest_onchain(metric, entity, limit)}


@router.get("/filings")
def filings(symbol: str | None = Query(None, max_length=32),
            limit: int = Query(100, ge=1, le=500)) -> dict:
    return {"filings": store.latest_filings(symbol, limit)}
