# /// script
# requires-python = ">=3.12,<3.14"
# dependencies = ["hftbacktest==2.4.4", "nautilus-trader==1.231.0"]
# ///
"""Compare simulated BTCUSDT perpetual fills on one recorded L2/trade window.

Each report carries the measured cost beside the modeled one:
`trading.costs.fill_cost_breakdown` is applied to every two-sided quote the
tape reconstructs, and its `measured_half_spread_bps` and signed
`spread_gap_bps` are reported as a mean and median over the window. A missing
or crossed quote stays None — never 0 — because "execution was free" is a
claim and an absent book is an absence.

This diagnostic charges no fee and assumes no slippage of its own; `--fee-bps`
and `--modeled-slip-bps` declare a different assumption, and the gap is
measured minus declared. Neither number claims what the venue charges.
"""

import argparse
import csv
import gzip
import hashlib
import json
import statistics
import sys
from dataclasses import dataclass
from decimal import Decimal
from importlib.metadata import version
from itertools import groupby
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from trading.costs import fill_cost_breakdown  # noqa: E402  (needs the backend path above)

TICK = Decimal("0.1")
SUPPORTED_TICKS = (TICK, Decimal("0.01"))
LOT = Decimal("0.001")
KIND_ORDER = {"snapshot": 0, "trade": 1, "depth": 2}


@dataclass(frozen=True)
class Event:
    ns: int
    kind: str
    side: str
    ticks: int
    lots: int


def _units(value: str, increment: Decimal) -> int:
    number = Decimal(value) / increment
    if not number.is_finite() or number != number.to_integral_value():
        raise ValueError("price or size is off the BTCUSDT tick/lot grid")
    return int(number)


def _read(path: Path, *, trades: bool, first: int | None, duration_ms: int, tick: Decimal) -> list[Event]:
    opener = gzip.open if path.suffix == ".gz" else open
    events = []
    last = 0
    with opener(path, "rt", encoding="utf-8", newline="") as stream:
        for row in csv.DictReader(stream):
            if row["exchange"] != "binance-futures" or row["symbol"] != "BTCUSDT":
                raise ValueError("expected only Binance USD-M BTCUSDT")
            ns = int(row["local_timestamp"]) * 1_000
            if ns <= 0 or ns < last:
                raise ValueError("source receiver timestamps are not ordered")
            last = ns
            if first is None:
                first = ns
            if ns >= first + duration_ms * 1_000_000:
                return events
            if ns < first:
                continue
            if not trades and row["is_snapshot"] not in {"true", "false"}:
                raise ValueError("invalid Tardis snapshot flag")
            kind = "trade" if trades else "snapshot" if row["is_snapshot"] == "true" else "depth"
            events.append(Event(ns, kind, row["side"], _units(row["price"], tick), _units(row["amount"], LOT)))
            if len(events) > 300_000:
                raise ValueError("too many events; use a shorter replay window")
    raise ValueError("each source must reach the end of the declared replay window")


def _hft_fill(events, ticks, lots, resting, tick):
    # Replay engines are imported per call so the cost helpers stay importable without them.
    import hftbacktest as hft
    from hftbacktest.order import EXPIRED, FILLED, GTX, IOC, LIMIT, NEW, PARTIALLY_FILLED

    tape = np.zeros(len(events), dtype=hft.event_dtype)
    event_types = {"snapshot": hft.DEPTH_SNAPSHOT_EVENT, "depth": hft.DEPTH_EVENT, "trade": hft.TRADE_EVENT}
    for i, row in enumerate(events):
        side = hft.BUY_EVENT if row.side in {"bid", "buy"} else hft.SELL_EVENT
        tape[i] = (
            event_types[row.kind] | side | hft.EXCH_EVENT | hft.LOCAL_EVENT,
            row.ns, row.ns, float(row.ticks * tick), float(row.lots * LOT), 0, 0, 0,
        )
    asset = (hft.BacktestAsset().data(tape).linear_asset(1.0).constant_order_latency(0, 0)
             .risk_adverse_queue_model().partial_fill_exchange().tick_size(float(tick)).lot_size(float(LOT)))
    engine = hft.HashMapMarketDepthBacktest([asset])
    try:
        if engine.elapse(0) != 0 or engine.current_timestamp != events[0].ns:
            raise ValueError("HftBacktest did not reach the snapshot")
        depth = engine.depth(0)
        expected = depth.best_bid_tick if resting else depth.best_ask_tick
        if expected != ticks:
            raise ValueError("HftBacktest did not reconstruct the expected snapshot")
        status = engine.submit_buy_order(
            0, 1, float(ticks * tick), float(lots * LOT), GTX if resting else IOC, LIMIT, True,
        )
        if status != 0 or engine.elapse(events[-1].ns - events[0].ns) not in (0, 1):
            raise ValueError("HftBacktest order or replay failed")
        order = engine.orders(0).get(1)
        if order is None or order.status not in (NEW, PARTIALLY_FILLED, FILLED, EXPIRED):
            raise ValueError("HftBacktest did not accept or expire the probe order")
        if resting:
            # Local account totals miss partial responses; maker fills occur at the limit.
            filled = lots - round(order.leaves_qty / float(LOT))
            return _result(filled, float(ticks * tick))
        account = engine.state_values(0)
        filled = round(account.position / float(LOT))
        average = account.trading_value / account.position if filled else None
        return _result(filled, average)
    finally:
        engine.close()


def _nautilus_fill(events, ticks, lots, resting, tick):
    from nautilus_trader.backtest.engine import BacktestEngine
    from nautilus_trader.config import BacktestEngineConfig, LoggingConfig
    from nautilus_trader.model.data import BookOrder, OrderBookDelta, OrderBookDeltas, TradeTick
    from nautilus_trader.model.enums import (
        AccountType, AggressorSide, BookAction, BookType, OmsType, OrderSide, OrderStatus, RecordFlag, TimeInForce,
    )
    from nautilus_trader.model.identifiers import TradeId
    from nautilus_trader.model.instruments import CryptoPerpetual
    from nautilus_trader.model.objects import Money
    from nautilus_trader.test_kit.providers import TestInstrumentProvider
    from nautilus_trader.trading.strategy import Strategy

    instrument = TestInstrumentProvider.btcusdt_perp_binance()
    spec = CryptoPerpetual.to_dict(instrument)
    spec.update(price_increment=str(tick), price_precision=-tick.as_tuple().exponent)
    instrument = CryptoPerpetual.from_dict(spec)
    feed = []
    for (ns, kind), batch in groupby(events, key=lambda event: (event.ns, event.kind)):
        rows = list(batch)
        if kind == "trade":
            for row in rows:
                feed.append(TradeTick(
                    instrument.id, instrument.make_price(row.ticks * tick), instrument.make_qty(row.lots * LOT),
                    AggressorSide.BUYER if row.side == "buy" else AggressorSide.SELLER,
                    TradeId(str(len(feed) + 1)), ns, ns,
                ))
            continue
        deltas = [OrderBookDelta.clear(instrument.id, 0, ns, ns)] if kind == "snapshot" else []
        for idx, row in enumerate(rows):
            order = BookOrder(
                OrderSide.BUY if row.side == "bid" else OrderSide.SELL,
                instrument.make_price(row.ticks * tick), instrument.make_qty(row.lots * LOT), 0,
            )
            flags = RecordFlag.F_SNAPSHOT if kind == "snapshot" else 0
            if idx == len(rows) - 1:
                flags |= RecordFlag.F_LAST
            deltas.append(OrderBookDelta(
                instrument.id, BookAction.UPDATE if row.lots else BookAction.DELETE, order, flags, 0, ns, ns,
            ))
        feed.append(OrderBookDeltas(instrument.id, deltas))

    class Probe(Strategy):
        order = None
        filled = 0
        value = 0.0

        def on_start(self):
            self.subscribe_order_book_deltas(instrument.id)

        def on_order_book_deltas(self, deltas):
            if self.order is not None:
                return
            book = self.cache.order_book(instrument.id)
            best = book.best_bid_price() if resting else book.best_ask_price()
            if best is None or best != instrument.make_price(ticks * tick):
                raise ValueError("Nautilus did not reconstruct the expected snapshot")
            self.order = self.order_factory.limit(
                instrument.id, OrderSide.BUY, instrument.make_qty(lots * LOT), best,
                time_in_force=TimeInForce.GTC if resting else TimeInForce.IOC, post_only=resting,
            )
            self.submit_order(self.order)

        def on_order_filled(self, event):
            count = round(float(event.last_qty) / float(LOT))
            self.filled += count
            self.value += count * float(event.last_px)

    engine = BacktestEngine(BacktestEngineConfig(logging=LoggingConfig(bypass_logging=True)))
    try:
        engine.add_venue(
            instrument.id.venue, OmsType.NETTING, AccountType.MARGIN,
            [Money(1_000_000, instrument.settlement_currency)], book_type=BookType.L2_MBP,
            bar_execution=False, trade_execution=True, queue_position=True, liquidity_consumption=True,
        )
        engine.add_instrument(instrument)
        engine.add_data(feed)
        probe = Probe()
        engine.add_strategy(probe)
        engine.run()
        if probe.order is None or probe.order.status not in (
            OrderStatus.ACCEPTED, OrderStatus.PARTIALLY_FILLED, OrderStatus.FILLED, OrderStatus.CANCELED, OrderStatus.EXPIRED,
        ):
            raise ValueError("Nautilus did not accept or expire the probe order")
        return _result(probe.filled, probe.value / probe.filled if probe.filled else None)
    finally:
        engine.dispose()


def _result(lots, average):
    return {"filled_lots": lots, "average_price_usdt": round(average, 8) if lots else None}


def _mean_median(values: list[float]) -> dict:
    if not values:
        # No honest quote to average: absent, never a zero that reads as free.
        return {"mean": None, "median": None}
    return {"mean": round(statistics.fmean(values), 6), "median": round(statistics.median(values), 6)}


def cost_report(events: list[Event], tick: Decimal, *, fee_bps: float = 0.0, modeled_slip_bps: float = 0.0) -> dict:
    """Measured spread beside the modeled one, over every quote the tape holds.

    One `fill_cost_breakdown` per book state (after each snapshot/depth row,
    trades do not move the book), then the mean and median of its
    `measured_half_spread_bps` and signed `spread_gap_bps`. Both probes face
    the initial snapshot quote, the first two-sided state in this series.

    A one-sided, crossed or non-finite quote contributes nothing but is still
    counted, so `quotes_unmeasured` states the absence instead of a zero.

    shortcut: quotes are sampled per book update, not per fill; the engines
    report no fill timestamp, so the book at each fill cannot be located.
    """
    book: dict[str, dict[int, int]] = {"bid": {}, "ask": {}}
    best: dict[str, int | None] = {"bid": None, "ask": None}
    breakdowns = []
    for row in events:
        if row.kind == "trade":
            continue
        side = row.side
        if row.lots:
            book[side][row.ticks] = row.lots
            if best[side] is None or (row.ticks > best[side] if side == "bid" else row.ticks < best[side]):
                best[side] = row.ticks
        else:
            book[side].pop(row.ticks, None)
            if row.ticks == best[side]:
                best[side] = (max if side == "bid" else min)(book[side], default=None)
        bid, ask = best["bid"], best["ask"]
        breakdowns.append(fill_cost_breakdown(
            fee_bps, modeled_slip_bps,
            None if bid is None else float(bid * tick),
            None if ask is None else float(ask * tick),
        ))
    measured = [row["measured_half_spread_bps"] for row in breakdowns if row["measured_half_spread_bps"] is not None]
    gaps = [row["spread_gap_bps"] for row in breakdowns if row["spread_gap_bps"] is not None]
    return {
        "fee_bps": float(fee_bps),
        "modeled_slip_bps": float(modeled_slip_bps),
        "quotes": len(breakdowns),
        "quotes_measured": len(measured),
        "quotes_unmeasured": len(breakdowns) - len(measured),
        "measured_half_spread_bps": _mean_median(measured),
        "spread_gap_bps": _mean_median(gaps),
    }


def compare(
    events: list[Event], *, lots: int, tick: Decimal = TICK,
    fee_bps: float = 0.0, modeled_slip_bps: float = 0.0,
) -> dict:
    if tick not in SUPPORTED_TICKS:
        raise ValueError("expected a declared price tick of 0.1 or 0.01 USDT")
    tick = tick.normalize()
    if not events or events[0].ns <= 0 or any(e.kind not in KIND_ORDER for e in events):
        raise ValueError("expected timestamped snapshot, depth and trade events")
    if events != sorted(events, key=lambda e: (e.ns, KIND_ORDER[e.kind])):
        raise ValueError("expected chronologically ordered L2 and trade events")
    ns = events[0].ns
    book = {"bid": {}, "ask": {}}
    has_trade = False
    fingerprint = hashlib.sha256()
    for row in events:
        trade = row.kind == "trade"
        has_trade |= trade
        if row.side not in ({"buy", "sell"} if trade else {"bid", "ask"}) or row.ticks <= 0 or row.lots < 0:
            raise ValueError("invalid side, price or quantity on the tape")
        if (row.kind == "snapshot") != (row.ns == ns):
            raise ValueError("a single initial snapshot must occur strictly before subsequent updates")
        if trade and row.lots == 0:
            raise ValueError("trades need positive quantity")
        if row.kind == "snapshot" and row.lots:
            if row.ticks in book[row.side]:
                raise ValueError("duplicate price in the initial snapshot")
            book[row.side][row.ticks] = row.lots
        fingerprint.update(f"{row.ns},{row.kind},{row.side},{row.ticks},{row.lots}\n".encode("ascii"))
    if not has_trade or not all(book.values()):
        raise ValueError("need a two-sided initial snapshot and recorded trades")
    bid, ask = max(book["bid"]), min(book["ask"])
    if bid >= ask:
        raise ValueError("initial snapshot is crossed")
    if not 0 < lots <= book["ask"][ask]:
        raise ValueError("order size must be positive and no larger than the displayed ask")
    report = {
        "symbol": "BTCUSDT", "first_ns": ns, "last_ns": events[-1].ns, "events": len(events),
        "events_sha256": fingerprint.hexdigest(), "order_lots": lots, "price_tick_usdt": str(tick),
        "initial_bid_lots": book["bid"][bid], "initial_ask_lots": book["ask"][ask],
        "hftbacktest_version": version("hftbacktest"), "nautilus_version": version("nautilus-trader"),
    }
    report["costs"] = cost_report(events, tick, fee_bps=fee_bps, modeled_slip_bps=modeled_slip_bps)
    events = [row for row in events if row.kind != "snapshot" or row.lots]
    for name, price, resting in (("marketable", ask, False), ("resting", bid, True)):
        report[name] = {
            "limit_usdt": float(price * tick),
            "nautilus": _nautilus_fill(events, price, lots, resting, tick),
            "hftbacktest": _hft_fill(events, price, lots, resting, tick),
        }
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--depth", type=Path, required=True, help="Tardis incremental_book_L2 CSV[.gz]")
    parser.add_argument("--trades", type=Path, required=True, help="Tardis trades CSV[.gz]")
    parser.add_argument("--duration-ms", type=int, required=True)
    parser.add_argument("--lots", type=int, required=True, help="one lot is 0.001 BTC")
    parser.add_argument("--tick-size", type=Decimal, choices=SUPPORTED_TICKS, default=TICK,
                        help="venue price tick in USDT for the capture (default: %(default)s)")
    parser.add_argument("--fee-bps", type=float, default=0.0,
                        help="declared one-way fee in bps; the diagnostic charges none (default: %(default)s)")
    parser.add_argument("--modeled-slip-bps", type=float, default=0.0,
                        help="declared one-way slippage assumption in bps (default: %(default)s)")
    args = parser.parse_args()
    try:
        if not 1 <= args.duration_ms <= 60_000:
            raise ValueError("duration must be 1 ms to 60 seconds")
        depth = _read(args.depth, trades=False, first=None, duration_ms=args.duration_ms, tick=args.tick_size)
        if not depth:
            raise ValueError("no book data in the declared window")
        trades = _read(args.trades, trades=True, first=depth[0].ns, duration_ms=args.duration_ms, tick=args.tick_size)
        # shortcut: trade precedes depth on receiver-time ties; use source sequence metadata when available.
        events = sorted(depth + trades, key=lambda event: (event.ns, KIND_ORDER[event.kind]))
        print(json.dumps(compare(
            events, lots=args.lots, tick=args.tick_size,
            fee_bps=args.fee_bps, modeled_slip_bps=args.modeled_slip_bps,
        ), indent=2, allow_nan=False))
    except (KeyError, ArithmeticError, ValueError, OSError, EOFError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
