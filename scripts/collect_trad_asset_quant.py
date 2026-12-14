"""Collect free quant data for the gold/silver/Nasdaq engine.

Sources are deliberately keyless:
- Hyperliquid HIP-3 REST candles, derivatives telemetry and public websocket
  trades/L2 books;
- FRED CSV endpoints for macro, rates, credit, dollar, liquidity and VIX.

Signed historical order flow is not available retrospectively. This script
therefore stages candle volume/trade counts honestly and accumulates signed
flow only from the moment collection starts.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import logging
from collections import defaultdict
from pathlib import Path

import httpx
import websockets

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from trading.config import get_settings
from trading.feeds.hyperliquid import book_features, fetch_candles, parse_l2
from trading.models import init_schema, make_engine, make_session_factory
from trading.quant_data import FRED_SERIES, fetch_cot_positioning, fetch_fred_series, fetch_funding_history_rows, fetch_news_attention, fred_rows, hyperliquid_funding_event_rows, upsert_series_points, venue_context_rows
from trading.storage import upsert_candles, upsert_funding_rates, upsert_orderflow_bars, upsert_orderflow_events

log = logging.getLogger("collect-trad-asset-quant")
SYMBOLS = ["xyz:GOLD", "xyz:SILVER", "xyz:XYZ100"]
TF_MS = 3_600_000


def bucket_start(ms: int) -> dt.datetime:
    return dt.datetime.fromtimestamp((ms // TF_MS) * TF_MS / 1000, dt.UTC).replace(tzinfo=None)


async def collect_flow(symbol: str, seconds: int, session=None, *, reconnect_delay: float = 3.0) -> dict[dt.datetime, dict]:
    """Collect signed trades and L2 snapshots into closed hourly buckets.

    Every raw trade is also appended to `orderflow_events` in batches. The
    aggregate remains the feature input; the raw tape is the execution-ordering
    evidence funding validation needs. Events lost to a crash or disconnect are
    not backfilled or estimated — they make the containing bar uncertifiable.
    A dropped websocket reconnects inside the collection window; the gap itself
    is never hidden, because the missing prints still fail candle reconciliation.
    """
    buckets: dict[dt.datetime, dict] = defaultdict(
        lambda: {
            "buy_volume": 0.0, "sell_volume": 0.0, "trades": 0, "trade_ids": set(),
            "imb_sum": 0.0, "spread_sum": 0.0, "skew_sum": 0.0,
            "bid_depth_sum": 0.0, "ask_depth_sum": 0.0, "book_samples": 0,
        }
    )
    events: list[dict] = []

    def flush_events() -> None:
        if session is None or not events:
            return
        batch, events[:] = events[:], []
        try:
            written = upsert_orderflow_events(
                session, symbol, batch, venue="hyperliquid", instrument_type="perp"
            )
            log.info("%s execution tape events written=%d batch=%d", symbol, written, len(batch))
        except Exception:
            # The validation impact is fail-closed: missing events cannot certify.
            log.exception("%s execution tape write failed; affected bars stay uncertifiable", symbol)

    deadline = asyncio.get_running_loop().time() + seconds
    reconnects = 0
    while asyncio.get_running_loop().time() < deadline:
        try:
            async with websockets.connect("wss://api.hyperliquid.xyz/ws", ping_interval=20) as ws:
                for typ in ("trades", "l2Book"):
                    await ws.send(json.dumps({"method": "subscribe", "subscription": {"type": typ, "coin": symbol}}))
                while asyncio.get_running_loop().time() < deadline:
                    timeout = max(0.1, deadline - asyncio.get_running_loop().time())
                    try:
                        raw = await asyncio.wait_for(ws.recv(), timeout=timeout)
                    except asyncio.TimeoutError:
                        break
                    try:
                        msg = json.loads(raw)
                    except json.JSONDecodeError:
                        continue
                    if msg.get("channel") == "trades":
                        for trade in msg.get("data") or []:
                            if trade.get("coin") != symbol:
                                continue
                            size = float(trade.get("sz") or 0)
                            price = float(trade.get("px") or 0)
                            if not (0 < size < float("inf") and 0 < price < float("inf")):
                                continue
                            ts_ms = int(trade["time"])
                            # One transaction hash can contain multiple trade prints.
                            trade_id = trade.get("tid")
                            if trade_id is None:
                                continue
                            bucket = buckets[bucket_start(ts_ms)]
                            event_key = f"{ts_ms * 1_000_000}:{trade_id}"
                            if event_key in bucket["trade_ids"]:
                                continue
                            bucket["trade_ids"].add(event_key)
                            side = {"B": "buyer", "A": "seller"}.get(trade.get("side"))
                            events.append({
                                "ts_event": ts_ms * 1_000_000,
                                "event_type": "trade",
                                "price": price,
                                "size": size,
                                "side": side,
                                "event_key": event_key,
                                "source": "hyperliquid_ws:trades",
                            })
                            if len(events) >= 500:
                                flush_events()
                            # Hyperliquid marks the taker side: B = buyer-initiated,
                            # A = seller-initiated. Unknown sides stay out of signed flow.
                            if trade.get("side") == "B":
                                bucket["buy_volume"] += size
                            elif trade.get("side") == "A":
                                bucket["sell_volume"] += size
                            bucket["trades"] += 1
                    else:
                        book = parse_l2(msg)
                        if book is None or book.get("coin") != symbol or not book.get("ts"):
                            continue
                        feats = book_features(book)
                        if not feats:
                            continue
                        bucket = buckets[bucket_start(int(book["ts"]))]
                        bucket["imb_sum"] += float(feats["imbalance"])
                        bucket["spread_sum"] += float(feats["spread_bps"])
                        bucket["skew_sum"] += float(feats["micro_skew_bps"])
                        bucket["bid_depth_sum"] += float(feats["bid_depth"])
                        bucket["ask_depth_sum"] += float(feats["ask_depth"])
                        bucket["book_samples"] += 1
        except (OSError, websockets.WebSocketException) as exc:
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                break
            reconnects += 1
            log.warning("%s websocket interrupted; reconnecting with unbackfilled gap: %s", symbol, exc)
            await asyncio.sleep(min(reconnect_delay, remaining))
    if reconnects:
        log.warning("%s websocket reconnects=%d; affected bars stay uncertifiable", symbol, reconnects)
    flush_events()
    return dict(buckets)


async def fetch_asset_contexts(symbols: list[str]) -> dict[str, dict]:
    async with httpx.AsyncClient(timeout=20) as client:
        response = await client.post(
            f"{get_settings().hyperliquid_rest}/info",
            json={"type": "metaAndAssetCtxs", "dex": "xyz"},
        )
        response.raise_for_status()
    universe, contexts = response.json()
    wanted = set(symbols)
    return {
        item["name"]: context
        for item, context in zip(universe["universe"], contexts)
        if item.get("name") in wanted
    }


def merge_flow_rows(candles: list[dict], buckets: dict[dt.datetime, dict]) -> list[dict]:
    """Join measured flow to the total candle volume; never fabricate coverage."""
    candle_by_time = {row["open_time"].replace(tzinfo=None): row for row in candles}
    rows = []
    for opened, flow in buckets.items():
        candle = candle_by_time.get(opened)
        if candle is None:
            continue
        buy = flow["buy_volume"]
        sell = flow["sell_volume"]
        rows.append(
            {
                "open_time": candle["open_time"],
                "volume": candle["volume"],
                # The tape-certification baseline must be venue truth. Never
                # substitute the collector's own count here: that would make
                # completeness circular exactly when the venue count is absent.
                "trade_count": candle.get("trade_count"),
                "buy_volume": buy if buy + sell > 0 else None,
                "sell_volume": sell if buy + sell > 0 else None,
                "signed_volume": buy - sell if buy + sell > 0 else None,
                "signed_coverage": (buy + sell) / candle["volume"] if buy + sell > 0 and candle["volume"] else None,
                "book_imbalance": flow["imb_sum"] / flow["book_samples"] if flow["book_samples"] else None,
                "book_spread_bps": flow["spread_sum"] / flow["book_samples"] if flow["book_samples"] else None,
                "book_micro_skew_bps": flow["skew_sum"] / flow["book_samples"] if flow["book_samples"] else None,
                "book_bid_depth": flow["bid_depth_sum"] / flow["book_samples"] if flow["book_samples"] else None,
                "book_ask_depth": flow["ask_depth_sum"] / flow["book_samples"] if flow["book_samples"] else None,
                "book_samples": flow["book_samples"],
                "source": "hyperliquid_ws:trades+l2",
            }
        )
    return rows


async def run_once(args) -> None:
    symbols = [s.strip() for s in args.symbols.split(",") if s.strip()]
    engine = make_engine(f"sqlite:///{Path(args.db).expanduser().resolve()}")
    init_schema(engine)
    session = make_session_factory(engine)()
    try:
        try:
            cot_rows = await fetch_cot_positioning()
        except (httpx.HTTPError, ValueError, IndexError) as exc:
            log.warning("COT positioning failed: %s", exc)
        else:
            log.info("COT positioning rows inserted=%d", upsert_series_points(session, cot_rows))
        try:
            news_rows = await fetch_news_attention()
            log.info("news attention rows inserted=%d", upsert_series_points(session, news_rows))
        except Exception as exc:
            log.warning("news attention failed: %s", exc)
        contexts = await fetch_asset_contexts(symbols)
        observed = dt.datetime.now(dt.UTC).replace(tzinfo=None)
        for symbol, context in contexts.items():
            count = upsert_series_points(session, venue_context_rows(symbol, context, observed))
            log.info("%s venue context points inserted=%d", symbol, count)

        for symbol in symbols:
            funding_rows = []
            try:
                # Candle history is hour-floor aligned and can begin up to one
                # settlement before the precise funding start timestamp; one
                # extra day keeps the evaluation boundary certifiable.
                funding_rows = await fetch_funding_history_rows(symbol, args.days + 1)
                log.info("%s funding history points inserted=%d", symbol, upsert_series_points(session, funding_rows))
            except Exception as exc:
                log.warning("%s funding history failed: %s", symbol, exc)
            candles = await fetch_candles(symbol, "1h", days=args.days)
            upserted = upsert_candles(
                session, symbol, "1h", candles, venue="hyperliquid", instrument_type="perp"
            )
            # Validation fills protective orders on the finest candle tape the
            # venue exposes. Hyperliquid REST caps fine history at roughly 5k
            # rows, so cap the request at 45 days even when the macro/signal
            # backfill asks for more.
            exec_candles = await fetch_candles(symbol, "15m", days=min(args.days, 45))
            upsert_candles(
                session, symbol, "15m", exec_candles, venue="hyperliquid", instrument_type="perp"
            )
            staged = upsert_orderflow_bars(
                session,
                symbol,
                "1h",
                [
                    {
                        "open_time": row["open_time"],
                        "volume": row["volume"],
                        "trade_count": row.get("trade_count"),
                        "source": "hyperliquid_candles",
                    }
                    for row in candles
                ],
                venue="hyperliquid",
                instrument_type="perp",
            )
            funding_inserted = upsert_funding_rates(session, symbol, hyperliquid_funding_event_rows(funding_rows, candles), venue="hyperliquid")
            log.info(
                "%s candles fetched=%d inserted=%d orderflow staged=%d funding events=%d",
                symbol, len(candles), upserted, staged, funding_inserted,
            )

        if args.flow_seconds > 0:
            collected = await asyncio.gather(*(collect_flow(symbol, args.flow_seconds, session) for symbol in symbols))
            # Refresh candles after collection so the most recently closed bar is available.
            for symbol, buckets in zip(symbols, collected):
                candles = await fetch_candles(symbol, "1h", days=2)
                upsert_candles(session, symbol, "1h", candles, venue="hyperliquid", instrument_type="perp")
                rows = merge_flow_rows(candles, buckets)
                written = upsert_orderflow_bars(
                    session, symbol, "1h", rows, venue="hyperliquid", instrument_type="perp"
                )
                log.info("%s signed buckets measured=%d writable=%d written=%d", symbol, len(buckets), len(rows), written)

        if not args.skip_fred:
            start = (dt.datetime.now(dt.UTC) - dt.timedelta(days=max(args.days * 2, 120))).date()
            for key, meta in FRED_SERIES.items():
                try:
                    frame = await fetch_fred_series(meta["fred"], start)
                    count = upsert_series_points(session, fred_rows(key, frame))
                    log.info("%s (%s) rows=%d inserted=%d", key, meta["fred"], len(frame), count)
                except Exception as exc:
                    log.warning("FRED %s failed: %s", meta["fred"], exc)
    finally:
        session.close()
        engine.dispose()


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", default=str(Path(__file__).resolve().parents[1] / "backend" / "data" / "research.db"))
    parser.add_argument("--symbols", default=",".join(SYMBOLS))
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--flow-seconds", type=int, default=0, help="0 means REST/macro backfill only")
    parser.add_argument("--repeat-minutes", type=int, default=0, help="keep collecting at this cadence; 0 means one shot")
    parser.add_argument("--skip-fred", action="store_true")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    while True:
        await run_once(args)
        if args.repeat_minutes <= 0:
            break
        await asyncio.sleep(args.repeat_minutes * 60)


if __name__ == "__main__":
    asyncio.run(main())
