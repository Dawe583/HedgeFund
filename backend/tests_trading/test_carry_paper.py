import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from trading.desk import carry_paper


D = Decimal
OPEN = datetime(2026, 1, 1, 7, 59, 30, tzinfo=timezone.utc)
SETTLE = OPEN + timedelta(seconds=30)
CLOSE = SETTLE + timedelta(minutes=1)


def _quote(venue, at, bid, ask, quantity="2"):
    return carry_paper.PaperQuote("BTCUSDT", venue, at, D(bid), D(ask), D(quantity), D(quantity))


def _funding(rate="0.001", mark="110", at=SETTLE):
    return carry_paper.PaperFunding("BTCUSDT", at, D(rate), D(mark))


@pytest.fixture
def book(tmp_path):
    return carry_paper.PaperCarryBook.create(
        tmp_path / "carry.db", symbol="BTCUSDT", quantity=D("2"),
        spot_fee_bps=D("10"), perp_fee_bps=D("20"), max_quote_age=timedelta(seconds=2),
    )


def _open(book):
    book.enter(OPEN, _quote("binance", OPEN, "99", "100"), _quote("binance-usdm", OPEN, "101", "102"))


def _close(book, at=CLOSE):
    book.exit(at, _quote("binance", at, "105", "106"), _quote("binance-usdm", at, "102", "103"))


@pytest.mark.parametrize("rate, funding, net", [
    ("0.001", "0.22", "4.994"),
    ("-0.001", "-0.22", "4.554"),
])
def test_reconciles_both_legs_marked_funding_and_fees_on_the_persisted_ledger(book, rate, funding, net):
    _open(book)
    assert book.settle(SETTLE, _funding(rate=rate))
    _close(book)

    totals = carry_paper.PaperCarryBook.resume(book.path).totals()
    assert totals.state == "closed"
    assert totals.spot_pnl == D("10")
    assert totals.perp_pnl == D("-4")
    assert totals.funding == D(funding)
    assert totals.fees == D("1.226")
    assert totals.net == D(net)


@pytest.mark.parametrize("defect", ["missing", "stale", "future", "insufficient", "wrong_market", "wrong_symbol"])
def test_unusable_leg_cannot_leave_a_half_open_pair(book, defect):
    spot = _quote("binance", OPEN, "99", "100")
    perp = _quote("binance-usdm", OPEN, "101", "102")
    bad_perp = {
        "missing": None,
        "stale": replace(perp, at=OPEN - timedelta(seconds=3)),
        "future": replace(perp, at=OPEN + timedelta(microseconds=1)),
        "insufficient": replace(perp, bid_quantity=D("1.99")),
        "wrong_market": replace(perp, venue="binance"),
        "wrong_symbol": replace(perp, symbol="ETHUSDT"),
    }[defect]

    with pytest.raises(ValueError):
        book.enter(OPEN, spot, bad_perp)
    totals = book.totals()
    assert (totals.state, totals.net) == ("flat", D("0"))


def test_missing_leg_at_exit_leaves_the_hedge_intact_across_restart(book):
    _open(book)
    at = OPEN + timedelta(seconds=1)
    with pytest.raises(ValueError):
        book.exit(at, _quote("binance", at, "105", "106"), None)
    resumed = carry_paper.PaperCarryBook.resume(book.path)
    totals = resumed.totals()
    assert (totals.state, totals.spot_pnl, totals.perp_pnl, totals.fees) == ("open", 0, 0, D("0.604"))
    _close(resumed, at)
    assert resumed.totals().net == D("4.774")


def test_missing_invalid_or_conflicting_settlement_cannot_advance_cash_or_close(book):
    _open(book)
    with pytest.raises(ValueError, match="funding"):
        _close(book)
    with pytest.raises(ValueError, match="mark"):
        book.settle(SETTLE, _funding(mark="0"))
    later = SETTLE + timedelta(hours=8)
    with pytest.raises(ValueError, match="next"):
        book.settle(later, _funding(at=later))
    assert book.totals().funding == 0

    raw = SETTLE + timedelta(milliseconds=10)
    event = _funding(at=raw)
    with pytest.raises(ValueError, match="future"):
        book.settle(SETTLE, event)
    assert book.settle(raw, event)
    restarted = carry_paper.PaperCarryBook.resume(book.path)
    assert not restarted.settle(CLOSE, event)
    with pytest.raises(ValueError, match="conflicting"):
        restarted.settle(CLOSE, replace(event, rate=D("0.002")))
    _close(restarted)
    assert not book.settle(CLOSE, event)
    assert book.totals().funding == D("0.22")


def test_entry_on_settlement_boundary_does_not_earn_that_settlement(book):
    book.enter(SETTLE, _quote("binance", SETTLE, "99", "100"),
               _quote("binance-usdm", SETTLE, "101", "102"))
    with pytest.raises(ValueError, match="next"):
        book.settle(SETTLE, _funding())
    _close(book)
    assert book.totals().funding == 0


def test_restart_preserves_the_schedule_for_consecutive_settlements(book):
    _open(book)
    assert book.settle(SETTLE, _funding())
    resumed = carry_paper.PaperCarryBook.resume(book.path)
    second = SETTLE + timedelta(hours=8)
    event = _funding(rate="-0.002", mark="120", at=second - timedelta(milliseconds=25))
    assert resumed.settle(second, event)
    _close(resumed, second + timedelta(minutes=1))
    assert resumed.totals().funding == D("-0.26")
    assert resumed.totals().net == D("4.514")


def test_restarted_concurrent_writers_book_the_settlement_once(book):
    _open(book)
    resumed = carry_paper.PaperCarryBook.resume(book.path)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda worker: worker.settle(SETTLE, _funding()), (book, resumed)))
    assert sorted(results) == [False, True]
    assert resumed.totals().funding == D("0.22")


def test_scratch_factory_refuses_existing_owner_database(book, tmp_path):
    owner_path = tmp_path / "owner.db"
    with closing(sqlite3.connect(owner_path)) as db, db:
        db.execute("CREATE TABLE owner_ledger (id INTEGER)")
    before = owner_path.read_bytes()

    with pytest.raises(FileExistsError):
        carry_paper.PaperCarryBook.create(
            owner_path, symbol=book.symbol, quantity=book.quantity,
            spot_fee_bps=book.spot_fee_bps, perp_fee_bps=book.perp_fee_bps,
            max_quote_age=book.max_quote_age,
        )
    with pytest.raises(ValueError, match="not a paper carry database"):
        carry_paper.PaperCarryBook.resume(owner_path)
    assert owner_path.read_bytes() == before
