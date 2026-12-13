"""The quant data plane P0-P4: providers, store, ingest, read-only API.

Every test builds its own SQLite file and hands the ingest step a fake
provider, so a run offline says exactly what a run online says. Nothing here
places an order or touches the ledger; this is a data plane.
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from app import market
from app.main import app
from quant import ingest, providers, store


@pytest.fixture
def db(tmp_path, monkeypatch):
    path = tmp_path / "quant.db"
    monkeypatch.setattr(store, "DB_PATH", path)
    return path


# --- P0-P4 schema -----------------------------------------------------------


def test_feature_snapshot_excludes_forming_bar_and_uses_close_time(db, monkeypatch):
    monkeypatch.setattr(ingest.time, "time", lambda: 7500)
    store.upsert_bars([
        {"venue": "hyperliquid", "symbol": "BTC-USD", "timeframe": "1h", "ts": ts,
         "open": price, "high": price, "low": price, "close": price, "volume": 1,
         "trades": None, "source": "test", "ingested_at": "now"}
        for ts, price in [(0, 100), (3600, 110), (7200, 999)]
    ], db)
    ingest.ingest_features(db)
    rows = store.latest_features("BTC-USD", path=db)
    assert {row["ts"] for row in rows} == {7200}
    assert next(row["value"] for row in rows if row["feature"] == "close") == 110


def test_macro_retains_successful_sources_when_one_fails(db, monkeypatch):
    def fred(series):
        if series == "DGS2":
            raise TimeoutError
        return {"date": "2026-12-10", "value": 4.2}

    monkeypatch.setattr(market, "fred_latest", fred)
    monkeypatch.setattr(market, "ecb_latest", lambda *_: {"date": "2026-12-10", "value": 1.1})
    monkeypatch.setattr(market, "get_history", lambda *_: [])
    ingest.ingest_macro(db)
    assert store.latest_macro("DGS10", path=db)[0]["value"] == 4.2
    assert not store.latest_macro("DGS2", path=db)
    assert store.latest_macro("EURUSD", path=db)[0]["source"] == "ecb"


def test_the_new_tables_exist(db):
    with store.connect() as con:
        names = {r["name"] for r in con.execute("select name from sqlite_master where type='table'")}
    assert {"derivatives", "orderbook", "options", "onchain", "filings", "macro"} <= names


def test_coverage_counts_the_new_tables(db):
    store.upsert_derivatives([{
        "venue": "binance", "symbol": "BTC-USD", "ts": 100, "funding_rate": 0.0001,
        "mark_price": 101.0, "index_price": 100.0, "basis": 1.0, "basis_pct": 1.0,
        "source": "binance",
    }])
    counts = store.coverage()["counts"]
    assert counts["derivatives"] == 1
    assert {"orderbook", "options", "onchain", "filings"} <= set(counts)


# --- P0: funding, open interest, mark/index, basis --------------------------


def test_derivatives_upsert_is_keyed_and_idempotent(db):
    row = {"venue": "bybit", "symbol": "BTC-USD", "ts": 100, "funding_rate": 0.0001,
           "mark_price": 101.0, "index_price": 100.0, "source": "bybit"}
    assert store.upsert_derivatives([row]) == 1
    row["funding_rate"] = 0.0002
    assert store.upsert_derivatives([row]) == 1
    rows = store.latest_derivatives("BTC-USD")
    assert len(rows) == 1 and rows[0]["funding_rate"] == 0.0002


def test_basis_is_mark_minus_index(db):
    total = ingest.ingest_derivatives(
        fetch={"binance": lambda symbols: [{
            "venue": "binance", "symbol": "BTC-USD", "funding_rate": 0.0001,
            "mark_price": 101.5, "index_price": 100.0, "open_interest": 5.0,
            "open_interest_value": 500.0,
        }]},
        path=db,
    )
    assert total == 1
    row = store.latest_derivatives("BTC-USD", path=db)[0]
    assert row["basis"] == pytest.approx(1.5)
    assert row["basis_pct"] == pytest.approx(1.5)


def test_binance_funding_time_lands_in_seconds(monkeypatch):
    def fake_get(url, headers=None):
        if "premiumIndex" in url:
            return {"lastFundingRate": "0.0001", "markPrice": "101", "indexPrice": "100",
                    "nextFundingTime": "1700000000000"}
        return {"openInterest": "5"}

    monkeypatch.setattr(market, "_http_get_json", fake_get)
    row = providers.binance_derivatives(["BTC-USD"])[0]
    assert row["funding_next"] == 1700000000
    assert (row["mark_price"], row["index_price"]) == (101.0, 100.0)


def test_one_dead_venue_keeps_the_other(db):
    def dead(symbols):
        raise providers.ProviderError("bybit 403")

    total = ingest.ingest_derivatives(
        fetch={
            "binance": dead,
            "hyperliquid": lambda symbols: [{
                "venue": "hyperliquid", "symbol": "ETH-USD", "mark_price": 10.0,
                "index_price": 9.0, "open_interest": 1.0,
            }],
        },
        path=db,
    )
    assert total == 1
    assert [r["venue"] for r in store.latest_derivatives(path=db)] == ["hyperliquid"]


# --- P1: order book depth, borrow rates, liquidations -----------------------


def test_orderbook_snapshot_carries_spread_and_depth(db):
    book = {
        "bids": [[100.0, 2.0], [99.5, 3.0]],
        "asks": [[101.0, 1.0], [101.5, 4.0]],
    }
    total = ingest.ingest_orderbook(
        fetch={"binance": lambda symbol, limit: book}, path=db,
    )
    assert total >= 1
    row = store.latest_orderbook("BTC-USD", path=db)[0]
    assert row["bid"] == 100.0 and row["ask"] == 101.0
    assert row["mid"] == pytest.approx(100.5)
    assert row["spread"] == pytest.approx(1.0)
    assert row["spread_bps"] == pytest.approx(1.0 / 100.5 * 10000, rel=1e-6)
    assert row["bid_depth"] == 5.0 and row["ask_depth"] == 5.0
    assert row["levels"] == 4


def test_orderbook_skips_a_venue_that_fails(db):
    def dead(symbol, limit):
        raise providers.ProviderError("hyperliquid unreachable")

    ingest.ingest_orderbook(fetch={"hyperliquid": dead}, path=db)
    assert store.latest_orderbook(path=db) == []


def test_borrow_rates_are_reported_unavailable_not_invented():
    unavailable = providers.unavailable_features()
    assert unavailable["borrow_rates"]["available"] is False
    reason = unavailable["borrow_rates"]["reason"].lower()
    assert "aave" in reason and "defillama" in reason


def test_liquidations_are_reported_unavailable_not_invented(db):
    unavailable = providers.unavailable_features()
    assert unavailable["liquidations"]["available"] is False
    assert unavailable["exchange_netflow"]["available"] is False
    assert "key" in unavailable["liquidations"]["reason"].lower()


# --- P2: Deribit options and DVOL -------------------------------------------


def test_option_instrument_name_is_parsed():
    parsed = providers.parse_option_instrument("BTC-27DEC24-100000-C")
    assert parsed == {"expiry": "2024-12-27", "strike": 100000.0, "kind": "call"}
    assert providers.parse_option_instrument("garbage") is None


def test_options_and_dvol_are_stored(db):
    btc = {
        "venue": "deribit", "symbol": "BTC-USD", "expiry": "2024-12-27",
        "strike": 100000.0, "kind": "call", "iv": 55.5, "mark_price": 0.04,
        "open_interest": 12.0, "volume": 3.0, "underlying": 99000.0,
    }
    total = ingest.ingest_options(
        fetch={
            # Each currency's book holds its own contracts; DVOL is read once.
            "options": lambda currency: [btc] if currency == "BTC" else [],
            "dvol": lambda currency: {"series": "DVOL", "ts": "2024-12-01", "value": 58.2},
        },
        path=db,
    )
    assert total == 2
    row = store.latest_options("BTC-USD", path=db)[0]
    assert (row["strike"], row["kind"], row["iv"]) == (100000.0, "call", 55.5)
    assert store.latest_macro("DVOL", path=db)[0]["value"] == 58.2
    # A book summary is current state, not a series: the same contract next
    # cycle replaces its row instead of adding one per snapshot.
    ingest.ingest_options(
        fetch={"options": lambda currency: [btc] if currency == "BTC" else [],
               "dvol": lambda currency: None},
        path=db,
    )
    assert len(store.latest_options("BTC-USD", path=db)) == 1


# --- P3: stablecoin supply, chain TVL, netflow ------------------------------


def test_stablecoin_supply_and_chain_tvl_land_in_onchain(db):
    total = ingest.ingest_onchain(
        fetch={
            "stablecoins": lambda: [{
                "metric": "stablecoin_supply", "entity": "USDT", "ts": "2026-01-01",
                "value": 1.4e11, "source": "defillama",
            }],
            "chains": lambda: [{
                "metric": "chain_tvl", "entity": "Ethereum", "ts": "2026-01-01",
                "value": 6.5e10, "source": "defillama",
            }],
        },
        path=db,
    )
    assert total == 2
    assert store.latest_onchain("chain_tvl", "Ethereum", path=db)[0]["value"] == 6.5e10


# --- P4: EDGAR filings and earnings calendar --------------------------------


def test_filings_carry_their_provenance(db, monkeypatch):
    monkeypatch.setattr(market, "_edgar_resolve_cik", lambda symbol: "0000320193")
    monkeypatch.setattr(market, "_edgar_recent_form4", lambda cik, limit: [{
        "accessionNumber": "0000320193-26-000001", "filingDate": "2026-01-05",
        "primaryDocument": "xslF345X05/doc4.xml",
    }])
    total = ingest.ingest_filings(fetch=None, path=db, symbols=["AAPL"])
    assert total == 1
    row = store.latest_filings("AAPL", path=db)[0]
    assert row["source"] == "secedgar" and row["form"] == "4"
    assert row["cik"] == "0000320193"
    assert row["url"] == (
        "https://www.sec.gov/Archives/edgar/data/320193/000032019326000001/doc4.xml"
    )


def test_a_symbol_without_a_cik_is_skipped_quietly(db, monkeypatch):
    monkeypatch.setattr(market, "_edgar_resolve_cik", lambda symbol: None)
    assert ingest.ingest_filings(path=db, symbols=["AAPL"]) == 0
    assert store.latest_filings(path=db) == []


def test_earnings_calendar_lands_in_filings(db):
    total = ingest.ingest_earnings(
        fetch={"calendar": lambda symbols: [{
            "symbol": "AAPL", "nextEarningsDate": "2026-02-01",
            "lastEarningsDate": "2025-11-01", "epsForecast": 2.5, "epsActual": 2.4,
        }]},
        path=db,
    )
    assert total == 1
    row = store.latest_filings("AAPL", path=db)[0]
    assert row["source"] == "tradingview" and row["form"] == "earnings"
    assert row["filed"] == "2026-02-01" and "2.5" in row["title"]


# --- the run: one failing source must not stop the others -------------------


def test_bars_land_in_the_database_they_are_given(db, monkeypatch):
    monkeypatch.setattr(market, "get_history", lambda symbol, range_key: [
        {"time": 100, "open": 1.0, "high": 2.0, "low": 0.5, "close": 1.5, "volume": 10.0},
    ])
    total = ingest.ingest_bars(path=db)
    assert total > 0
    assert store.coverage(path=db)["counts"]["bars"] == total


def test_run_once_survives_a_dead_feed(db, monkeypatch):
    called = []

    def stub(name, rows=0):
        def fn(path=None):
            called.append(name)
            return rows
        return fn

    for name in ("ingest_instruments", "ingest_marks", "ingest_funding", "ingest_macro",
                 "ingest_features", "ingest_bars", "ingest_orderbook", "ingest_options",
                 "ingest_filings", "ingest_earnings", "ingest_onchain"):
        monkeypatch.setattr(ingest, name, stub(name, 1))

    def dead(path=None):
        called.append("ingest_derivatives")
        raise providers.ProviderError("binance 451")

    monkeypatch.setattr(ingest, "ingest_derivatives", dead)

    result = ingest.run_once(path=db)
    assert result["status"] == "partial"
    assert "derivatives" in result["errors"][0]
    assert "ingest_onchain" in called and "ingest_earnings" in called
    assert store.coverage(path=db)["last_run"]["status"] == "partial"


# --- the API: bounded, read-only, no paths ----------------------------------


def test_quant_data_routes_are_reads_except_backtest(db):
    routes = [r for r in app.routes if getattr(r, "path", "").startswith("/api/quant")]
    assert routes
    for route in routes:
        assert set(route.methods) == {"GET"} or route.path == "/api/quant/backtests"


def test_status_reports_counts_and_unavailable_without_a_path(db):
    with TestClient(app) as client:
        payload = client.get("/api/quant/status").json()
    assert "db" not in payload
    assert str(db) not in json.dumps(payload)
    assert payload["counts"]["derivatives"] == 0
    assert payload["unavailable"]["liquidations"]["available"] is False


def test_new_endpoints_answer_bounded_lists(db):
    store.upsert_derivatives([{
        "venue": "binance", "symbol": "BTC-USD", "ts": 100, "funding_rate": 0.0001,
        "source": "binance",
    }])
    with TestClient(app) as client:
        assert client.get("/api/quant/derivatives").json()["derivatives"][0]["symbol"] == "BTC-USD"
        assert client.get("/api/quant/orderbook").json()["orderbook"] == []
        assert client.get("/api/quant/options").json()["options"] == []
        assert client.get("/api/quant/onchain").json()["onchain"] == []
        assert client.get("/api/quant/filings").json()["filings"] == []
        # Bounded: past the ceiling is refused, never streamed.
        assert client.get("/api/quant/derivatives", params={"limit": 100000}).status_code == 422
