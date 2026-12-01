"""Offline sandbox for one fixed-quantity long-spot / short-perp round trip.

Both legs commit locally or neither does. This has no order-routing or desk
roster integration, and the simulated fills do not model legging or latency.
"""

from __future__ import annotations

import os
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pandas as pd

from trading.carry import SETTLEMENT_INTERVAL, SETTLEMENT_JITTER

_PERIOD = pd.Timedelta(SETTLEMENT_INTERVAL).to_pytimedelta()
_JITTER = SETTLEMENT_JITTER.to_pytimedelta()
_ZERO = Decimal(0)
_US = timedelta(microseconds=1)


@dataclass(frozen=True)
class PaperQuote:
    """Observed top of book; `at` is when the quote became observable."""

    symbol: str
    venue: str
    at: datetime
    bid: Decimal
    ask: Decimal
    bid_quantity: Decimal
    ask_quantity: Decimal


@dataclass(frozen=True)
class PaperFunding:
    symbol: str
    at: datetime
    rate: Decimal
    mark: Decimal


@dataclass(frozen=True)
class CarryCash:
    state: str
    spot_pnl: Decimal
    perp_pnl: Decimal
    funding: Decimal
    fees: Decimal

    @property
    def net(self) -> Decimal:
        return self.spot_pnl + self.perp_pnl + self.funding - self.fees


def _utc(at: datetime) -> datetime:
    if at.utcoffset() is None:
        raise ValueError("paper carry timestamps must be timezone-aware")
    return at.astimezone(timezone.utc)


def _stamp(at: datetime) -> str:
    return at.isoformat(timespec="microseconds")


def _floor_settlement(at: datetime) -> datetime:
    hours = _PERIOD // timedelta(hours=1)
    return at.replace(hour=at.hour // hours * hours, minute=0, second=0, microsecond=0)


@dataclass(frozen=True)
class PaperCarryBook:
    path: Path
    symbol: str
    quantity: Decimal
    spot_fee_bps: Decimal
    perp_fee_bps: Decimal
    max_quote_age: timedelta

    @classmethod
    def create(cls, path: Path, *, symbol: str, quantity: Decimal, spot_fee_bps: Decimal,
               perp_fee_bps: Decimal, max_quote_age: timedelta) -> PaperCarryBook:
        if not symbol.isascii() or not symbol.isalnum() or symbol != symbol.upper():
            raise ValueError("expected an uppercase Binance symbol")
        if not quantity.is_finite() or quantity <= 0:
            raise ValueError("paper quantity must be finite and positive")
        if any(not fee.is_finite() or fee < 0 for fee in (spot_fee_bps, perp_fee_bps)):
            raise ValueError("paper fees must be finite and nonnegative")
        if max_quote_age < timedelta(0):
            raise ValueError("max quote age must be nonnegative")
        path = path.absolute()
        os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        book = cls(path, symbol, quantity, spot_fee_bps, perp_fee_bps, max_quote_age)
        with closing(book._connect()) as db, db:
            db.executescript("""
                BEGIN;
                CREATE TABLE paper_carry_config (
                    symbol TEXT NOT NULL, quantity TEXT NOT NULL,
                    spot_fee_bps TEXT NOT NULL, perp_fee_bps TEXT NOT NULL,
                    max_quote_age_us INTEGER NOT NULL
                );
                CREATE TABLE paper_carry_events (
                    id INTEGER PRIMARY KEY, kind TEXT NOT NULL, at TEXT NOT NULL,
                    spot_price TEXT, perp_price TEXT, spot_quote_at TEXT, perp_quote_at TEXT,
                    settlement_at TEXT UNIQUE, source_at TEXT, rate TEXT, mark TEXT,
                    spot_pnl TEXT NOT NULL DEFAULT '0', perp_pnl TEXT NOT NULL DEFAULT '0',
                    funding TEXT NOT NULL DEFAULT '0', fees TEXT NOT NULL DEFAULT '0'
                );
            """)
            db.execute("INSERT INTO paper_carry_config VALUES (?, ?, ?, ?, ?)", (
                symbol, str(quantity), str(spot_fee_bps), str(perp_fee_bps), max_quote_age // _US,
            ))
        return book

    @classmethod
    def resume(cls, path: Path) -> PaperCarryBook:
        path = path.absolute()
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            try:
                config = db.execute("SELECT * FROM paper_carry_config").fetchone()
            except sqlite3.OperationalError as exc:
                raise ValueError("not a paper carry database") from exc
        if config is None:
            raise ValueError("not an initialized paper carry database")
        symbol, quantity, spot_fee, perp_fee, age = config
        return cls(path, symbol, Decimal(quantity), Decimal(spot_fee), Decimal(perp_fee), age * _US)

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path.as_uri() + "?mode=rw", uri=True)
        db.row_factory = sqlite3.Row
        return db

    @staticmethod
    def _state(db: sqlite3.Connection) -> tuple[str, sqlite3.Row | None]:
        transition = db.execute(
            "SELECT * FROM paper_carry_events WHERE kind IN ('open', 'close') ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if transition is None:
            return "flat", None
        return ("open" if transition["kind"] == "open" else "closed"), transition

    @staticmethod
    def _next_settlement(db: sqlite3.Connection, opened: str) -> datetime:
        prior = db.execute("SELECT MAX(settlement_at) FROM paper_carry_events").fetchone()[0]
        return _floor_settlement(datetime.fromisoformat(prior or opened)) + _PERIOD

    @staticmethod
    def _check_clock(db: sqlite3.Connection, at: datetime) -> None:
        last = db.execute("SELECT at FROM paper_carry_events ORDER BY id DESC LIMIT 1").fetchone()
        if last is not None and _stamp(at) < last["at"]:
            raise ValueError("paper carry event precedes the ledger clock")

    def _price(self, at: datetime, quote: PaperQuote | None, *,
               venue: str, buy: bool) -> tuple[Decimal, str]:
        if quote is None or quote.symbol != self.symbol or quote.venue != venue:
            raise ValueError(f"missing matching {venue} quote")
        quote_at = _utc(quote.at)
        age = at - quote_at
        if not timedelta(0) <= age <= self.max_quote_age:
            raise ValueError(f"{venue} quote is stale or in the future")
        if not (quote.bid.is_finite() and quote.ask.is_finite() and 0 < quote.bid <= quote.ask):
            raise ValueError(f"invalid {venue} spread")
        available = quote.ask_quantity if buy else quote.bid_quantity
        if not available.is_finite() or available < self.quantity:
            raise ValueError(f"insufficient {venue} quantity")
        return (quote.ask if buy else quote.bid), _stamp(quote_at)

    def enter(self, at: datetime, spot: PaperQuote | None, perp: PaperQuote | None) -> None:
        self._transition(at, spot, perp, opening=True)

    def exit(self, at: datetime, spot: PaperQuote | None, perp: PaperQuote | None) -> None:
        self._transition(at, spot, perp, opening=False)

    def _transition(self, at: datetime, spot: PaperQuote | None, perp: PaperQuote | None,
                    *, opening: bool) -> None:
        at = _utc(at)
        spot_price, spot_at = self._price(at, spot, venue="binance", buy=opening)
        perp_price, perp_at = self._price(at, perp, venue="binance-usdm", buy=not opening)
        fees = self.quantity * (spot_price * self.spot_fee_bps + perp_price * self.perp_fee_bps) / 10_000
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self._check_clock(db, at)
            state, last = self._state(db)
            if state != ("flat" if opening else "open"):
                raise ValueError("paper carry round trip is in the wrong state")
            spot_pnl = perp_pnl = _ZERO
            if not opening:
                if _stamp(at) <= last["at"]:
                    raise ValueError("exit must be after entry")
                if self._next_settlement(db, last["at"]) <= at:
                    raise ValueError("cannot exit while scheduled funding is due")
                spot_pnl = self.quantity * (spot_price - Decimal(last["spot_price"]))
                perp_pnl = self.quantity * (Decimal(last["perp_price"]) - perp_price)
            db.execute(
                "INSERT INTO paper_carry_events "
                "(kind, at, spot_price, perp_price, spot_quote_at, perp_quote_at, spot_pnl, perp_pnl, fees)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                ("open" if opening else "close", _stamp(at), str(spot_price), str(perp_price), spot_at, perp_at,
                 str(spot_pnl), str(perp_pnl), str(fees)),
            )

    def settle(self, received_at: datetime, event: PaperFunding) -> bool:
        """Book the next due marked event once; an identical retry returns False."""
        at, source_at = _utc(received_at), _utc(event.at)
        scheduled = _floor_settlement(source_at + _PERIOD / 2)
        if at < max(source_at, scheduled):
            raise ValueError("paper funding is in the future")
        if event.symbol != self.symbol or abs(source_at - scheduled) > _JITTER:
            raise ValueError("paper funding symbol or 8h schedule does not match")
        if not event.mark.is_finite() or event.mark <= 0:
            raise ValueError("funding requires a finite positive mark")
        if not event.rate.is_finite():
            raise ValueError("funding requires a finite signed rate")
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            prior = db.execute(
                "SELECT source_at, rate, mark FROM paper_carry_events WHERE settlement_at = ?",
                (_stamp(scheduled),),
            ).fetchone()
            if prior is not None:
                if (_stamp(source_at), event.rate, event.mark) != (
                    prior["source_at"], Decimal(prior["rate"]), Decimal(prior["mark"]),
                ):
                    raise ValueError("conflicting funding settlement")
                return False
            self._check_clock(db, at)
            state, last = self._state(db)
            if state != "open" or scheduled != self._next_settlement(db, last["at"]):
                raise ValueError("funding must be the next scheduled event of an open pair")
            db.execute(
                "INSERT INTO paper_carry_events (kind, at, settlement_at, source_at, rate, mark, funding)"
                " VALUES ('funding', ?, ?, ?, ?, ?, ?)",
                (_stamp(at), _stamp(scheduled), _stamp(source_at), str(event.rate), str(event.mark),
                 str(self.quantity * event.mark * event.rate)),
            )
            return True

    def totals(self) -> CarryCash:
        """Realized cash and fees only; no mark-to-market or capital-return claim."""
        with closing(self._connect()) as db:
            db.execute("BEGIN")
            state, _ = self._state(db)
            rows = db.execute("SELECT spot_pnl, perp_pnl, funding, fees FROM paper_carry_events").fetchall()
        return CarryCash(state, *(sum((Decimal(row[i]) for row in rows), _ZERO) for i in range(4)))


def carry_paper_db_path() -> Path:
    """Where the scratch carry book lives beside the desk's data dir."""
    from trading.config import get_settings

    return Path(get_settings().data_dir).resolve() / "carry-paper" / "book.db"


def read_snapshot(path: Path, *, event_limit: int = 50) -> dict:
    """Read a carry book without opening it for writing.

    Returns the config, the round-trip state with its entry and exit legs, the
    next scheduled settlement while open, realized totals and the newest
    events. Decimal values stay strings so nothing is rounded on the way out.
    """
    path = path.absolute()
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        try:
            config = db.execute("SELECT * FROM paper_carry_config").fetchone()
            db.execute("BEGIN")
            state, last = PaperCarryBook._state(db)
            opened = db.execute(
                "SELECT * FROM paper_carry_events WHERE kind = 'open' ORDER BY id DESC LIMIT 1"
            ).fetchone()
            rows = db.execute("SELECT spot_pnl, perp_pnl, funding, fees FROM paper_carry_events").fetchall()
            settlements = db.execute(
                "SELECT COUNT(*) FROM paper_carry_events WHERE kind = 'funding'"
            ).fetchone()[0]
            next_due = PaperCarryBook._next_settlement(db, last["at"]) if state == "open" else None
            events = db.execute(
                "SELECT * FROM paper_carry_events ORDER BY id DESC LIMIT ?", (event_limit,)
            ).fetchall()
        except sqlite3.OperationalError as exc:
            raise ValueError("not a paper carry database") from exc
    if config is None:
        raise ValueError("not an initialized paper carry database")
    totals = CarryCash(state, *(sum((Decimal(row[i]) for row in rows), _ZERO) for i in range(4)))

    def leg(row: sqlite3.Row | None) -> dict | None:
        if row is None:
            return None
        return {"at": row["at"], "spot_price": row["spot_price"], "perp_price": row["perp_price"],
                "spot_quote_at": row["spot_quote_at"], "perp_quote_at": row["perp_quote_at"]}

    return {
        "symbol": config["symbol"],
        "quantity": config["quantity"],
        "spot_fee_bps": config["spot_fee_bps"],
        "perp_fee_bps": config["perp_fee_bps"],
        "max_quote_age_s": config["max_quote_age_us"] / 1_000_000,
        "state": state,
        "entry": leg(opened),
        "exit": leg(last) if state == "closed" else None,
        "settlements_booked": settlements,
        "next_settlement_due": _stamp(next_due) if next_due is not None else None,
        "totals": {
            "spot_pnl": str(totals.spot_pnl), "perp_pnl": str(totals.perp_pnl),
            "funding": str(totals.funding), "fees": str(totals.fees), "net": str(totals.net),
        },
        "events": [
            {key: row[key] for key in ("id", "kind", "at", "spot_price", "perp_price", "settlement_at",
                                       "source_at", "rate", "mark", "spot_pnl", "perp_pnl", "funding", "fees")}
            | {"net": str(Decimal(row["spot_pnl"]) + Decimal(row["perp_pnl"]) + Decimal(row["funding"]) - Decimal(row["fees"]))}
            for row in events
        ],
    }
