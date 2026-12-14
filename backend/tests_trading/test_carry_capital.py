"""Capital accounting, marks and the cron tick for the carry paper book."""

import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from trading.desk import carry_paper, carry_runner
from tests_trading.test_carry_paper import CLOSE, OPEN, SETTLE, _close, _funding, _open, _quote

D = Decimal


def _create(path, **capital):
    return carry_paper.PaperCarryBook.create(
        path, symbol="BTCUSDT", quantity=D("2"), spot_fee_bps=D("10"), perp_fee_bps=D("20"),
        max_quote_age=timedelta(seconds=2), capital=carry_paper.CarryCapitalConfig(**capital),
    )


@pytest.mark.parametrize("capital, message", [
    ({"perp_leverage": D(2)}, "requires a declared risk profile"),
    ({"risk_profile": "crypto_standard", "perp_leverage": D(5)}, "exceeds"),
    ({"risk_profile": "unlevered_conservative", "perp_leverage": D("1.5")}, "exceeds"),
    ({"risk_profile": "nope"}, "unknown risk_profile"),
    ({"perp_leverage": D("0.5")}, "at least 1x"),
    ({"risk_profile": "crypto_high_risk", "perp_leverage": D(2), "maintenance_margin_rate": D("0.5")},
     "maintenance margin"),
    ({"cash_hurdle_apr": D("-0.01")}, "hurdle"),
])
def test_leverage_is_bounded_by_the_declared_risk_profile_and_nothing_is_created(tmp_path, capital, message):
    path = tmp_path / "carry.db"
    with pytest.raises(ValueError, match=message):
        _create(path, **capital)
    assert not path.exists()


def test_capital_is_null_until_open_then_realized_only_until_marked(tmp_path):
    book = _create(tmp_path / "carry.db", risk_profile="crypto_high_risk", perp_leverage=D(2))
    capital = carry_paper.read_snapshot(book.path)["capital"]
    assert capital["declared"] and capital["perp_leverage"] == "2"
    assert capital["committed"] is None and capital["valuation"] is None
    _open(book)
    capital = carry_paper.read_snapshot(book.path)["capital"]
    # spot 2*100 + perp margin 2*101/2 + entry fees 0.2 + 0.404
    assert capital["committed"] == "301.604"
    assert capital["valuation"] == "realized_only"
    assert capital["margin_headroom"] is None and capital["return_on_capital"] is None


def test_marks_value_the_exit_side_and_report_margin_headroom_and_hurdle(tmp_path):
    book = _create(tmp_path / "carry.db", risk_profile="crypto_high_risk", perp_leverage=D(2),
                   maintenance_margin_rate=D("0.01"), cash_hurdle_apr=D("0.0365"))
    _open(book)
    assert book.settle(SETTLE, _funding(rate="0.001", mark="110"))
    at = OPEN + timedelta(days=1)
    book.mark(at, _quote("binance", at, "104", "105"), _quote("binance-usdm", at, "105", "106"))
    capital = carry_paper.read_snapshot(book.path)["capital"]
    # realized: funding 0.22 - fees 0.604; marks: spot +8, perp 2*(101-106) = -10
    assert capital["valuation"] == "mark" and capital["valued_at"] == carry_paper._stamp(at)
    assert capital["marked_net"] == "-2.384"
    assert D(capital["return_on_capital"]) == (D("-2.384") / D("301.604")).quantize(D("1e-8"))
    assert capital["hurdle"] == "0.0301604"  # 301.604 * 3.65% * 1/365
    assert capital["perp_margin_equity"] == "91.22"  # 101 - 10 + 0.22
    assert capital["maintenance_margin"] == "2.12"
    assert capital["margin_headroom"] == "89.1"
    assert capital["liquidation_price"] == "150.11"  # (101 + 202 + 0.22) / (2 * 1.01)
    assert capital["gross_to_capital"] == "1.3329"  # (200 + 202) / 301.604


def test_closed_pair_is_valued_at_its_exit_legs(tmp_path):
    book = _create(tmp_path / "carry.db")
    _open(book)
    book.settle(SETTLE, _funding())
    _close(book)
    capital = carry_paper.read_snapshot(book.path)["capital"]
    assert capital["valuation"] == "exit" and capital["marked_net"] == "4.994"
    assert capital["committed"] == "402.604"  # 1x: full perp notional posted
    assert capital["margin_headroom"] is None


def test_marks_require_an_open_pair_fresh_quotes_and_a_monotonic_clock(tmp_path):
    book = _create(tmp_path / "carry.db")
    at = OPEN + timedelta(hours=1)
    with pytest.raises(ValueError, match="only an open pair"):
        book.mark(OPEN, _quote("binance", OPEN, "1", "2"), _quote("binance-usdm", OPEN, "1", "2"))
    _open(book)
    with pytest.raises(ValueError, match="stale"):
        book.mark(at, _quote("binance", OPEN, "1", "2"), _quote("binance-usdm", at, "1", "2"))
    book.mark(at, _quote("binance", at, "1", "2"), _quote("binance-usdm", at, "1", "2"))
    earlier = at - timedelta(minutes=1)
    with pytest.raises(ValueError, match="precedes"):
        book.mark(earlier, _quote("binance", earlier, "1", "2"), _quote("binance-usdm", earlier, "1", "2"))


def test_legacy_book_without_capital_tables_reads_as_undeclared_1x(tmp_path):
    book = _create(tmp_path / "carry.db")
    _open(book)
    with closing(sqlite3.connect(book.path)) as db, db:
        db.execute("DROP TABLE paper_carry_capital")
        db.execute("DROP TABLE paper_carry_marks")
    resumed = carry_paper.PaperCarryBook.resume(book.path)
    assert resumed.capital.perp_leverage == 1
    capital = carry_paper.read_snapshot(book.path)["capital"]
    assert capital["declared"] is False and capital["committed"] == "402.604"
    at = OPEN + timedelta(minutes=5)
    resumed.mark(at, _quote("binance", at, "99", "100"), _quote("binance-usdm", at, "101", "102"))
    assert carry_paper.read_snapshot(book.path)["capital"]["valuation"] == "mark"


class FakeBinance:
    def __init__(self, now, settlements=None):
        self.now, self.settlements, self.calls = now, settlements or {}, []

    def get(self, url, params):
        self.calls.append(url)
        if url.endswith("/api/v3/ticker/bookTicker"):
            return {"symbol": params["symbol"], "bidPrice": "99", "askPrice": "100", "bidQty": "5", "askQty": "5"}
        if url.endswith("/fapi/v1/ticker/bookTicker"):
            return {"symbol": params["symbol"], "bidPrice": "101", "askPrice": "102", "bidQty": "5", "askQty": "5"}
        if url.endswith("/fapi/v1/fundingRate"):
            return [
                {"symbol": params["symbol"], "fundingTime": ms, "fundingRate": rate, "markPrice": "110"}
                for ms, rate in self.settlements.items() if params["startTime"] <= ms <= params["endTime"]
            ]
        raise AssertionError(url)

    def venue(self):
        return carry_runner.BinancePublic(get=self.get, clock=lambda: self.now)


def _ms(at):
    return int(at.timestamp() * 1000)


def test_tick_enters_settles_each_due_event_in_order_and_marks(tmp_path):
    book = _create(tmp_path / "carry.db", risk_profile="crypto_high_risk", perp_leverage=D(2))
    fake = FakeBinance(OPEN)
    assert carry_runner.tick(book, fake.venue()) == {
        "state": "flat", "settled": [], "funding_pending": None, "action": None}
    assert carry_runner.tick(book, fake.venue(), enter=True)["action"] == "entered"

    first, second = SETTLE, SETTLE + timedelta(hours=8)
    fake.settlements = {_ms(first): "0.0001", _ms(second): "-0.0002"}
    fake.now = second + timedelta(minutes=1)
    result = carry_runner.tick(book, fake.venue())
    assert result["settled"] == [first.isoformat(), second.isoformat()]
    assert result["action"] == "marked" and result["funding_pending"] is None
    assert book.totals().funding == D("2") * D("110") * (D("0.0001") - D("0.0002"))
    assert carry_paper.read_snapshot(book.path)["capital"]["valuation"] == "mark"


def test_unpublished_settlement_leaves_the_book_untouched_and_blocks_close(tmp_path):
    book = _create(tmp_path / "carry.db")
    fake = FakeBinance(OPEN)
    carry_runner.tick(book, fake.venue(), enter=True)
    fake.now = SETTLE + timedelta(minutes=1)
    result = carry_runner.tick(book, fake.venue())
    assert result == {"state": "open", "settled": [], "funding_pending": SETTLE.isoformat(), "action": None}
    with pytest.raises(ValueError, match="unpublished"):
        carry_runner.close(book, fake.venue())
    assert book.totals().state == "open"
    fake.settlements = {_ms(SETTLE): "0.001"}
    assert carry_runner.close(book, fake.venue())["state"] == "closed"
    assert book.totals().state == "closed"


def test_tick_never_closes_and_spot_falls_back_to_the_public_data_host(tmp_path):
    book = _create(tmp_path / "carry.db")
    fake = FakeBinance(OPEN)

    def restricted(url, params):
        if url.startswith(("https://api.binance.com", "https://api1.binance.com")):
            raise ConnectionError("451")
        return fake.get(url, params)

    venue = carry_runner.BinancePublic(get=restricted, clock=lambda: fake.now)
    carry_runner.tick(book, venue, enter=True)
    fake.now = OPEN + timedelta(seconds=1)
    assert carry_runner.tick(book, venue)["state"] == "open"
    assert book.totals().state == "open"


def test_all_hosts_failing_raises_with_every_error(tmp_path):
    book = _create(tmp_path / "carry.db")

    def down(url, params):
        raise ConnectionError("451 restricted")

    venue = carry_runner.BinancePublic(get=down, clock=lambda: OPEN)
    with pytest.raises(ConnectionError, match="data-api.binance.vision: 451 restricted"):
        carry_runner.tick(book, venue, enter=True)
    assert book.totals().state == "flat"


def test_cli_init_rejects_unprofiled_leverage_and_reports_capital(tmp_path, capsys):
    from scripts import carry_paper_tick

    path = tmp_path / "carry" / "book.db"
    with pytest.raises(ValueError, match="declared risk profile"):
        carry_paper_tick.main(["--path", str(path), "init", "--quantity", "0.01", "--perp-leverage", "2"])
    out = carry_paper_tick.main(["--path", str(path), "init", "--quantity", "0.01",
                                 "--risk-profile", "crypto_high_risk", "--perp-leverage", "2"])
    assert out["action"] == "created" and out["capital"]["perp_leverage"] == "2"


class FakeHyperliquid(FakeBinance):
    """Binance spot book, Hyperliquid perp book, hourly funding and 1h candle opens."""

    def __init__(self, now, rates, opens):
        super().__init__(now)
        self.rates, self.opens = rates, opens

    def post(self, url, body):
        coin = body["coin"] if "coin" in body else body["req"]["coin"]
        assert url == carry_runner.HL_INFO and coin == "BTC"
        if body["type"] == "l2Book":
            return {"coin": "BTC", "levels": [[{"px": "101", "sz": "5", "n": 1}], [{"px": "102", "sz": "5", "n": 1}]]}
        if body["type"] == "fundingHistory":
            return [{"coin": "BTC", "fundingRate": rate, "premium": "0", "time": _ms(at) + 40}
                    for at, rate in self.rates.items() if body["startTime"] <= _ms(at) <= body["endTime"]]
        if body["type"] == "candleSnapshot":
            return [{"t": _ms(at), "o": px, "s": "BTC", "i": "1h"} for at, px in self.opens.items()]
        raise AssertionError(body)

    def venue(self):
        return carry_runner.HyperliquidCarry(get=self.get, post=self.post, clock=lambda: self.now)


def _hl_book(tmp_path):
    return carry_paper.PaperCarryBook.create(
        tmp_path / "hl.db", symbol="BTCUSDT", quantity=D("2"), spot_fee_bps=D("10"), perp_fee_bps=D("5"),
        max_quote_age=timedelta(seconds=2), perp_venue="hyperliquid",
        capital=carry_paper.CarryCapitalConfig("crypto_high_risk", D(2)),
    )


def test_hyperliquid_perp_settles_only_the_hours_the_pair_held(tmp_path):
    settlement = datetime(2026, 1, 1, 8, tzinfo=timezone.utc)
    hours = [settlement - timedelta(hours=h) for h in range(8)]
    rates = {at: "0.0001" for at in hours}
    opens = {at: str(100 + at.hour) for at in hours}
    book = _hl_book(tmp_path)
    assert carry_paper.PaperCarryBook.resume(book.path).perp_venue == "hyperliquid"
    fake = FakeHyperliquid(datetime(2026, 1, 1, 5, 30, tzinfo=timezone.utc), rates, opens)
    assert carry_runner.tick(book, fake.venue(), enter=True)["action"] == "entered"

    fake.now = settlement + carry_runner._JITTER + timedelta(seconds=1)
    result = carry_runner.tick(book, fake.venue())
    assert result["settled"] == [settlement.isoformat()] and result["action"] == "marked"
    with closing(sqlite3.connect(book.path)) as db:
        rate, mark, funding = db.execute(
            "SELECT rate, mark, funding FROM paper_carry_events WHERE kind = 'funding'").fetchone()
    # held 06:00, 07:00 and 08:00 only: 0.0001 * (106 + 107 + 108) / 108 per unit of mark
    assert D(mark) == 108 and D(rate) == D("0.0001") * 321 / 108
    assert D(funding) == D("2") * D("0.0001") * 321


def test_hyperliquid_funding_waits_for_every_hour_in_the_window(tmp_path):
    settlement = datetime(2026, 1, 1, 8, tzinfo=timezone.utc)
    hours = [settlement - timedelta(hours=h) for h in range(8)]
    book = _hl_book(tmp_path)
    fake = FakeHyperliquid(datetime(2026, 1, 1, 5, 30, tzinfo=timezone.utc),
                           {at: "0.0001" for at in hours if at.hour != 7}, {at: "100" for at in hours})
    carry_runner.tick(book, fake.venue(), enter=True)
    fake.now = settlement + carry_runner._JITTER + timedelta(seconds=1)
    assert carry_runner.tick(book, fake.venue())["funding_pending"] == settlement.isoformat()


def test_unknown_perp_venue_is_refused(tmp_path):
    with pytest.raises(ValueError, match="perp venue"):
        carry_paper.PaperCarryBook.create(
            tmp_path / "x.db", symbol="BTCUSDT", quantity=D("1"), spot_fee_bps=D("0"), perp_fee_bps=D("0"),
            max_quote_age=timedelta(seconds=2), perp_venue="okx")


def test_cli_tick_refuses_a_resumed_book_on_the_wrong_perp_venue(tmp_path):
    from scripts import carry_paper_tick

    path = tmp_path / "carry.db"
    carry_paper_tick.main([
        "--path", str(path), "init", "--quantity", "0.01",
        "--risk-profile", "crypto_high_risk", "--perp-leverage", "2",
    ])
    assert carry_paper.PaperCarryBook.resume(path).perp_venue == "binance-usdm"
    with pytest.raises(ValueError, match="refusing to mix evidence venues"):
        carry_paper_tick.main([
            "--path", str(path), "tick", "--enter", "--require-perp-venue", "hyperliquid",
        ])
