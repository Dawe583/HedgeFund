"""Storage helpers — candle persistence + queries used by API and bots."""

import datetime as dt
import logging

import pandas as pd
from sqlalchemy import case, delete, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from trading.models import Candle, OrderFlowBar, make_engine, make_session_factory

log = logging.getLogger(__name__)


def _ts(value) -> int:
    """Normalize any datetime (naive=UTC or aware) to epoch seconds."""
    if isinstance(value, dt.datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=dt.UTC)
        return int(value.timestamp())
    return int(pd.Timestamp(value).timestamp())


def _insert_stmt(session: Session, model=Candle):
    bind = session.get_bind()
    if bind is not None and hasattr(bind, "dialect") and bind.dialect.name == "postgresql":
        return pg_insert(model)
    return sqlite_insert(model)


def upsert_candles(
    session: Session,
    symbol: str,
    timeframe: str,
    rows: list[dict],
    *,
    venue: str,
    instrument_type: str,
) -> int:
    """Idempotent candle write; returns number of new rows inserted.

    Conflict-safe: concurrent writers (WS stream + periodic backfill + API
    one-shots) insert with ON CONFLICT DO NOTHING, so duplicates can never
    raise. Falls back to per-row skip on dialects without upsert support.

    `venue` and `instrument_type` are required keywords (analysis F-3): the
    writer is the only place that knows which tape the rows came from — a
    default would be exactly the silent identity loss this schema exists to
    end. Rows may also carry per-row 'venue'/'instrument_type' keys, which
    win — a mixed batch keeps its own provenance.
    """
    if not rows:
        return 0
    fresh = [
        {
            "symbol": symbol,
            "timeframe": timeframe,
            "venue": r.get("venue") or venue,
            "instrument_type": r.get("instrument_type") or instrument_type,
            "open_time": r["open_time"],
            "open": r["open"],
            "high": r["high"],
            "low": r["low"],
            "close": r["close"],
            "volume": r["volume"],
        }
        for r in rows
    ]
    # SQLite caps a statement at ~999 bound variables — 10 columns per row,
    # so chunk multi-row inserts well below the limit.
    chunk_size = 90
    inserted = 0
    for i in range(0, len(fresh), chunk_size):
        chunk = fresh[i : i + chunk_size]
        try:
            stmt = (
                _insert_stmt(session)
                .values(chunk)
                .on_conflict_do_nothing(index_elements=["symbol", "timeframe", "venue", "open_time"])
            )
            result = session.execute(stmt)
            session.commit()
            inserted += int(result.rowcount or 0)
        except (IntegrityError, NotImplementedError):
            session.rollback()
            inserted += _upsert_fallback(session, symbol, timeframe, chunk, venue=venue)
    return inserted


def _upsert_fallback(session: Session, symbol: str, timeframe: str, rows: list[dict], *, venue: str) -> int:
    """Dialects without upsert support: SELECT existing, insert only new rows."""
    # fallback: filter via SELECT then plain insert, skip duplicates
    min_ts = min(_ts(r["open_time"]) for r in rows)
    cutoff = dt.datetime.fromtimestamp(min_ts, dt.UTC)
    existing = {
        _ts(r[0])
        for r in session.execute(
            select(Candle.open_time).where(
                Candle.symbol == symbol,
                Candle.timeframe == timeframe,
                Candle.venue == venue,
                Candle.open_time >= cutoff,
            )
        ).all()
    }
    deduped = {r["open_time"]: r for r in rows}
    new_rows = [r for t, r in deduped.items() if _ts(t) not in existing]
    for r in new_rows:
        session.add(Candle(**r))
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
    return len(new_rows)


# The tape the desk actually trades (design: USD-M perpetuals on Binance).
# Resolution order when a read does not name its venue: an explicit venue
# wins; a sole stored venue is unambiguous; otherwise perp beats spot beats
# the legacy unlabelled rows — and the choice is recorded on the frame's
# attrs so provenance travels with the data instead of hiding in the call.
TRADING_VENUE = "binance-usdm"
VENUE_PREFERENCE = ("binance-usdm", "hyperliquid", "ccxt:binanceusdm", "binance", "yahoo", "")


def resolve_candle_venue(session, filters, *, venue: str | None = None) -> str | None:
    if venue is not None:
        return venue
    venues = [v for v in session.scalars(select(Candle.venue).where(*filters).distinct()) if v is not None]
    if not venues:
        return None
    if len(venues) == 1:
        return venues[0]
    chosen = min(venues, key=lambda v: VENUE_PREFERENCE.index(v) if v in VENUE_PREFERENCE else len(VENUE_PREFERENCE))
    log.warning("candles: resolved venues %s to %r by preference order", sorted(venues), chosen)
    return chosen


def load_candles_df(
    session,
    symbol: str,
    timeframe: str,
    chunk: int = 5000,
    *,
    venue: str | None = None,
    open_before: dt.datetime | None = None,
) -> pd.DataFrame:
    """Load candles ordered by time. Reads in keyset pages — large tables
    (40k+ rows of 1m) would otherwise die on managed-Postgres poolers that
    reset long-running single-result transfers. `open_before` is exclusive
    and also bounds venue discovery.

    Venue resolution: explicit `venue` selects exactly that tape. Without it,
    one stored venue is used unambiguously; several resolve by VENUE_PREFERENCE
    (perp truth first — the desk trades perps). The chosen venue and
    instrument type land in `frame.attrs['venue']`/`['instrument_type']` and
    a warning is logged whenever a choice had to be made — silent venue
    mixing is the failure mode this schema exists to end (analysis F-3).
    """
    filters = [Candle.symbol == symbol, Candle.timeframe == timeframe]
    if open_before is not None:
        filters.append(Candle.open_time < open_before)
    chosen = resolve_candle_venue(session, filters, venue=venue)
    frames: list[pd.DataFrame] = []
    last_ts: dt.datetime | None = None
    instrument_type = ""
    while True:
        q = (
            select(Candle)
            .where(*filters)
            .order_by(Candle.open_time)
        )
        if chosen is not None:
            q = q.where(Candle.venue == chosen)
        if last_ts is not None:
            q = q.where(Candle.open_time > last_ts)
        rows = session.execute(q.limit(chunk)).scalars().all()
        if not rows:
            break
        instrument_type = rows[-1].instrument_type or instrument_type
        frames.append(
            pd.DataFrame(
                [
                    {
                        "open_time": r.open_time,
                        "open": r.open,
                        "high": r.high,
                        "low": r.low,
                        "close": r.close,
                        "volume": r.volume,
                    }
                    for r in rows
                ]
            )
        )
        last_ts = rows[-1].open_time
        if len(rows) < chunk:
            break
    if not frames:
        return pd.DataFrame()
    out = pd.concat(frames, ignore_index=True).set_index("open_time")
    out.attrs["venue"] = chosen or ""
    out.attrs["instrument_type"] = instrument_type
    return out


def upsert_orderflow_bars(
    session: Session,
    symbol: str,
    timeframe: str,
    rows: list[dict],
    *,
    venue: str,
    instrument_type: str,
) -> int:
    """Idempotently write measured per-bar flow, preserving unknowns as NULL.

    A websocket observation can enrich a candle-staged row, so the upsert
    updates measured columns while never inventing signed flow for rows whose
    source did not observe trades.
    """
    if not rows:
        return 0
    from trading.models import OrderFlowBar

    fresh = [
        {
            "symbol": symbol,
            "timeframe": timeframe,
            "venue": r.get("venue") or venue,
            "instrument_type": r.get("instrument_type") or instrument_type,
            "open_time": r["open_time"],
            "volume": float(r.get("volume") or 0.0),
            "trade_count": r.get("trade_count"),
            "buy_volume": r.get("buy_volume"),
            "sell_volume": r.get("sell_volume"),
            "signed_volume": r.get("signed_volume"),
            "signed_coverage": r.get("signed_coverage"),
            "book_imbalance": r.get("book_imbalance"),
            "book_spread_bps": r.get("book_spread_bps"),
            "book_micro_skew_bps": r.get("book_micro_skew_bps"),
            "book_bid_depth": r.get("book_bid_depth"),
            "book_ask_depth": r.get("book_ask_depth"),
            "book_samples": int(r.get("book_samples") or 0),
            "source": r.get("source") or "",
        }
        for r in rows
    ]
    inserted = 0
    for i in range(0, len(fresh), 70):
        chunk = fresh[i:i + 70]
        stmt = _insert_stmt(session, OrderFlowBar).values(chunk)
        update = {}
        for key in (
            "volume", "trade_count", "buy_volume", "sell_volume", "signed_volume",
            "signed_coverage", "book_imbalance", "book_spread_bps", "book_micro_skew_bps", "book_bid_depth",
            "book_ask_depth", "book_samples", "source", "instrument_type",
        ):
            inserted_value = getattr(stmt.excluded, key)
            if key in {
                "buy_volume", "sell_volume", "signed_volume", "signed_coverage", "book_imbalance",
                "book_spread_bps", "book_micro_skew_bps", "book_bid_depth", "book_ask_depth",
            }:
                update[key] = case(
                    (inserted_value.isnot(None), inserted_value),
                    else_=getattr(OrderFlowBar, key),
                )
            else:
                update[key] = inserted_value
        try:
            result = session.execute(
                stmt.on_conflict_do_update(
                    index_elements=["symbol", "timeframe", "venue", "open_time"],
                    set_=update,
                )
            )
            session.commit()
            inserted += int(result.rowcount or 0)
        except (IntegrityError, NotImplementedError):
            session.rollback()
            for row in chunk:
                existing = session.scalar(
                    select(OrderFlowBar).where(
                        OrderFlowBar.symbol == row["symbol"],
                        OrderFlowBar.timeframe == row["timeframe"],
                        OrderFlowBar.venue == row["venue"],
                        OrderFlowBar.open_time == row["open_time"],
                    )
                )
                if existing is None:
                    session.add(OrderFlowBar(**row))
                    inserted += 1
                else:
                    for key, value in row.items():
                        if key in {"symbol", "timeframe", "venue", "open_time"}:
                            continue
                        if value is None and key in {
                            "buy_volume", "sell_volume", "signed_volume", "signed_coverage", "book_imbalance",
                            "book_spread_bps", "book_micro_skew_bps", "book_bid_depth", "book_ask_depth",
                        }:
                            continue
                        setattr(existing, key, value)
            session.commit()
    return inserted


def load_orderflow_df(
    session,
    symbol: str,
    timeframe: str,
    *,
    venue: str | None = None,
) -> pd.DataFrame:
    """Load measured flow rows for exactly the candle venue selected.

    Old research databases predate the table; absence means no measurement,
    not zero flow. The caller decides whether its strategy can honestly run
    without the signed columns.
    """
    from sqlalchemy import inspect
    from trading.models import OrderFlowBar

    if not inspect(session.get_bind()).has_table(OrderFlowBar.__tablename__):
        return pd.DataFrame()
    q = select(OrderFlowBar).where(
        OrderFlowBar.symbol == symbol,
        OrderFlowBar.timeframe == timeframe,
    )
    if venue is not None:
        q = q.where(OrderFlowBar.venue == venue)
    rows = session.execute(q.order_by(OrderFlowBar.open_time)).scalars().all()
    if not rows:
        return pd.DataFrame()
    out = pd.DataFrame(
        [
            {
                "open_time": row.open_time,
                "flow_volume": row.volume,
                "trade_count": row.trade_count,
                "buy_volume": row.buy_volume,
                "sell_volume": row.sell_volume,
                "signed_volume": row.signed_volume,
                "signed_coverage_stored": row.signed_coverage,
                "book_imbalance": row.book_imbalance,
                "book_spread_bps": row.book_spread_bps,
                "book_micro_skew_bps": row.book_micro_skew_bps,
                "book_bid_depth": row.book_bid_depth,
                "book_ask_depth": row.book_ask_depth,
                "book_samples": row.book_samples,
                "flow_source": row.source,
            }
            for row in rows
        ]
    ).set_index("open_time")
    out.index = pd.to_datetime(out.index, utc=True)
    return out


def attach_orderflow(frame: pd.DataFrame, session, symbol: str, timeframe: str, *, venue: str | None = None) -> pd.DataFrame:
    """Left-join measured flow onto candles; provenance stays in attrs."""
    if frame.empty:
        return frame
    flow = load_orderflow_df(
        session, symbol, timeframe, venue=venue or frame.attrs.get("venue") or None,
    )
    if flow.empty:
        return frame
    out = frame.copy()
    out.index = pd.to_datetime(out.index, utc=True)
    out = out.join(flow, how="left")
    out.attrs.update(frame.attrs)
    out.attrs["orderflow_rows"] = int(flow.notna().any(axis=1).sum())
    return out


def instrument_for_venue(venue: str) -> str:
    """Venue tag → what the tape prices. Crypto perp venues are perp by
    construction (Hyperliquid lists perpetuals only; ccxt's binanceusdm is
    the USD-M futures market); Binance bare is the spot exchange; Yahoo is
    cash equities/ETFs — one class downstream, since nothing trades them
    differently. Unknown venues map to '' — provenance honestly absent,
    never guessed."""
    if venue in ("binance-usdm", "hyperliquid") or venue.startswith("ccxt:") and "usdm" in venue:
        return "perp"
    if venue == "binance" or venue.startswith("ccxt:"):
        return "spot"
    if venue == "yahoo":
        return "equity"
    return ""


def clear_candles(session, symbol: str, timeframe: str, venue: str | None = None):
    q = delete(Candle).where(Candle.symbol == symbol, Candle.timeframe == timeframe)
    if venue is not None:
        q = q.where(Candle.venue == venue)
    session.execute(q)
    session.commit()



__all__ = [
    "TRADING_VENUE",
    "VENUE_PREFERENCE",
    "attach_orderflow",
    "clear_candles",
    "load_candles_df",
    "load_orderflow_df",
    "make_engine",
    "make_session_factory",
    "upsert_candles",
    "upsert_orderflow_bars",
]


def upsert_funding_rates(session: Session, symbol: str, rows: list[dict]) -> int:
    """Idempotent funding-event write, same conflict discipline as candles."""
    if not rows:
        return 0
    from trading.models import FundingRate

    fresh = [
        {"symbol": symbol, "funding_time": r["funding_time"], "rate": r["rate"], "mark_price": r["mark_price"]}
        for r in rows
    ]
    inserted = 0
    for i in range(0, len(fresh), 200):
        stmt = (
            _insert_stmt(session, FundingRate)
            .values(fresh[i:i + 200])
            .on_conflict_do_nothing(index_elements=["symbol", "funding_time"])
        )
        inserted += int(session.execute(stmt).rowcount or 0)
    session.commit()
    return inserted
