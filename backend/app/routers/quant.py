"""Read-only API over the quant store."""

from __future__ import annotations

from fastapi import APIRouter, Query

from quant import store

router = APIRouter(prefix="/api/quant", tags=["quant"])


@router.get("/status")
def status() -> dict:
    data = store.coverage()
    return {
        "available": data["counts"]["bars"] > 0,
        "db": str(store.DB_PATH),
        "counts": data["counts"],
        "last_run": data["last_run"],
    }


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
