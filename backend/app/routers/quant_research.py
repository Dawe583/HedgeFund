"""Research API over the quant store: point-in-time dataset and backtests.

Every endpoint is a reader of `quant_data.db` (the POST persists a backtest
run in the store's own table) and none of them touch the desk, the ledger or an
order path. Bounds are enforced at this boundary so a request cannot ask for an
unbounded scan.

This router is deliberately NOT registered in app.main — integration mounts it.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from quant import backtest, dataset, paper_shadow

router = APIRouter(prefix="/api/quant", tags=["quant-research"])

TIMEFRAME = "^(1m|5m|15m|1h|1d)$"


class BacktestSpec(BaseModel):
    symbol: str = Field(min_length=1, max_length=32)
    timeframe: str = Field("1d", pattern=TIMEFRAME)
    train: int = Field(backtest.DEFAULT_TRAIN, ge=backtest.MIN_TRAIN, le=5000)
    test: int = Field(backtest.DEFAULT_TEST, ge=backtest.MIN_TEST, le=2000)
    fee_bps: float = Field(backtest.DEFAULT_FEE_BPS, ge=0, le=100)
    slippage_bps: float = Field(backtest.DEFAULT_SLIPPAGE_BPS, ge=0, le=100)
    lookback: int = Field(backtest.DEFAULT_LOOKBACK, ge=1, le=60)
    as_of: int | None = Field(None, ge=0)


def _peers(peers: str | None) -> list[str]:
    if not peers:
        return []
    return [name.strip() for name in peers.split(",")
            if name.strip()][:dataset.MAX_PEERS]


@router.get("/dataset")
def point_in_time_dataset(
    symbol: str = Query(..., min_length=1, max_length=32),
    timeframe: str = Query("1d", pattern=TIMEFRAME),
    limit: int = Query(200, ge=1, le=dataset.MAX_ROWS),
    as_of: int | None = Query(None, ge=0),
    peers: str | None = Query(None, max_length=96),
) -> dict:
    return dataset.build(symbol, timeframe, as_of=as_of, limit=limit, peers=_peers(peers))


@router.get("/features/latest")
def latest_features(
    symbol: str = Query(..., min_length=1, max_length=32),
    timeframe: str = Query("1d", pattern=TIMEFRAME),
    peers: str | None = Query(None, max_length=96),
) -> dict:
    return dataset.latest(symbol, timeframe, peers=_peers(peers))


@router.get("/backtests")
def backtests(symbol: str | None = Query(None, max_length=32),
              limit: int = Query(50, ge=1, le=200)) -> dict:
    return {"runs": backtest.list_runs(symbol=symbol, limit=limit)}


@router.post("/backtests")
def create_backtest(spec: BacktestSpec) -> dict:
    try:
        return backtest.run(
            spec.symbol, spec.timeframe, train=spec.train, test=spec.test,
            fee_bps=spec.fee_bps, slippage_bps=spec.slippage_bps,
            lookback=spec.lookback, as_of=spec.as_of,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/shadow")
def shadow(run_id: int | None = Query(None, ge=1),
           symbol: str | None = Query(None, max_length=32),
           book: str = Query("main", pattern="^(main|crypto)$")) -> dict:
    return paper_shadow.compare(run_id=run_id, symbol=symbol, book=book)
