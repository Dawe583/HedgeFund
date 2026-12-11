"""The fund overview: ledger wealth beside the engine's figure, never summed,
and the reconciliation between the two statements about the same money.

Each state the design calls first-class is measured here: no engine ever
ran, a dollar figure no rate converts, an account with nothing on record,
a mapping pointed at air. Every name and amount is invented.
"""

from __future__ import annotations

import datetime
import sqlite3

import pytest

from app import models
from app.database import SessionLocal, engine

TODAY = datetime.date.today().isoformat()


def _institution(client, name="BitDesk") -> int:
    return client.post("/api/institutions", json={"name": name, "type": "broker"}).json()["id"]


def _snapshot_with_holding(client, institution_id: int, value: float, date: str = TODAY) -> None:
    sid = client.post(
        f"/api/institutions/{institution_id}/snapshots", json={"date": date}
    ).json()["id"]
    r = client.post(
        f"/api/snapshots/{sid}/holdings",
        json={"asset_name": "Desk basket", "asset_class": "equity", "value": value, "currency": "EUR"},
    )
    assert r.status_code in (200, 201), r.text


def _anchor(client, institution_id: int, amount: float, date: str = TODAY, currency: str = "EUR") -> None:
    r = client.post(
        f"/api/institutions/{institution_id}/cash-anchors",
        json={"date": date, "amount": amount, "currency": currency},
    )
    assert r.status_code in (200, 201), r.text


@pytest.fixture
def engine_tables():
    """The equity table, as Alembic would have migrated it, with nothing in it
    after the test — the wealth schema sweep does not know the trading tables,
    so this fixture sweeps its own."""
    from trading.models import Base as TradingBase

    TradingBase.metadata.create_all(bind=engine)
    yield
    with engine.begin() as conn:
        conn.execute(TradingBase.metadata.tables["equity_points"].delete())


def _equity_point(value: float, ts: str = "2026-11-26 00:19:00") -> None:
    from trading.models import EquityPoint

    with SessionLocal() as db:
        db.add(EquityPoint(bot="portfolio", ts=datetime.datetime.fromisoformat(ts), equity=value))
        db.commit()


def _seed_usd(rate: float = 2.0, day: str = TODAY) -> None:
    """The ECB said two dollars to the euro on the day in force: a dollar
    figure converts at half, and the tests below count on exactly that."""
    with SessionLocal() as db:
        db.add(models.FxRate(base="EUR", currency="USD", rate=rate, as_of=day,
                             fetched_at=datetime.datetime.now(datetime.timezone.utc).isoformat()))
        db.commit()


def _overview(client) -> dict:
    r = client.get("/api/overview/fund")
    assert r.status_code == 200, r.text
    return r.json()


# --- total wealth: the ledger's own figure, never reimplemented -------------


def test_the_total_is_the_dashboards_own_figure(client):
    iid = _institution(client)
    _snapshot_with_holding(client, iid, 1000)
    overview = _overview(client)
    summary = client.get("/api/dashboard/summary").json()
    assert overview["total_wealth"]["net_worth"] == summary["net_worth"] == 1000


def test_engine_equity_never_enters_net_worth(client, engine_tables):
    """D13: the broker statement already contains the money; an engine row
    beside it is a comparison, not an addition."""
    iid = _institution(client)
    _snapshot_with_holding(client, iid, 1000)
    before = _overview(client)["total_wealth"]["net_worth"]
    _equity_point(9_999_999)
    after = _overview(client)["total_wealth"]["net_worth"]
    assert before == after == 1000


# --- the engine's figure, honestly absent or honestly present ---------------


def test_an_engine_that_never_ran_is_a_state_not_an_error(client):
    equity = _overview(client)["trading_equity"]
    assert equity["available"] is False
    assert equity["value"] is None
    assert equity["as_of"] is None


def test_the_latest_portfolio_equity_is_reported_with_its_time(client, engine_tables):
    _equity_point(1100.5)
    equity = _overview(client)["trading_equity"]
    assert equity["available"] is True
    assert equity["value"] == 1100.5
    assert equity["as_of"].startswith("2026-11-26")
    assert equity["source"] == "equity_points"


def test_a_dollar_figure_no_rate_converts_is_not_passed_through(client, engine_tables):
    """Without a stored rate, `value_base` is None — a dollar figure read as
    euro would be the wrong answer wearing the right one's clothes."""
    _equity_point(1100)
    equity = _overview(client)["trading_equity"]
    assert equity["available"] is True
    assert equity["value_base"] is None


def test_engine_equity_converts_at_the_day_in_force(client, engine_tables):
    _equity_point(1100)
    _seed_usd(2.0)
    assert _overview(client)["trading_equity"]["value_base"] == 550.0


# --- the reconciliation: what is missing is said, never pretended ------------


def test_no_mapping_and_no_engine_are_both_said(client):
    recon = _overview(client)["reconciliation"]
    assert "no-mapping" in recon["missing"]
    assert "no-engine-equity" in recon["missing"]
    assert recon["gap"] is None
    assert recon["statement_total"] is None


def test_the_gap_is_the_statement_minus_the_engine(client, engine_tables):
    iid = _institution(client)
    client.put("/api/overview/trading-account", json={"institution_id": iid})
    _snapshot_with_holding(client, iid, 1000)
    _anchor(client, iid, 500)
    _equity_point(1200, f"{TODAY} 00:19:00")
    _seed_usd(2.0)  # the engine's 1,200 dollars are 600 euro

    recon = _overview(client)["reconciliation"]
    assert recon["missing"] == []
    assert recon["institution_name"] == "BitDesk"
    assert recon["statement_positions"] == 1000
    assert recon["statement_cash"] == 500
    assert recon["statement_total"] == 1500
    assert recon["statement_date"] == TODAY
    assert recon["engine_equity_base"] == 600
    # Positive: the ledger reads more than the engine believes it holds.
    assert recon["gap"] == pytest.approx(900)


@pytest.mark.parametrize("has_later_equity", [False, True])
def test_reconciliation_uses_the_statement_day_not_later_flows_equity_or_fx(client, engine_tables, has_later_equity):
    day = (datetime.date.today() - datetime.timedelta(days=2)).isoformat()
    iid = _institution(client)
    other = _institution(client, "Other bank")
    client.put("/api/overview/trading-account", json={"institution_id": iid})
    _snapshot_with_holding(client, iid, 1000, day)
    _anchor(client, iid, 1000, day, "USD")
    transfer = client.post("/api/transfers", json={
        "date": TODAY, "from_institution_id": iid, "to_institution_id": other,
        "amount": 100, "currency": "EUR", "to_currency": "EUR",
    })
    assert transfer.status_code in (200, 201), transfer.text
    _equity_point(1000, f"{day} 09:00:00")
    _equity_point(1200, f"{day} 22:00:00")
    if has_later_equity:
        _equity_point(1600, f"{TODAY} 00:19:00")
    _seed_usd(2.0, day)
    _seed_usd(4.0)

    overview = _overview(client)
    assert overview["trading_equity"]["value"] == (1600 if has_later_equity else 1200)
    recon = overview["reconciliation"]
    assert recon["statement_cash"] == 500
    assert recon["statement_positions"] == 1000
    assert recon["engine_as_of"] == f"{day}T22:00:00"
    assert recon["engine_equity_base"] == 600
    assert recon["gap"] == 900


def test_future_fx_cannot_make_historical_statement_comparable(client, engine_tables):
    day = (datetime.date.today() - datetime.timedelta(days=2)).isoformat()
    iid = _institution(client)
    client.put("/api/overview/trading-account", json={"institution_id": iid})
    _anchor(client, iid, 500, day, "USD")
    _equity_point(1200, f"{day} 00:19:00")
    _seed_usd()

    recon = _overview(client)["reconciliation"]
    assert recon["statement_total"] is None
    assert recon["gap"] is None
    assert "statement-unconvertible" in recon["missing"]


@pytest.mark.parametrize("outside_value", ["scheduled income", "closed holding"])
def test_unconvertible_amounts_outside_statement_value_do_not_hide_gap(client, engine_tables, outside_value):
    day = (datetime.date.today() - datetime.timedelta(days=2)).isoformat()
    prior = (datetime.date.today() - datetime.timedelta(days=3)).isoformat()
    iid = _institution(client)
    _anchor(client, iid, 500, day)
    _equity_point(1200, f"{day} 00:19:00")
    _seed_usd(day=day)
    if outside_value == "scheduled income":
        response = client.post("/api/income-sources", json={
            "name": "Later payday", "amount": 200, "kind": "active", "category": "salary",
            "frequency": "one_off", "start_date": TODAY, "currency": "JPY", "institution_id": iid,
        })
    else:
        sid = client.post(f"/api/institutions/{iid}/snapshots", json={"date": prior}).json()["id"]
        made = client.post(f"/api/snapshots/{sid}/holdings", json={
            "asset_name": "Desk basket", "asset_class": "equity", "value": 1000, "currency": "JPY",
        })
        assert made.status_code == 201, made.text
        response = client.post("/api/transactions", json={
            "kind": "close", "institution_id": iid, "asset_name": "Desk basket",
            "date": day, "amount": 500, "currency": "EUR",
        })
    assert response.status_code == 201, response.text
    mapping = client.put("/api/overview/trading-account", json={"institution_id": iid})
    assert mapping.json()["gap"] == -100


def test_reconciliation_alert_keeps_its_date_when_the_feed_is_full(client, engine_tables, monkeypatch):
    from app.routers import intelligence

    day = (datetime.date.today() - datetime.timedelta(days=2)).isoformat()
    iid = _institution(client)
    _anchor(client, iid, 500, day)
    _equity_point(1200, f"{day} 08:00:00")
    _seed_usd(day=day)
    client.put("/api/overview/trading-account", json={"institution_id": iid})
    risk_alert = intelligence.AlertItem(
        ts=datetime.datetime.now(datetime.UTC), severity="warning",
        kind="rail-veto", source="trading", title="Risk veto", detail="Position cap",
    )
    monkeypatch.setattr(intelligence, "_tables", lambda _: {"risk_events"})
    monkeypatch.setattr(intelligence, "_risk_alerts", lambda *_: [risk_alert] * 200)
    items = client.get("/api/alerts").json()["items"]
    assert len(items) == 200
    alert = items[-1]
    assert alert["kind"] == "reconciliation-gap"
    assert alert["ts"].startswith(f"{day}T08:00:00")
    assert day in alert["detail"]


def test_no_equity_on_statement_day_means_no_gap(client, engine_tables):
    day = (datetime.date.today() - datetime.timedelta(days=2)).isoformat()
    iid = _institution(client)
    client.put("/api/overview/trading-account", json={"institution_id": iid})
    _anchor(client, iid, 500, day)
    _equity_point(1200, f"{TODAY} 00:19:00")
    _seed_usd()

    recon = _overview(client)["reconciliation"]
    assert recon["gap"] is None
    assert recon["missing"] == ["no-engine-equity-on-statement-date"]


def test_an_account_with_nothing_on_record_says_no_statement(client):
    iid = _institution(client)
    client.put("/api/overview/trading-account", json={"institution_id": iid})
    recon = _overview(client)["reconciliation"]
    assert "no-statement" in recon["missing"]
    assert recon["gap"] is None


def test_a_mapping_pointed_at_air_is_said(client, engine_tables):
    iid = _institution(client)
    client.put("/api/overview/trading-account", json={"institution_id": iid})
    client.delete(f"/api/institutions/{iid}")
    recon = _overview(client)["reconciliation"]
    assert "institution-gone" in recon["missing"]
    assert "no-mapping" not in recon["missing"]


def test_an_unconvertible_engine_figure_blocks_the_gap_honestly(client, engine_tables):
    iid = _institution(client)
    client.put("/api/overview/trading-account", json={"institution_id": iid})
    _anchor(client, iid, 500)
    _equity_point(1200, f"{TODAY} 00:19:00")  # no USD rate seeded

    recon = _overview(client)["reconciliation"]
    assert "equity-unconvertible" in recon["missing"]
    assert recon["gap"] is None
    assert recon["statement_total"] == 500


def test_a_cash_only_statement_is_a_statement(client, engine_tables):
    iid = _institution(client)
    client.put("/api/overview/trading-account", json={"institution_id": iid})
    _anchor(client, iid, 800)
    _equity_point(1600, f"{TODAY} 00:19:00")
    _seed_usd(2.0)

    recon = _overview(client)["reconciliation"]
    assert recon["missing"] == []
    assert recon["statement_positions"] is None or recon["statement_positions"] == 0
    assert recon["statement_total"] == 800
    assert recon["gap"] == pytest.approx(0)


# --- the paper books: three isolated engines, marked beside the ledger -------


# The columns `_paper_books` reads, and nothing else. Invented books under
# tmp_path: a real desk.db is the owner's own record and is never opened here.
BOOK_SCHEMA = """
create table equity_points (id integer primary key, bot text not null, ts text not null, equity real not null);
create table open_positions (id integer primary key, symbol text not null, side text not null, qty real not null, entry_price real not null, opened_at text);
create table trades (id integer primary key, symbol text, side text, qty real, entry_price real, exit_price real, entry_time text, exit_time text, pnl real not null);
create table candles (symbol text not null, open_time integer not null, close real not null);
"""


def _paper_book(root, folder: str, points: list[tuple[str, float]], positions: list[tuple] = ()):
    """One paper book, laid out as the desks write it: `<root>/<folder>/hyperliquid-paper/desk.db`."""
    path = root / folder / "hyperliquid-paper" / "desk.db"
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.executescript(BOOK_SCHEMA)
    con.executemany("insert into equity_points (bot, ts, equity) values ('portfolio', ?, ?)", points)
    rows = []
    for position in positions:
        symbol, qty, entry, *rest = position
        rows.append((symbol, "long", qty, entry, rest[0] if rest else None))
    con.executemany("insert into open_positions (symbol, side, qty, entry_price, opened_at) values (?, ?, ?, ?, ?)", rows)
    con.commit()
    con.close()
    return path


def _freeze_paper_time(monkeypatch):
    from app.routers import overview

    class Clock(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.datetime.combine(
                datetime.datetime.now(datetime.UTC).date(), datetime.time(13, tzinfo=datetime.UTC)
            ).astimezone(tz)

    # Keep SQLite's UTC date filter on the real UTC date while fixing the hour.
    from types import SimpleNamespace

    monkeypatch.setattr(overview, "dt", SimpleNamespace(datetime=Clock, UTC=datetime.UTC))
    return Clock.now(datetime.UTC)


def _only_these_books(monkeypatch, tmp_path, root):
    monkeypatch.setenv("TRADING_DATA_DIR", str(root / "data"))
    # Use a private test store, never the owner's recorded quotes.
    import quant.store as quant_store

    monkeypatch.setattr(quant_store, "DB_PATH", tmp_path / "quant.db")


def test_three_paper_books_are_reported_and_summed(client, monkeypatch, tmp_path):
    """Main, crypto and TradFlow are three isolated books; the overview counts
    all three, and a book's equity stays beside ledger wealth, never inside it."""
    clock = _freeze_paper_time(monkeypatch)
    start = clock.replace(hour=12).isoformat()
    current = clock.isoformat()
    root = tmp_path / "state"
    before_midnight = (clock - datetime.timedelta(hours=14)).isoformat()
    _paper_book(root, "data", [(start, 1000.0), (current, 1050.0)],
                positions=[("MAINCO", 1.0, 100.0, before_midnight)])
    _paper_book(root, "data-crypto", [(current, 2000.0)], positions=[("CRYPTOC", 1.0, 7.0, current)])
    _paper_book(root, "data-tradflow", [(current, 500.0)])
    _only_these_books(monkeypatch, tmp_path, root)
    from quant import store

    now = int(clock.timestamp())
    midnight = int(clock.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
    store.upsert_funding([
        {"symbol": symbol, "ts": ts, "venue": "hyperliquid", "source": "hyperliquid",
         "mark_price": price, **dict.fromkeys(("rate", "oracle_price", "open_interest", "day_volume", "premium"))}
        for symbol, ts, price in (
            ("MAINCO-USD", midnight - 60, 90.0),
            ("MAINCO-USD", now, 110.0),
            ("CRYPTOC-USD", now, 6.0),
        )
    ])

    overview = _overview(client)
    paper = overview["paper"]
    assert paper["available"] is True
    assert paper["main_equity"] == 1060
    assert paper["crypto_equity"] == 1999
    assert paper["tradflow_equity"] == 500
    assert paper["total_equity"] == 3559
    assert paper["day_realized_pnl"] == 50
    assert paper["day_unrealized_pnl"] == 19
    assert paper["day_pnl"] == 69
    assert paper["open_positions"] == 2
    assert paper["unpriced_positions"] == 0
    # D13: the books are a comparison line, not ledger wealth.
    assert overview["total_wealth"]["net_worth"] == 0


def test_day_pnl_subtracts_the_window_start_unrealized_of_positions_closed_today(client, monkeypatch, tmp_path):
    """A close realizes the position's whole lifetime move; only the part since
    the book's first equity point belongs to the displayed day's marked P/L."""
    clock = _freeze_paper_time(monkeypatch)
    start = clock.replace(hour=0, minute=0, second=30).isoformat()
    current = clock.isoformat()
    root = tmp_path / "state"
    path = _paper_book(root, "data", [(start, 1000.0), (current, 1040.0)])
    _paper_book(root, "data-crypto", [(current, 2000.0)])
    _paper_book(root, "data-tradflow", [(current, 500.0)])
    _only_these_books(monkeypatch, tmp_path, root)

    entered = (clock - datetime.timedelta(hours=17)).isoformat()
    exited = clock.replace(hour=12).isoformat()
    con = sqlite3.connect(path)
    con.execute(
        """insert into trades (symbol, side, qty, entry_price, exit_price, entry_time, exit_time, pnl)
           values ('MAINCO', 'long', 2.0, 100.0, 120.0, ?, ?, 40.0)""",
        (entered, exited),
    )
    con.commit()
    con.close()

    from quant import store

    midnight = int(clock.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
    store.upsert_funding([
        {"symbol": "MAINCO-USD", "ts": midnight - 60, "venue": "hyperliquid", "source": "hyperliquid",
         "mark_price": 110.0, **dict.fromkeys(("rate", "oracle_price", "open_interest", "day_volume", "premium"))}
    ])

    paper = _overview(client)["paper"]
    assert paper["day_realized_pnl"] == 40
    assert paper["day_unrealized_pnl"] == -20
    assert paper["day_pnl"] == 20


def test_a_close_before_the_first_equity_point_is_not_subtracted_again(client, monkeypatch, tmp_path):
    clock = _freeze_paper_time(monkeypatch)
    start = clock.replace(hour=12, minute=30).isoformat()
    current = clock.isoformat()
    root = tmp_path / "state"
    path = _paper_book(root, "data", [(start, 1040.0), (current, 1045.0)])
    _paper_book(root, "data-crypto", [(current, 2000.0)])
    _paper_book(root, "data-tradflow", [(current, 500.0)])
    _only_these_books(monkeypatch, tmp_path, root)

    entered = (clock - datetime.timedelta(hours=17)).isoformat()
    exited = clock.replace(hour=12).isoformat()
    con = sqlite3.connect(path)
    con.execute(
        """insert into trades (symbol, side, qty, entry_price, exit_price, entry_time, exit_time, pnl)
           values ('MAINCO', 'long', 2.0, 100.0, 120.0, ?, ?, 40.0)""",
        (entered, exited),
    )
    con.commit()
    con.close()

    paper = _overview(client)["paper"]
    assert paper["day_realized_pnl"] == 5
    assert paper["day_unrealized_pnl"] == 0
    assert paper["day_pnl"] == 5


def test_day_pnl_is_unknown_when_a_window_start_mark_is_missing(client, monkeypatch, tmp_path):
    clock = _freeze_paper_time(monkeypatch)
    start = clock.replace(hour=12).isoformat()
    current = clock.isoformat()
    root = tmp_path / "state"
    before_start = (clock - datetime.timedelta(hours=2)).isoformat()
    _paper_book(root, "data", [(start, 1000.0), (current, 1050.0)],
                positions=[("MAINCO", 1.0, 100.0, before_start)])
    _paper_book(root, "data-crypto", [(current, 2000.0)])
    _paper_book(root, "data-tradflow", [(current, 500.0)])
    _only_these_books(monkeypatch, tmp_path, root)

    from quant import store

    store.upsert_funding([
        {"symbol": "MAINCO-USD", "ts": int(clock.timestamp()), "venue": "hyperliquid", "source": "hyperliquid",
         "mark_price": 110.0, **dict.fromkeys(("rate", "oracle_price", "open_interest", "day_volume", "premium"))}
    ])

    paper = _overview(client)["paper"]
    assert paper["day_realized_pnl"] == 50
    assert paper["day_unrealized_pnl"] is None
    assert paper["day_pnl"] is None


def test_a_paper_book_missing_from_disk_is_skipped_not_invented(client, monkeypatch, tmp_path):
    root = tmp_path / "state"
    _paper_book(root, "data", [(datetime.datetime.now(datetime.UTC).isoformat(), 1050.0)])
    _only_these_books(monkeypatch, tmp_path, root)

    paper = _overview(client)["paper"]
    assert paper["available"] is True
    assert paper["main_equity"] == 1050
    assert paper["crypto_equity"] is None
    assert paper["tradflow_equity"] is None
    assert paper["total_equity"] is None
    assert paper["day_pnl"] is None


def test_paper_marks_refuse_other_venues_and_stale_observations(monkeypatch, tmp_path):
    from app.routers.overview import PAPER_MARK_MAX_AGE, _paper_mark
    from quant import store

    _only_these_books(monkeypatch, tmp_path, tmp_path)
    now = 1_800_000_000
    store.upsert_funding([
        {"symbol": "BTC-USD", "ts": ts, "venue": venue, "source": source, "mark_price": 100.0,
         **dict.fromkeys(("rate", "oracle_price", "open_interest", "day_volume", "premium"))}
        for venue, source, ts in (
            ("hyperliquid", "hyperliquid", now - PAPER_MARK_MAX_AGE - 1),
            ("hyperliquid", "hyperliquid", now + 1),
            ("binance", "binance", now),
            ("hyperliquid", "yahoo", now),
        )
    ])
    assert _paper_mark("BTCUSDT", now) is None


def test_paper_equity_without_a_record_is_not_inferred_from_default_capital(client, monkeypatch, tmp_path):
    root = tmp_path / "state"
    _paper_book(root, "data", [], positions=[("MAINCO", 1.0, 100.0)])
    _only_these_books(monkeypatch, tmp_path, root)
    paper = _overview(client)["paper"]
    assert paper["available"] is False
    assert paper["total_equity"] is None
    assert paper["open_positions"] == 1


# --- the mapping itself ------------------------------------------------------


def test_the_mapping_refuses_an_institution_that_is_not_there(client):
    r = client.put("/api/overview/trading-account", json={"institution_id": 999})
    assert r.status_code == 404


def test_the_mapping_can_be_changed(client):
    first, second = _institution(client, "Desk One"), _institution(client, "Desk Two")
    r = client.put("/api/overview/trading-account", json={"institution_id": first})
    assert r.status_code == 200, r.text
    assert r.json()["institution_id"] == first
    r = client.put("/api/overview/trading-account", json={"institution_id": second})
    assert r.json()["institution_id"] == second
    assert "no-mapping" not in r.json()["missing"]
