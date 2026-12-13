import datetime as dt

import pytest

from trading.desk.marked_risk import instrument_id, marked_exposure

NOW = dt.datetime(2026, 12, 13, 18, tzinfo=dt.UTC)
AGE = dt.timedelta(minutes=5)
BTC = str(instrument_id("BTC"))


def report(*, price=100, stamp=NOW, pending=(), books=None):
    if books is None:
        trade = {"symbol": "BTCUSDT", "qty": 2, "side": "long", "opened_at": NOW - AGE}
        books = {"main": [trade], "crypto": [{**trade, "symbol": "BTC", "side": "short"}], "tradflow": []}
    return marked_exposure(books, {BTC: (price, stamp)}, pending, asof=NOW, max_age=AGE)


def test_offsetting_books_keep_gross_and_pending_separate():
    result = report(pending=(15, 10))
    assert (result["gross"], result["net"], result["pending_notional"]) == (400, 0, 25)
    assert result["observed_by_symbol"][BTC]["books"] == ["crypto", "main"]


@pytest.mark.parametrize("stamp", [NOW - AGE * 2, NOW + AGE, NOW.replace(tzinfo=None)])
def test_invalid_or_future_marks_are_not_flat(stamp):
    assert report(stamp=stamp)["gross"] is None


def test_missing_book_or_pending_evidence_is_not_zero():
    assert report(books={"main": [], "crypto": []})["gross"] is None
    assert report(pending=None)["gross"] is None
