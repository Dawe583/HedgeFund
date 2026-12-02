"""REST endpoints for market prices: quotes, ISIN resolution, and refreshing a
holding's unit price from the live quote.

These reach external services (Yahoo via yfinance, OpenFIGI) at request time, so
a failure returns 502 with a clear message rather than crashing.
"""

from __future__ import annotations

import datetime
import math

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app import crud, fx, models, prices, schemas
from app.database import get_db
from app.routers.deps import get_or_404, holding_read

router = APIRouter(prefix="/api", tags=["prices"])


@router.get("/fx/rates", response_model=list[schemas.FxRateRead])
def get_fx_rates(
    refresh: bool = False, db: Session = Depends(get_db)
) -> list[schemas.FxRateRead]:
    """The ECB reference rates in force today against the base (units per 1
    base): the latest published day, asked for at most once a day. Empty until
    the first successful fetch; ?refresh=true asks again. Each row names its
    base and its day, so a rate is never a bare number here either."""
    base = fx.base_currency(db)
    rates = fx.rates_on(db, base, datetime.date.today().isoformat(), refresh=refresh)
    day = next(iter(rates.values()))["as_of"] if rates else None
    return crud.get_fx_rate_rows(db, base, day) if day else []


# The reference markets the trading desk reads against: crypto, metals, the
# dollar and US equity.
MARKET_WATCH: tuple[tuple[str, str], ...] = (
    ("BTC-USD", "Bitcoin"),
    ("ETH-USD", "Ether"),
    ("GC=F", "Gold"),
    ("SI=F", "Silver"),
    ("DX-Y.NYB", "Dollar index"),
    ("^GSPC", "S&P 500"),
    ("^NDX", "Nasdaq 100"),
    ("EURUSD=X", "EUR/USD"),
)


def _watch_row(symbol: str, label: str, rows: list[tuple[str, float]]) -> schemas.WatchQuote:
    closes = [c for _, c in rows if c > 0]
    if not closes:
        return schemas.WatchQuote(symbol=symbol, label=label)
    days = [datetime.date.fromisoformat(d) for d, _ in rows]
    weekends = any(d.weekday() >= 5 for d in days)
    log_r = [math.log(b / a) for a, b in zip(closes, closes[1:])][-30:]
    vol = None
    if len(log_r) >= 10:
        mean = sum(log_r) / len(log_r)
        var = sum((r - mean) ** 2 for r in log_r) / (len(log_r) - 1)
        vol = math.sqrt(var) * math.sqrt(365 if weekends else 252) * 100
    pct = lambda a, b: (b / a - 1) * 100  # noqa: E731
    return schemas.WatchQuote(
        symbol=symbol,
        label=label,
        price=round(closes[-1], 4),
        as_of=days[-1],
        change_pct=round(pct(closes[-2], closes[-1]), 3) if len(closes) >= 2 else None,
        return_1m_pct=round(pct(closes[-22], closes[-1]), 3) if len(closes) >= 22 else None,
        vol_30d_pct=round(vol, 2) if vol is not None else None,
        history=[round(c, 4) for c in closes[-60:]],
    )


@router.get("/prices/watch", response_model=list[schemas.WatchQuote])
def get_market_watch() -> list[schemas.WatchQuote]:
    """The desk's reference markets: last close, day change, one-month return,
    30-day realized volatility and a 60-close sparkline, from one batch call.

    No parameters on purpose: the read-only Vercel snapshot publishes every
    parameterless GET, so this is what lets the hosted desk show prices too.
    A symbol the market did not price comes back with nulls; a market that did
    not answer at all is a 503, like the single quote."""
    try:
        histories = prices.get_close_histories([symbol for symbol, _ in MARKET_WATCH])
    except prices.PriceError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
        )
    return [_watch_row(symbol, label, histories.get(symbol, [])) for symbol, label in MARKET_WATCH]


@router.get("/prices/quote", response_model=schemas.PriceQuote)
def get_quote(
    symbol: str = Query(..., min_length=1),
    on: datetime.date | None = Query(
        default=None,
        description="Close on/just before this date, for recording a past purchase",
    ),
    db: Session = Depends(get_db),
) -> schemas.PriceQuote:
    """Price for a Yahoo symbol (e.g. VWCE.MI, AAPL, BTC-EUR): the latest
    close, or the close on a given date when `on` is passed — which is what
    turns backfilling an old purchase into typing a date and a quantity.

    A dated close comes back without a currency from the market, and the
    currency it is in is exactly what a ledger entry has to state. A listing's
    currency does not change, so the one the price cache has learned for the
    symbol is given with it; a symbol nothing has priced yet has none to give."""
    try:
        if on is not None:
            quote = prices.get_price_on(symbol, on)
            cached = crud.get_cached_prices(db, [quote["symbol"]]).get(quote["symbol"], {})
            return {**quote, "currency": cached.get("currency")}
        return prices.get_quote(symbol, fx.base_currency(db))
    except prices.NoCloseYet as exc:
        # 404, and neither of the two below: the market answered and the symbol
        # is fine — that day's close is what does not exist (yet). It used to be
        # a 200 carrying a null price, which left the form's price box empty
        # with nothing said, and an empty box reads like a broken ticker.
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except prices.MarketUnreachable as exc:
        # 503, not 502: "nobody answered" is a different answer from "that
        # symbol is wrong", and a client that cannot tell them apart will
        # tell someone to correct a ticker that was right.
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
        )
    except prices.PriceError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc))


@router.get("/prices/listing-currencies", response_model=dict[str, str])
def get_listing_currencies(db: Session = Depends(get_db)) -> dict[str, str]:
    """{symbol: currency} for every listing whose trading currency is known,
    from the price cache alone — no market call. What a ledger form proposes as
    the currency of a price, before anyone has typed one."""
    return crud.get_listing_currencies(db)


@router.get("/prices/resolve", response_model=list[schemas.IsinSuggestion])
def resolve_isin(isin: str = Query(..., min_length=1)) -> list[schemas.IsinSuggestion]:
    """Suggest tickers for an ISIN (you may need to add a Yahoo suffix like .MI)."""
    try:
        return prices.resolve_isin(isin)
    except prices.MarketUnreachable as exc:
        # 503, not 502: "nobody answered" is a different answer from "that
        # symbol is wrong", and a client that cannot tell them apart will
        # tell someone to correct a ticker that was right.
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
        )
    except prices.PriceError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc))


@router.post(
    "/holdings/{holding_id}/refresh-price", response_model=schemas.HoldingRead
)
def refresh_holding_price(
    holding_id: int, db: Session = Depends(get_db)
) -> schemas.HoldingRead:
    """Fetch the live quote for a holding's symbol and update its unit price
    (recomputing value if the holding is quantity-based)."""
    holding = get_or_404(db, models.Holding, holding_id)
    if not holding.symbol:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This holding has no symbol/ticker to fetch a price for",
        )
    try:
        quote = prices.get_quote(holding.symbol, fx.base_currency(db))
    except prices.MarketUnreachable as exc:
        # 503, not 502: "nobody answered" is a different answer from "that
        # symbol is wrong", and a client that cannot tell them apart will
        # tell someone to correct a ticker that was right.
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
        )
    except prices.PriceError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc))
    return holding_read(
        db, crud.set_holding_price(db, holding, quote["price"])
    )
