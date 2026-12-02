"""The carry paper book read surface: read-only, never created, exact cash."""

import hashlib
from datetime import timedelta
from decimal import Decimal

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.routers.trading import router
from trading.config import get_settings
from trading.desk import carry_paper
from tests_trading.test_carry_paper import CLOSE, OPEN, SETTLE, _close, _funding, _open

D = Decimal


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADING_DATA_DIR", str(tmp_path / "data"))
    get_settings.cache_clear()
    app = FastAPI()
    app.include_router(router)
    try:
        yield TestClient(app), carry_paper.carry_paper_db_path()
    finally:
        get_settings.cache_clear()


def _book(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    return carry_paper.PaperCarryBook.create(
        path, symbol="BTCUSDT", quantity=D("2"),
        spot_fee_bps=D("10"), perp_fee_bps=D("20"), max_quote_age=timedelta(seconds=2),
    )


def test_absent_book_is_reported_and_never_created(api):
    client, path = api
    body = client.get("/api/trading/carry-book").json()
    assert body["state"] == "absent"
    assert body["path"] == str(path)
    assert body["totals"] is None and body["events"] == []
    assert not path.exists() and not path.parent.exists()


def test_invalid_file_is_reported_without_writing(api):
    client, path = api
    path.parent.mkdir(parents=True)
    path.write_bytes(b"not sqlite at all")
    body = client.get("/api/trading/carry-book").json()
    assert body["state"] == "invalid"
    assert body["note"]
    assert path.read_bytes() == b"not sqlite at all"


def test_flat_book_has_config_and_zero_totals(api):
    client, path = api
    _book(path)
    body = client.get("/api/trading/carry-book").json()
    assert body["state"] == "flat"
    assert (body["symbol"], body["quantity"], body["max_quote_age_s"]) == ("BTCUSDT", "2", 2.0)
    assert body["entry"] is None and body["next_settlement_due"] is None
    assert D(body["totals"]["net"]) == 0


def test_open_book_shows_entry_legs_and_next_due_settlement(api):
    client, path = api
    book = _book(path)
    _open(book)
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    body = client.get("/api/trading/carry-book").json()
    assert body["state"] == "open"
    assert (body["entry"]["spot_price"], body["entry"]["perp_price"]) == ("100", "101")
    assert body["exit"] is None
    assert body["next_settlement_due"] == "2026-01-01T08:00:00.000000+00:00"
    assert D(body["totals"]["fees"]) == book.totals().fees
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before


def test_closed_round_trip_reconciles_with_the_book(api):
    client, path = api
    book = _book(path)
    _open(book)
    assert book.settle(SETTLE, _funding())
    _close(book)
    body = client.get("/api/trading/carry-book").json()
    cash = book.totals()
    assert body["state"] == "closed"
    assert body["settlements_booked"] == 1 and body["next_settlement_due"] is None
    assert body["exit"]["at"] == CLOSE.isoformat(timespec="microseconds")
    assert body["entry"]["at"] == OPEN.isoformat(timespec="microseconds")
    totals = {k: D(v) for k, v in body["totals"].items()}
    assert totals == {"spot_pnl": cash.spot_pnl, "perp_pnl": cash.perp_pnl,
                      "funding": cash.funding, "fees": cash.fees, "net": cash.net}
    assert [e["kind"] for e in body["events"]] == ["close", "funding", "open"]
    funding = body["events"][1]
    assert (funding["rate"], funding["mark"], D(funding["funding"]), D(funding["net"])) == ("0.001", "110", D("0.22"), D("0.22"))


def test_open_book_serves_capital_accounting_without_mutation(api):
    client, path = api
    path.parent.mkdir(parents=True, exist_ok=True)
    book = carry_paper.PaperCarryBook.create(
        path, symbol="BTCUSDT", quantity=D("2"), spot_fee_bps=D("10"), perp_fee_bps=D("20"),
        max_quote_age=timedelta(seconds=2),
        capital=carry_paper.CarryCapitalConfig("crypto_high_risk", D(2), D("0.01"), D("0.04")),
    )
    _open(book)
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    capital = client.get("/api/trading/carry-book").json()["capital"]
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before
    assert capital["declared"] is True and capital["risk_profile"] == "crypto_high_risk"
    assert capital["committed"] == "301.604" and capital["valuation"] == "realized_only"
