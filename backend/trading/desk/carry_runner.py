"""Cron-shaped tick for the carry paper book on public market data.

The spot leg prices on Binance spot; the short perp leg on Binance USD-M or,
where USD-M is unreachable (HTTP 451 from cloud hosts), on Hyperliquid.

One tick settles every scheduled funding event that is due (in order, never
skipping one), optionally opens the pair when the book is flat, and records
an exit-side mark while the pair is open. It never closes the pair: exiting is
an explicit operator command. Every request is public and keyless; nothing
here can place an order.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

import httpx

from trading.carry import SETTLEMENT_INTERVAL, SETTLEMENT_JITTER
from trading.desk.carry_paper import PaperCarryBook, PaperFunding, PaperQuote

SPOT_HOSTS = (
    "https://api.binance.com",
    "https://api1.binance.com",
    "https://data-api.binance.vision",
)
FAPI_HOSTS = ("https://fapi.binance.com",)
HL_INFO = "https://api.hyperliquid.xyz/info"
_HOUR = timedelta(hours=1)
_PERIOD_HOURS = int(SETTLEMENT_INTERVAL.removesuffix("h"))
# Binance publishes a settlement's row shortly after it happens; a tick that
# runs before that leaves the event pending rather than guessing a rate.
_JITTER = SETTLEMENT_JITTER.to_pytimedelta()

Getter = Callable[[str, dict], object]
Poster = Callable[[str, dict], object]


def _utc_ms(ms: int) -> datetime:
    return datetime.fromtimestamp(ms // 1000, timezone.utc).replace(microsecond=ms % 1000 * 1000)


def _decimal(raw) -> Decimal:
    try:
        value = Decimal(str(raw))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"invalid decimal {raw!r}") from exc
    if not value.is_finite():
        raise ValueError(f"non-finite decimal {raw!r}")
    return value


def _http_get(url: str, params: dict) -> object:
    response = httpx.get(url, params=params, timeout=10)
    response.raise_for_status()
    return response.json()


def _http_post(url: str, body: dict) -> object:
    response = httpx.post(url, json=body, timeout=10)
    response.raise_for_status()
    return response.json()


@dataclass
class BinancePublic:
    """Public Binance spot/USD-M reads with host fallback; `get` is injectable."""

    get: Getter = _http_get
    clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)

    def _first(self, hosts: tuple[str, ...], path: str, params: dict) -> object:
        errors = []
        for host in hosts:
            try:
                return self.get(host + path, params)
            except Exception as exc:  # noqa: BLE001 - every host failure is reported together
                errors.append(f"{host}: {exc}")
        raise ConnectionError("; ".join(errors))

    def _quote(self, symbol: str, venue: str, hosts, path: str) -> PaperQuote:
        row = self._first(hosts, path, {"symbol": symbol})
        observed = self.clock()
        if not isinstance(row, dict) or row.get("symbol") != symbol:
            raise ValueError(f"invalid {venue} book ticker for {symbol}")
        return PaperQuote(symbol, venue, observed, _decimal(row["bidPrice"]), _decimal(row["askPrice"]),
                          _decimal(row["bidQty"]), _decimal(row["askQty"]))

    def spot_quote(self, symbol: str) -> PaperQuote:
        return self._quote(symbol, "binance", SPOT_HOSTS, "/api/v3/ticker/bookTicker")

    def perp_quote(self, symbol: str) -> PaperQuote:
        return self._quote(symbol, "binance-usdm", FAPI_HOSTS, "/fapi/v1/ticker/bookTicker")

    def funding(self, symbol: str, scheduled: datetime, opened: datetime | None = None) -> PaperFunding | None:
        """The realized settlement for one scheduled time, or None if not yet published.

        USD-M charges the whole interval to whoever holds at the timestamp, so
        `opened` does not change the event."""
        start = int((scheduled - _JITTER).timestamp() * 1000)
        end = int((scheduled + _JITTER).timestamp() * 1000)
        rows = self._first(FAPI_HOSTS, "/fapi/v1/fundingRate",
                           {"symbol": symbol, "startTime": start, "endTime": end, "limit": 10})
        if not isinstance(rows, list):
            raise ValueError(f"invalid funding response for {symbol}")
        matches = [r for r in rows if isinstance(r, dict) and r.get("symbol") == symbol]
        if not matches:
            return None
        if len(matches) > 1:
            raise ValueError(f"ambiguous funding settlement for {symbol} at {scheduled.isoformat()}")
        row = matches[0]
        mark = row.get("markPrice")
        return PaperFunding(symbol, _utc_ms(int(row["fundingTime"])), _decimal(row["fundingRate"]),
                            _decimal(mark) if mark not in (None, "") else Decimal(0))


@dataclass
class HyperliquidCarry(BinancePublic):
    """Binance spot leg against the Hyperliquid perp, on public keyless reads.

    Hyperliquid funds hourly, so one 8h book settlement is the sum of the hourly
    payments inside its window that the pair actually held: rate = sum(rate_h *
    open_h) / mark, with mark the perp open at the settlement hour."""

    post: Poster = _http_post

    @staticmethod
    def coin(symbol: str) -> str:
        if not symbol.endswith("USDT") or len(symbol) <= 4:
            raise ValueError(f"expected a USDT symbol, got {symbol!r}")
        return symbol.removesuffix("USDT")

    def perp_quote(self, symbol: str) -> PaperQuote:
        book = self.post(HL_INFO, {"type": "l2Book", "coin": self.coin(symbol)})
        observed = self.clock()
        levels = book.get("levels") if isinstance(book, dict) else None
        if not isinstance(levels, list) or len(levels) != 2 or not levels[0] or not levels[1]:
            raise ValueError(f"invalid hyperliquid book for {symbol}")
        bid, ask = levels[0][0], levels[1][0]
        return PaperQuote(symbol, "hyperliquid", observed, _decimal(bid["px"]), _decimal(ask["px"]),
                          _decimal(bid["sz"]), _decimal(ask["sz"]))

    def funding(self, symbol: str, scheduled: datetime, opened: datetime | None = None) -> PaperFunding | None:
        coin = self.coin(symbol)
        start = scheduled - _PERIOD_HOURS * _HOUR
        hours = [start + i * _HOUR for i in range(1, _PERIOD_HOURS + 1)]
        if opened is not None:
            hours = [hour for hour in hours if hour > opened]
        ms = lambda at: int(at.timestamp() * 1000)  # noqa: E731
        rows = self.post(HL_INFO, {"type": "fundingHistory", "coin": coin,
                                   "startTime": ms(start + _JITTER), "endTime": ms(scheduled + _JITTER)})
        if not isinstance(rows, list):
            raise ValueError(f"invalid hyperliquid funding response for {symbol}")
        rates: dict[datetime, tuple[datetime, Decimal]] = {}
        for row in rows:
            if not isinstance(row, dict) or row.get("coin") != coin:
                continue
            at = _utc_ms(int(row["time"]))
            hour = (at + _HOUR / 2).replace(minute=0, second=0, microsecond=0)
            if abs(at - hour) > _JITTER or hour not in hours:
                continue
            if hour in rates:
                raise ValueError(f"ambiguous hyperliquid funding for {symbol} at {hour.isoformat()}")
            rates[hour] = (at, _decimal(row["fundingRate"]))
        if len(rates) < len(hours):
            return None
        candles = self.post(HL_INFO, {"type": "candleSnapshot", "req": {
            "coin": coin, "interval": "1h", "startTime": ms(start), "endTime": ms(scheduled + _JITTER)}})
        opens = {_utc_ms(int(c["t"])): _decimal(c["o"]) for c in candles if isinstance(c, dict)} \
            if isinstance(candles, list) else {}
        if any(hour not in opens for hour in [*hours, scheduled]):
            return None
        mark = opens[scheduled]
        payment = sum((rates[hour][1] * opens[hour] for hour in hours), Decimal(0))
        source_at = rates[hours[-1]][0] if hours else scheduled
        return PaperFunding(symbol, source_at, payment / mark, mark)


VENUES = {"binance-usdm": BinancePublic, "hyperliquid": HyperliquidCarry}


def tick(book: PaperCarryBook, venue: BinancePublic, *, enter: bool = False,
         max_settlements: int = 64) -> dict:
    """Advance the book once. Raises on unusable data; nothing half-books."""
    settled: list[str] = []
    pending = None
    for _ in range(max_settlements):
        due = book.next_settlement_due()
        if due is None or venue.clock() < due + _JITTER:
            break
        event = venue.funding(book.symbol, due, opened=book.opened_at())
        if event is None:
            pending = due.isoformat()
            break
        book.settle(venue.clock(), event)
        settled.append(due.isoformat())
    action = None
    state = book.totals().state
    if pending is None:
        if state == "flat" and enter:
            spot, perp = venue.spot_quote(book.symbol), venue.perp_quote(book.symbol)
            book.enter(venue.clock(), spot, perp)
            action, state = "entered", "open"
        elif state == "open":
            spot, perp = venue.spot_quote(book.symbol), venue.perp_quote(book.symbol)
            book.mark(venue.clock(), spot, perp)
            action = "marked"
    return {"state": state, "settled": settled, "funding_pending": pending, "action": action}


def close(book: PaperCarryBook, venue: BinancePublic) -> dict:
    """Exit both legs at current quotes once no scheduled funding is outstanding."""
    result = tick(book, venue)
    if result["funding_pending"] is not None:
        raise ValueError("cannot close while a due funding settlement is unpublished")
    book.exit(venue.clock(), venue.spot_quote(book.symbol), venue.perp_quote(book.symbol))
    return result | {"state": "closed", "action": "closed"}


__all__ = ["VENUES", "BinancePublic", "HyperliquidCarry", "close", "tick"]
