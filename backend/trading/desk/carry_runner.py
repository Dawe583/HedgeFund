"""Cron-shaped tick for the carry paper book on public Binance data.

One tick settles every scheduled funding event that is due (in order, never
skipping one), optionally opens the pair when the book is flat, and records
an exit-side mark while the pair is open. It never closes the pair: exiting is
an explicit operator command. Every request is public and keyless; nothing
here can place an order.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

import httpx

from trading.carry import SETTLEMENT_JITTER
from trading.desk.carry_paper import PaperCarryBook, PaperFunding, PaperQuote

SPOT_HOSTS = (
    "https://api.binance.com",
    "https://api1.binance.com",
    "https://data-api.binance.vision",
)
FAPI_HOSTS = ("https://fapi.binance.com",)
# Binance publishes a settlement's row shortly after it happens; a tick that
# runs before that leaves the event pending rather than guessing a rate.
_JITTER = SETTLEMENT_JITTER.to_pytimedelta()

Getter = Callable[[str, dict], object]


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

    def funding(self, symbol: str, scheduled: datetime) -> PaperFunding | None:
        """The realized settlement for one scheduled time, or None if not yet published."""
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


def tick(book: PaperCarryBook, venue: BinancePublic, *, enter: bool = False,
         max_settlements: int = 64) -> dict:
    """Advance the book once. Raises on unusable data; nothing half-books."""
    settled: list[str] = []
    pending = None
    for _ in range(max_settlements):
        due = book.next_settlement_due()
        if due is None or venue.clock() < due + _JITTER:
            break
        event = venue.funding(book.symbol, due)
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


__all__ = ["BinancePublic", "close", "tick"]
