"""Hyperliquid public market data, with execution only in the local sandbox."""

from __future__ import annotations

import logging
import re
import time
from datetime import UTC, datetime, timedelta
from math import isfinite

import httpx
import pandas as pd
from nautilus_trader.backtest.models import FillModel
from nautilus_trader.model.book import OrderBook
from nautilus_trader.model.data import BookOrder
from nautilus_trader.model.enums import BookType, LiquiditySide, OrderSide, OrderType

from trading.desk.live import QuoteFeedBridge, make_exec_config
from trading.desk.node import DeskNode, DeskSpec
from trading.feeds.hyperliquid import TF_MS_HL

VENUE = "HYPERLIQUID"
INFO_URL = "https://api.hyperliquid.xyz/info"
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
MS = timedelta(milliseconds=1)
MIN_WARMUP_BARS = 130
HOUR_MS = 3_600_000
FUNDING_PAGE = 500  # fundingHistory returns at most this many rows per call
log = logging.getLogger(__name__)


class QuoteFillModel(FillModel):
    def get_orderbook_for_fill_simulation(self, instrument, order, best_bid, best_ask):
        if order.order_type == OrderType.LIMIT and order.liquidity_side == LiquiditySide.MAKER:
            # A resting limit trades at its posted price, not the quote that crosses it.
            if order.side == OrderSide.SELL:
                best_bid = min(best_bid, order.price)
            else:
                best_ask = max(best_ask, order.price)
        book = OrderBook(instrument.id, BookType.L2_MBP)
        # Paper touch-fill assumption; these sizes are not measured depth.
        book.add(BookOrder(OrderSide.BUY, best_bid, order.leaves_qty, 1), 0)
        book.add(BookOrder(OrderSide.SELL, best_ask, order.leaves_qty, 2), 0)
        return book


def _hl_symbol(symbol: str) -> str:
    """The venue calls the native coin BTC, not the Binance pair BTCUSDT."""
    return symbol[:-4] if symbol.endswith("USDT") else symbol


def instrument_id(symbol: str) -> str:
    # XYZ and native perps settle in USDC. Other HIP-3 dexes may not.
    symbol = _hl_symbol(symbol)
    if not re.fullmatch(r"(xyz:)?[A-Za-z0-9]+", symbol):
        raise ValueError(f"expected a native Hyperliquid coin or an exact xyz:COIN, got {symbol!r}")
    return f"{symbol}-USD-PERP.{VENUE}"


def closed_candles(symbol: str, timeframe: str, start_ms: int, end_ms: int) -> list[dict]:
    """Return only complete cells in [start, end); never substitute another market."""
    interval_ms = TF_MS_HL[timeframe]
    for attempt in range(4):
        response = httpx.post(
            INFO_URL,
            json={"type": "candleSnapshot", "req": {
                "coin": symbol, "interval": timeframe, "startTime": start_ms, "endTime": end_ms,
            }},
            timeout=httpx.Timeout(10, connect=5),
        )
        if response.status_code < 500:
            break
        time.sleep(1.5 ** attempt)
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, list):
        raise ValueError(f"unexpected Hyperliquid candle response for {symbol}")
    rows = {}
    for row in payload:
        opened = int(row["t"])
        if row["s"] != symbol or row["i"] != timeframe or opened % interval_ms:
            raise ValueError(f"unexpected Hyperliquid candle identity or grid for {symbol} {timeframe}")
        if start_ms <= opened and opened + interval_ms <= end_ms:
            prices = {key: float(row[field]) for key, field in (
                ("open", "o"), ("high", "h"), ("low", "l"), ("close", "c"), ("volume", "v"),
            )}
            if not all(isfinite(value) for value in prices.values()):
                raise ValueError(f"non-finite Hyperliquid candle for {symbol} {timeframe}")
            rows[opened] = {
                "open_time": EPOCH + opened * MS,
                **prices,
                "trade_count": int(row["n"]) if row.get("n") is not None else None,
            }
    return [rows[opened] for opened in sorted(rows)]


def seed_history(symbol: str, timeframe: str) -> list[dict]:
    interval_ms = TF_MS_HL[timeframe]
    end_ms = ((datetime.now(UTC) - EPOCH) // MS) // interval_ms * interval_ms
    try:
        rows = closed_candles(symbol, timeframe, end_ms - 1500 * interval_ms, end_ms)
    except httpx.HTTPError as exc:
        log.warning("seed history unavailable for %s %s: %s", symbol, timeframe, exc)
        return []
    if len(rows) < MIN_WARMUP_BARS:
        log.warning("%s %s: only %s warm-up candles; waiting for live data", symbol, timeframe, len(rows))
    return rows


def make_backfill(symbol: str, timeframe: str):
    def backfill(after_open_ns: int, before_open_ns: int) -> list[dict]:
        interval_ms = TF_MS_HL[timeframe]
        return closed_candles(
            symbol, timeframe, after_open_ns // 1_000_000 + interval_ms, before_open_ns // 1_000_000,
        )

    return backfill


def funding_settlements(symbol: str, start_ms: int, end_ms: int) -> list[tuple[int, float, float]]:
    """Settlements with start_ms < time <= end_ms as (ns, rate, mark).

    shortcut: the mark is the open of the 1h trade candle at the settlement hour,
    not the oracle price Hyperliquid charges; replace once an oracle history exists.
    """
    rows = []
    cursor = start_ms
    while True:
        response = httpx.post(
            INFO_URL, json={"type": "fundingHistory", "coin": symbol, "startTime": cursor + 1, "endTime": end_ms},
            timeout=httpx.Timeout(10, connect=5),
        )
        response.raise_for_status()
        page = response.json()
        if not isinstance(page, list):
            raise ValueError(f"unexpected Hyperliquid funding response for {symbol}")
        for row in page:
            ts, rate = int(row["time"]), float(row["fundingRate"])
            if row["coin"] != symbol or not isfinite(rate) or ts <= cursor or ts > end_ms:
                raise ValueError(f"unexpected Hyperliquid funding identity or order for {symbol}")
            rows.append((ts, rate))
            cursor = ts
        if len(page) < FUNDING_PAGE:
            break
    if not rows:
        return []
    first_hour = rows[0][0] // HOUR_MS * HOUR_MS
    opens = {
        int((row["open_time"] - EPOCH) // MS): row["open"]
        for row in closed_candles(symbol, "1h", first_hour, rows[-1][0] // HOUR_MS * HOUR_MS + HOUR_MS)
    }
    out = []
    for ts, rate in rows:
        mark = opens.get(ts // HOUR_MS * HOUR_MS)
        if mark is None or mark <= 0:
            raise ValueError(f"{symbol}: no 1h candle to mark the funding settlement at {ts}")
        out.append((ts * 1_000_000, rate, mark))
    return out


def make_funding_feed(symbol: str):
    """Kernel funding_feed factory: start_ns is the last settlement already booked."""

    def factory(start_ns: int):
        booked = {"ms": start_ns // 1_000_000}

        def feed(through_ns: int) -> list[tuple[int, float, float]]:
            try:
                rows = funding_settlements(symbol, booked["ms"], through_ns // 1_000_000)
            except Exception:
                # Not booked yet, so the next bar asks again from the same instant.
                log.exception("Hyperliquid funding fetch failed for %s; retrying next bar", symbol)
                return []
            if rows:
                booked["ms"] = rows[-1][0] // 1_000_000
            return rows

        return feed

    return factory


def make_orderflow_writer(symbol: str, timeframe: str, research_db: str):
    """Persist measured live flow and return the venue's count and volume."""
    from trading.models import init_schema, make_engine, make_session_factory
    from trading.storage import upsert_candles, upsert_orderflow_bars

    engine = make_engine(research_db)
    init_schema(engine)
    session_factory = make_session_factory(engine)

    def write(open_time, row: dict) -> tuple[int | None, float] | None:
        session = session_factory()
        try:
            measured = {**row, "open_time": open_time, "source": "hyperliquid_live:trades+l1"}
            # The tick tape is certified against venue truth, never against the
            # count derived from the same websocket collection being certified.
            # Nautilus bars do not carry the venue candle's trade count, so
            # re-read the just-closed candle and preserve count/volume as the
            # official reconciliation baseline. If the fetch fails the count is
            # absent and certification stays fail-closed for that bar.
            measured["trade_count"] = None
            baseline = None
            try:
                open_ms = int(pd.Timestamp(open_time).timestamp() * 1000)
                interval_ms = TF_MS_HL[timeframe]
                official = closed_candles(symbol, timeframe, open_ms, open_ms + interval_ms)
                if len(official) == 1:
                    upsert_candles(session, symbol, timeframe, official, venue="hyperliquid", instrument_type="perp")
                    measured["volume"] = official[0]["volume"]
                    measured["trade_count"] = official[0].get("trade_count")
                    if measured["volume"] > 0 and measured.get("signed_volume") is not None:
                        observed = (measured.get("buy_volume") or 0.0) + (measured.get("sell_volume") or 0.0)
                        measured["signed_coverage"] = observed / measured["volume"]
                    baseline = measured["trade_count"], measured["volume"]
            except Exception:
                log.exception("official order-flow candle refresh failed for %s at %s", symbol, open_time)
            upsert_orderflow_bars(
                session, symbol, timeframe, [measured], venue="hyperliquid", instrument_type="perp"
            )
            return baseline
        finally:
            session.close()

    return write


def make_orderflow_event_writer(symbol: str, research_db: str):
    """Persist each raw live trade tick into the research plane."""
    from trading.models import init_schema, make_engine, make_session_factory
    from trading.storage import upsert_orderflow_events

    engine = make_engine(research_db)
    init_schema(engine)
    session_factory = make_session_factory(engine)

    pending: list[dict] = []

    def flush() -> None:
        if not pending:
            return
        batch, pending[:] = pending[:], []
        session = session_factory()
        try:
            upsert_orderflow_events(
                session, symbol, batch, venue="hyperliquid", instrument_type="perp"
            )
        finally:
            session.close()

    def write(event: dict) -> None:
        pending.append(event)
        if len(pending) >= 200:
            flush()

    write.flush = flush
    return write


def build_hyperliquid_desk(specs: list[DeskSpec], session_factory, research_db: str | None = None, **desk_kwargs) -> DeskNode:
    from nautilus_trader.adapters.hyperliquid.config import HyperliquidDataClientConfig
    from nautilus_trader.adapters.hyperliquid.enums import HyperliquidProductType
    from nautilus_trader.adapters.hyperliquid.factories import HyperliquidLiveDataClientFactory
    from nautilus_trader.config import InstrumentProviderConfig
    from nautilus_trader.model.identifiers import InstrumentId

    instrument_ids = {spec.bot: instrument_id(spec.symbol) for spec in specs}
    hl_symbols = {spec.bot: _hl_symbol(spec.symbol) for spec in specs}
    data_config = HyperliquidDataClientConfig(
        instrument_provider=InstrumentProviderConfig(
            load_ids=frozenset(InstrumentId.from_str(value) for value in instrument_ids.values()),
        ),
        product_types=(HyperliquidProductType.PERP_HIP3, HyperliquidProductType.PERP),
    )
    frame_enrichments = {}
    flow_writers = {}
    flow_event_writers = {}
    if research_db is not None:
        from trading.quant_data import make_quant_enrichment

        frame_enrichments = {
            spec.bot: make_quant_enrichment(spec.symbol, research_db)
            for spec in specs
            if spec.symbol.startswith("xyz:")
        }
        flow_writers = {
            spec.bot: make_orderflow_writer(spec.symbol, spec.timeframe, research_db)
            for spec in specs
            if spec.symbol.startswith("xyz:")
        }
        flow_event_writers = {
            spec.bot: make_orderflow_event_writer(spec.symbol, research_db)
            for spec in specs
            if spec.symbol.startswith("xyz:")
        }
    desk = DeskNode(
        specs=specs,
        session_factory=session_factory,
        seed_history=seed_history,
        venue=VENUE,
        instrument_ids=instrument_ids,
        venue_symbols=hl_symbols,
        frame_backfills={spec.bot: make_backfill(hl_symbols[spec.bot], spec.timeframe) for spec in specs},
        frame_enrichments=frame_enrichments,
        flow_writers=flow_writers,
        flow_event_writers=flow_event_writers,
        funding_feeds={spec.bot: make_funding_feed(hl_symbols[spec.bot]) for spec in specs},
        **desk_kwargs,
    )
    desk.build(
        # A Hyperliquid candle arrives after the first print of the next period.
        # Do not replay that candle's already elapsed price path into the order book.
        # Match Nautilus's USD fee and PnL units without inventing an FX rate.
        exec_config=make_exec_config(desk.initial_equity, venue=VENUE, currency="USD", bar_execution=False),
        data_config={VENUE: data_config},
        data_factories={VENUE: HyperliquidLiveDataClientFactory},
        sandbox_fill_model=QuoteFillModel(),
    )
    desk.quote_beats = {}
    desk_frames = getattr(desk, "frames", None)
    if not isinstance(desk_frames, dict):
        desk_frames = {}
    flow_frames = {
        instrument_id_str: desk_frames[bot]
        for bot, instrument_id_str in instrument_ids.items()
        if bot in desk_frames
    }
    desk.node.trader.add_actor(
        QuoteFeedBridge.make(sorted(set(instrument_ids.values())), desk.quote_beats, flow_frames=flow_frames)
    )
    return desk
