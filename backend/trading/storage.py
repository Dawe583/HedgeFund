"""Storage helpers — candle persistence + queries used by API and bots."""

import datetime as dt
import logging

import numpy as np
import pandas as pd
from sqlalchemy import case, delete, select, text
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


_SQLITE_CANDLE_INSERT = """
INSERT INTO candles (symbol, timeframe, venue, instrument_type, open_time, open, high, low, close, volume)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(symbol, timeframe, venue, open_time) DO NOTHING
"""


def _sqlite_datetime_literal(value) -> str:
    if not isinstance(value, (dt.date, dt.datetime)):
        raise TypeError("SQLite DateTime type only accepts Python datetime and date objects as input")
    return value.strftime("%Y-%m-%d %H:%M:%S.%f")


def _upsert_candles_sqlite(session: Session, fresh: list[dict]) -> int:
    params = [
        (
            r["symbol"], r["timeframe"], r["venue"], r["instrument_type"],
            _sqlite_datetime_literal(r["open_time"]), r["open"], r["high"], r["low"], r["close"], r["volume"],
        )
        for r in fresh
    ]
    result = session.connection().exec_driver_sql(_SQLITE_CANDLE_INSERT, params)
    session.commit()
    return int(result.rowcount or 0)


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
    bind = session.get_bind()
    if bind is not None and hasattr(bind, "dialect") and bind.dialect.name == "sqlite":
        try:
            return _upsert_candles_sqlite(session, fresh)
        except (IntegrityError, NotImplementedError):
            session.rollback()
            return _upsert_fallback(session, symbol, timeframe, fresh, venue=venue)

    # Keep ORM multi-row inserts chunked for dialects without the driver fast path.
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

    bind = session.get_bind()
    if bind is not None and bind.dialect.name == "sqlite":
        # SQLite is a local file in this architecture: there is no pooler to
        # protect from one large result transfer, so the keyset loop below is
        # pure ORM-row overhead there. Keep that conservative path for
        # Postgres and read the local tape in one driver query.
        sql = (
            "SELECT open_time, open, high, low, close, volume, instrument_type "
            "FROM candles WHERE symbol = :symbol AND timeframe = :timeframe"
        )
        params = {"symbol": symbol, "timeframe": timeframe}
        if open_before is not None:
            sql += " AND open_time < :open_before"
            cutoff = open_before
            if cutoff.tzinfo is not None:
                cutoff = cutoff.astimezone(dt.UTC).replace(tzinfo=None)
            params["open_before"] = _sqlite_datetime_literal(cutoff)
        if chosen is not None:
            sql += " AND venue = :venue"
            params["venue"] = chosen
        sql += " ORDER BY open_time"
        raw = pd.read_sql(
            text(sql), session.connection(), params=params, parse_dates=["open_time"],
        )
        if raw.empty:
            return pd.DataFrame()
        instrument_type = ""
        for value in reversed(raw["instrument_type"].tolist()):
            if not pd.isna(value) and value:
                instrument_type = str(value)
                break
        out = raw.drop(columns=["instrument_type"]).set_index("open_time")
        out.attrs["venue"] = chosen or ""
        out.attrs["instrument_type"] = instrument_type
        return out

    frames: list[pd.DataFrame] = []
    last_ts: dt.datetime | None = None
    instrument_type = ""
    while True:
        q = (
            select(
                Candle.open_time,
                Candle.open,
                Candle.high,
                Candle.low,
                Candle.close,
                Candle.volume,
                Candle.instrument_type,
            )
            .where(*filters)
            .order_by(Candle.open_time)
        )
        if chosen is not None:
            q = q.where(Candle.venue == chosen)
        if last_ts is not None:
            q = q.where(Candle.open_time > last_ts)
        rows = session.execute(q.limit(chunk)).all()
        if not rows:
            break
        instrument_type = rows[-1].instrument_type or instrument_type
        frames.append(
            pd.DataFrame(
                (r[:6] for r in rows),
                columns=["open_time", "open", "high", "low", "close", "volume"],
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
            if key in {"book_samples", "source"}:
                update[key] = case(
                    (stmt.excluded.source == "hyperliquid_candles", getattr(OrderFlowBar, key)),
                    else_=inserted_value,
                )
            elif key in {
                "trade_count", "buy_volume", "sell_volume", "signed_volume", "signed_coverage", "book_imbalance",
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
                        if key in {"book_samples", "source"} and row["source"] == "hyperliquid_candles":
                            continue
                        if value is None and key in {
                            "trade_count", "buy_volume", "sell_volume", "signed_volume", "signed_coverage", "book_imbalance",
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


def _event_key(row: dict) -> str:
    if row.get("event_key"):
        return str(row["event_key"])
    import hashlib

    parts = [
        str(row.get("symbol") or ""), str(row.get("venue") or ""), str(row.get("event_type") or "trade"),
        str(int(row["ts_event"])), f"{float(row['price']):.12g}", f"{float(row['size']):.12g}",
        str(row.get("side") or ""), str(row.get("source") or ""),
    ]
    return "digest:" + hashlib.sha256("|".join(parts).encode()).hexdigest()[:48]


_SQLITE_ORDERFLOW_EVENT_INSERT = """
INSERT INTO orderflow_events
    (symbol, venue, instrument_type, ts_event, event_type, price, size, side, event_key, source, is_liquidation, created_at)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(symbol, venue, event_type, event_key) DO NOTHING
"""


def _upsert_orderflow_events_sqlite(session: Session, fresh: list[dict]) -> int:
    created_at = _sqlite_datetime_literal(dt.datetime.now(dt.UTC))
    params = [
        (
            r["symbol"], r["venue"], r["instrument_type"], r["ts_event"], r["event_type"],
            r["price"], r["size"], r["side"], r["event_key"], r["source"], r.get("is_liquidation"), created_at,
        )
        for r in fresh
    ]
    result = session.connection().exec_driver_sql(_SQLITE_ORDERFLOW_EVENT_INSERT, params)
    session.commit()
    return int(result.rowcount or 0)


def upsert_orderflow_events(
    session: Session,
    symbol: str,
    rows: list[dict],
    *,
    venue: str,
    instrument_type: str,
) -> int:
    """Idempotently append exact tick evidence.

    Rows need `ts_event` in epoch nanoseconds, `price` and `size`; `side` is
    `buyer`/`seller` for aggressor-signed trades and NULL when the venue does
    not say. Writes are insert-only: conflicting evidence is never updated in
    place, because the certification value of the tape is that it is append-only.
    """
    if not rows:
        return 0
    from trading.models import OrderFlowEvent

    fresh = []
    for row in rows:
        price = float(row["price"])
        size = float(row["size"])
        if not (0 < price < float("inf") and 0 < size < float("inf")):
            continue
        item = {
            "symbol": row.get("symbol") or symbol,
            "venue": row.get("venue") or venue,
            "instrument_type": row.get("instrument_type") or instrument_type,
            "ts_event": int(row["ts_event"]),
            "event_type": row.get("event_type") or "trade",
            "price": price,
            "size": size,
            "side": row.get("side"),
            "source": row.get("source") or "",
            "is_liquidation": row.get("is_liquidation"),
        }
        item["event_key"] = _event_key({**row, **item})
        fresh.append(item)
    if not fresh:
        return 0
    bind = session.get_bind()
    if bind is not None and hasattr(bind, "dialect") and bind.dialect.name == "sqlite":
        return _upsert_orderflow_events_sqlite(session, fresh)
    inserted = 0
    for i in range(0, len(fresh), 200):
        stmt = (
            _insert_stmt(session, OrderFlowEvent)
            .values(fresh[i:i + 200])
            .on_conflict_do_nothing(index_elements=["symbol", "venue", "event_type", "event_key"])
        )
        inserted += int(session.execute(stmt).rowcount or 0)
    session.commit()
    return inserted


def load_orderflow_events_df(
    session,
    symbol: str,
    *,
    venue: str,
    start_ns: int,
    end_ns: int,
    event_type: str = "trade",
) -> pd.DataFrame:
    """Load exact events ordered by exchange time for `[start_ns, end_ns)`."""
    from sqlalchemy import inspect
    from trading.models import OrderFlowEvent

    if not inspect(session.get_bind()).has_table(OrderFlowEvent.__tablename__):
        return pd.DataFrame()
    # Older research stores predate the liquidation-evidence column; read it
    # when present and expose NULL flags otherwise so certification can tell
    # "no liquidation evidence" apart from a schema that never collected it.
    insp = inspect(session.get_bind())
    has_liq = "is_liquidation" in {c["name"] for c in insp.get_columns(OrderFlowEvent.__tablename__)}
    liq_col = "is_liquidation" if has_liq else "CAST(NULL AS INTEGER) AS is_liquidation"
    out = pd.read_sql_query(
        text(
            f"""
            SELECT ts_event, price, size, side, event_key, source, {liq_col}
            FROM orderflow_events
            WHERE symbol = :symbol
              AND venue = :venue
              AND event_type = :event_type
              AND ts_event >= :start_ns
              AND ts_event < :end_ns
            ORDER BY ts_event, id
            """
        ),
        session.connection(),
        params={
            "symbol": symbol,
            "venue": venue,
            "event_type": event_type,
            "start_ns": int(start_ns),
            "end_ns": int(end_ns),
        },
    )
    if out.empty:
        return pd.DataFrame()
    return out


def _ns_of(value) -> int:
    ts = pd.Timestamp(value)
    if ts.tzinfo is None:
        ts = ts.tz_localize("UTC")
    return int(ts.value)


def certify_orderflow_event_tape(
    session,
    symbol: str,
    timeframe: str,
    *,
    venue: str,
    start_ns: int,
    end_ns: int,
) -> dict:
    """Certify whether stored trades are the complete tape for whole bars.

    Completeness is measured against the aggregated order-flow bars' official
    candle trade count and volume, not assumed from websocket uptime. Every
    bar fully inside the window must reconcile exactly on trade count and to
    rounding tolerance on volume. Any mismatch is missing or inconsistent
    evidence: callers must keep the coarser fail-closed validation path.
    """
    from sqlalchemy import inspect
    from trading.models import OrderFlowEvent

    result = {
        "certified": False,
        "reason": "no aggregated order-flow bars cover the window",
        "bars": 0,
        "certified_bars": 0,
        "events": 0,
        "start_ns": int(start_ns),
        "end_ns": int(end_ns),
    }
    if end_ns <= start_ns:
        result["reason"] = "empty tick-certification window"
        return result
    if not inspect(session.get_bind()).has_table(OrderFlowEvent.__tablename__):
        result["reason"] = "orderflow_events table absent"
        return result
    bars = session.execute(
        select(OrderFlowBar)
        .where(
            OrderFlowBar.symbol == symbol,
            OrderFlowBar.timeframe == timeframe,
            OrderFlowBar.venue == venue,
            OrderFlowBar.open_time >= dt.datetime.fromtimestamp(start_ns / 1e9, dt.UTC).replace(tzinfo=None),
            OrderFlowBar.open_time < dt.datetime.fromtimestamp(end_ns / 1e9, dt.UTC).replace(tzinfo=None),
        )
        .order_by(OrderFlowBar.open_time)
    ).scalars().all()
    if not bars:
        return result
    candle_rows = session.execute(
        select(Candle)
        .where(
            Candle.symbol == symbol,
            Candle.timeframe == timeframe,
            Candle.venue == venue,
            Candle.open_time >= dt.datetime.fromtimestamp(start_ns / 1e9, dt.UTC).replace(tzinfo=None),
            Candle.open_time < dt.datetime.fromtimestamp(end_ns / 1e9, dt.UTC).replace(tzinfo=None),
        )
    ).scalars().all()
    candle_data = {_ns_of(row.open_time): (float(row.low), float(row.high), float(row.volume)) for row in candle_rows}
    events = load_orderflow_events_df(
        session, symbol, venue=venue, start_ns=start_ns, end_ns=end_ns, event_type="trade"
    )
    result["events"] = int(len(events))
    ts = events["ts_event"].to_numpy() if not events.empty else pd.array([], dtype="int64").to_numpy()
    sizes = events["size"].to_numpy(dtype=float) if not events.empty else pd.array([], dtype=float).to_numpy()
    prices = events["price"].to_numpy(dtype=float) if not events.empty else pd.array([], dtype=float).to_numpy()
    liqs = (
        events["is_liquidation"].fillna(False).astype(bool).to_numpy()
        if not events.empty and "is_liquidation" in events
        else np.zeros(len(ts), dtype=bool)
    )
    from trading.kernel import TIMEFRAME_NS

    interval_ns = TIMEFRAME_NS.get(timeframe)
    if interval_ns is None:
        result["reason"] = f"unknown timeframe {timeframe}"
        return result
    if start_ns % interval_ns or end_ns % interval_ns:
        result["reason"] = "tick-certification window must align to whole bars"
        return result
    expected_bars = (int(end_ns) - int(start_ns)) // interval_ns
    if len(bars) != expected_bars or any(
        _ns_of(bar.open_time) != int(start_ns) + i * interval_ns for i, bar in enumerate(bars)
    ):
        result["reason"] = (
            f"aggregated order-flow bars do not form the complete grid "
            f"({len(bars)} rows for {expected_bars} slots)"
        )
        return result
    bad = []
    certified = 0
    for bar in bars:
        open_ns = _ns_of(bar.open_time)
        close_ns = open_ns + interval_ns
        if open_ns < start_ns or close_ns > end_ns:
            continue
        result["bars"] += 1
        lo = int(ts.searchsorted(open_ns, side="left")) if len(ts) else 0
        hi = int(ts.searchsorted(close_ns, side="left")) if len(ts) else 0
        count = hi - lo
        volume = float(sizes[lo:hi].sum()) if hi > lo else 0.0
        if bar.trade_count is None:
            bad.append({"open_time": str(bar.open_time), "reason": "official trade count unavailable"})
            continue
        expected_count = int(bar.trade_count)
        candle = candle_data.get(open_ns)
        if candle is None:
            bad.append({"open_time": str(bar.open_time), "reason": "official candle range unavailable"})
            continue
        low, high, candle_volume = candle
        volume_tol = max(1e-7, candle_volume * 1e-6)
        if hi > lo:
            window_prices = prices[lo:hi]
            escapes = (window_prices < low * (1 - 1e-9)) | (window_prices > high * (1 + 1e-9))
            if escapes.any():
                # Hyperliquid candles exclude forced-liquidation prints from
                # the high/low range while still counting them in the trade
                # count and volume (verified empirically against the venue
                # fill archive, 2026-12-14). A liquidation sweep therefore
                # escapes the candle range of a complete tape, and exempting
                # it is exact only when the print carries liquidation
                # evidence. Prints without that evidence stay disqualifying.
                window_liqs = liqs[lo:hi]
                if bool(window_liqs[escapes].all()) and int(escapes.sum()) > 0:
                    result["liquidation_exempt_bars"] = result.get("liquidation_exempt_bars", 0) + 1
                    result["liquidation_exempt_prints"] = result.get("liquidation_exempt_prints", 0) + int(escapes.sum())
                else:
                    bad.append({"open_time": str(bar.open_time), "reason": "trade prices escape the official candle range"})
                    continue
        if count != expected_count:
            bad.append({"open_time": str(bar.open_time), "reason": f"trade count {count} != candle count {expected_count}"})
            continue
        if not abs(volume - candle_volume) <= volume_tol:
            bad.append({"open_time": str(bar.open_time), "reason": f"trade volume {volume:.12g} != candle volume {candle_volume:.12g}"})
            continue
        certified += 1
    result["certified_bars"] = certified
    if bad:
        result["reason"] = "; ".join(f"{row['open_time']}: {row['reason']}" for row in bad[:3])
        if len(bad) > 3:
            result["reason"] += f"; +{len(bad) - 3} more bars"
        result["uncertified_bars"] = len(bad)
        return result
    if result["bars"] != certified or not certified:
        result["reason"] = "no complete bars inside the tick-certification window"
        return result
    result["certified"] = True
    result["reason"] = None
    return result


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
    "certify_orderflow_event_tape",
    "clear_candles",
    "load_candles_df",
    "load_orderflow_df",
    "load_orderflow_events_df",
    "make_engine",
    "make_session_factory",
    "upsert_candles",
    "upsert_orderflow_bars",
    "upsert_orderflow_events",
]


def upsert_funding_rates(session: Session, symbol: str, rows: list[dict], *, venue: str) -> int:
    """Idempotent funding-event write, venue-scoped because funding is venue truth."""
    if not rows:
        return 0
    if not venue:
        raise ValueError("funding venue is required — settlement streams must never mix venues")
    from trading.models import FundingRate

    fresh = [
        {"symbol": symbol, "venue": venue, "funding_time": r["funding_time"], "rate": r["rate"], "mark_price": r["mark_price"]}
        for r in rows
    ]
    inserted = 0
    for i in range(0, len(fresh), 200):
        stmt = (
            _insert_stmt(session, FundingRate)
            .values(fresh[i:i + 200])
            .on_conflict_do_nothing(index_elements=["symbol", "venue", "funding_time"])
        )
        inserted += int(session.execute(stmt).rowcount or 0)
    session.commit()
    return inserted
