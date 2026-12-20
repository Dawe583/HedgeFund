import datetime as dt
import sqlite3
from contextlib import closing

import pytest

from trading.desk.marked_risk import (
    BOOK_FOLDERS,
    book_positions,
    cross_book_marked_risk,
    instrument_id,
    marked_exposure,
)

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


def _desk(path, rows=()):
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("create table open_positions (symbol text, side text, qty real, opened_at text)")
        db.executemany("insert into open_positions values (?,?,?,?)", rows)
    return path


def test_an_absent_book_is_unread_never_empty(tmp_path):
    absent = tmp_path / "desk.db"
    assert book_positions(absent) is None
    assert not absent.exists()  # mode=ro, so asking cannot create the book
    report = cross_book_marked_risk(
        {"main": absent}, tmp_path / "paper_admissions.db", asof=NOW, max_age=AGE,
        mark=lambda iid: (100.0, NOW),
    )
    assert (report["gross"], report["net"], report["pending_notional"]) == (None, None, None)
    assert report["available"] is False
    assert report["books"] == {"main": "unavailable"}
    assert report["issues"] == ["book_set_incomplete", "main:book_unavailable", "pending_unavailable"]


def test_a_row_that_cannot_be_dated_is_named_not_dropped(tmp_path):
    path = _desk(tmp_path / "desk.db", [("BTC", "long", 2, None)])
    assert book_positions(path) == ([], [f"{BTC}:position_unreadable"])
    report = cross_book_marked_risk(
        {"main": path}, tmp_path / "paper_admissions.db", asof=NOW, max_age=AGE,
        mark=lambda iid: (100.0, NOW),
    )
    assert report["gross"] is None
    assert f"main:{BTC}:position_unreadable" in report["issues"]


def test_an_observed_empty_book_makes_an_absent_sidecar_a_measured_zero(tmp_path):
    books = {
        name: _desk(tmp_path / folder / "hyperliquid-paper" / "desk.db")
        for name, folder in BOOK_FOLDERS.items()
    }
    report = cross_book_marked_risk(
        books, tmp_path / "paper_admissions.db", asof=NOW, max_age=AGE,
        mark=lambda iid: (100.0, NOW),
    )
    assert (report["gross"], report["net"], report["pending_notional"]) == (0, 0, 0)
    assert (report["available"], report["pending"], report["issues"]) == (True, [], [])
    assert set(report["books"].values()) == {"observed"}
