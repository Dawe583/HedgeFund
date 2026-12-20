"""The market desk endpoints read provider modules, never the network.

Each test pins the fetch seam the route would call, then checks what the
wire shape carries. The conftest's network refusal makes a missed seam fail
loud, which is the point.
"""

from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from app import market
from app.main import app
from app.routers import market as market_router


@pytest.fixture()
def client():
    market._clear_cache()
    market_router._reset_rate_limit()
    return TestClient(app)


def _quote(symbol="AAPL", **over):
    row = {
        "symbol": symbol,
        "name": "Apple",
        "price": 100.0,
        "change": 1.0,
        "changePercent": 1.0,
        "open": 99.0,
        "high": 101.0,
        "low": 98.0,
        "previousClose": 99.0,
        "bid": None,
        "ask": None,
        "volume": 1000,
        "avgVolume": None,
        "marketCap": None,
        "pe": None,
        "eps": None,
        "dividendYield": None,
        "week52High": None,
        "week52Low": None,
        "beta": None,
        "sharesOutstanding": None,
        "currency": "USD",
        "exchange": "Nasdaq",
        "marketState": "REGULAR",
        "time": None,
        "source": "test",
    }
    row.update(over)
    return row


def test_quotes_fan_out(client, monkeypatch):
    monkeypatch.setattr(market, "get_quotes", lambda syms: [_quote(s) for s in syms])
    r = client.get("/api/market/quotes", params={"symbols": "AAPL,MSFT"})
    assert r.status_code == 200
    body = r.json()
    assert [q["symbol"] for q in body] == ["AAPL", "MSFT"]
    assert body[0]["changePercent"] == 1.0


def test_quotes_requires_symbols(client):
    r = client.get("/api/market/quotes", params={"symbols": ""})
    assert r.status_code == 400


def test_history_502_when_every_provider_refuses(client, monkeypatch):
    def boom(*a, **k):
        raise market.ProviderError("yahoo down; nasdaq down; stooq down")

    monkeypatch.setattr(market, "get_history", boom)
    r = client.get("/api/market/history/AAPL", params={"range": "1M"})
    assert r.status_code == 502


def test_history_shape(client, monkeypatch):
    candles = [{"time": 1, "open": 1, "high": 2, "low": 1, "close": 2, "volume": 10}]
    monkeypatch.setattr(market, "get_history", lambda s, r: candles)
    r = client.get("/api/market/history/AAPL?range=1M")
    assert r.status_code == 200
    assert r.json()[0]["close"] == 2


def test_search_empty_query(client):
    r = client.get("/api/market/search", params={"q": ""})
    assert r.status_code == 200 and r.json() == []


def test_crypto_board(client, monkeypatch):
    monkeypatch.setattr(
        market, "_fetch_coingecko_markets", lambda: [{"id": "bitcoin", "symbol": "BTC", "name": "Bitcoin", "price": 1, "changePercent24H": 1, "marketCap": 1, "volume24h": 1, "rank": 1, "sparkline": [1, 2]}]
    )
    r = client.get("/api/market/crypto")
    assert r.status_code == 200 and r.json()[0]["symbol"] == "BTC"


def test_orderbook_rejects_unknown_symbol(client):
    r = client.get("/api/market/crypto/orderbook/FAKE")
    assert r.status_code == 400


def test_macro_us(client, monkeypatch):
    monkeypatch.setattr(market, "fred_latest", lambda sid: {"date": "2026-01-01", "value": 4.0})
    monkeypatch.setattr(market, "get_quotes", lambda syms: [_quote(s) for s in syms])
    r = client.get("/api/market/macro")
    assert r.status_code == 200
    body = r.json()
    assert len(body["yields"]) == 4
    assert body["vix"] == 4.0
    assert len(body["indexes"]) == 8


def test_screener_filters(client, monkeypatch):
    rows = [
        {"symbol": "A", "name": "A", "price": 1, "changePercent": 5, "marketCap": 10, "sector": "Tech", "volume": 100, "exchange": "NASDAQ"},
        {"symbol": "B", "name": "B", "price": 1, "changePercent": -5, "marketCap": 10, "sector": "Tech", "volume": 100, "exchange": "NASDAQ"},
    ]
    monkeypatch.setattr(market, "_fetch_tv_market_scan", lambda limit: rows)
    r = client.get("/api/market/screener", params={"changeMin": 0})
    assert r.status_code == 200
    assert [r["symbol"] for r in r.json()] == ["A"]
    assert r.json()[0]["terminalInstrumentId"] == "instrument:us-equity-nasdaq-a"


def test_econ_calendar(client, monkeypatch):
    monkeypatch.setattr(
        market, "_fetch_weekly_econ_events",
        lambda: [{"title": "CPI m/m", "country": "USD", "date": "2026-01-01T00:00:00+00:00", "impact": "High", "forecast": "0.3%", "previous": "0.2%", "actual": "0.4%"}],
    )
    r = client.get("/api/market/econ-calendar")
    assert r.status_code == 200 and r.json()[0]["actual"] == "0.4%"


def test_recap_summary(client, monkeypatch):
    monkeypatch.setattr(market, "get_quotes", lambda syms: [_quote(s, changePercent=1.0) for s in syms])
    monkeypatch.setattr(market, "fred_latest", lambda sid: {"date": "2026-01-01", "value": 20.0})
    monkeypatch.setattr(
        market, "_fetch_tv_market_scan",
        lambda limit: [{"symbol": "A", "name": "A", "price": 1, "changePercent": 10, "marketCap": 3e9, "sector": "Tech", "volume": 1, "exchange": "NASDAQ"}],
    )
    monkeypatch.setattr(market, "_fetch_top_news", lambda q: [{"title": "t", "link": "l", "publisher": "p", "publishedAt": "2026", "symbol": None}])
    r = client.get("/api/market/recap")
    assert r.status_code == 200
    body = r.json()
    assert "trading higher" in body["summary"]
    assert body["gainers"][0]["symbol"] == "A"


# --- What the cache keeps, and what it gives up ------------------------------


def test_the_cache_keeps_a_thousand_answers(client):
    """A long-running desk asks about more tickers than memory should hold:
    the thousandth-and-first key pushes the oldest out instead of growing the
    dict for as long as the process lives."""
    for i in range(1001):
        market._cached(f"cap:{i}", 60, lambda i=i: i)
    assert market.cache_size() == 1000
    assert "cap:0" not in market._cache
    assert "cap:1000" in market._cache


def test_a_provider_that_fails_keeps_the_stale_answer(client):
    """The answer that has expired is still better than a 502: a provider
    hiccup costs the screen its freshness, not its figures."""
    market._cached("stale:price", 0.01, lambda: {"price": 1.0})
    time.sleep(0.02)

    def boom():
        raise market.ProviderError("yahoo down")

    assert market._cached("stale:price", 0.01, boom) == {"price": 1.0}


def test_a_provider_that_fails_with_nothing_stale_still_raises(client):
    """Stale-on-failure is not silence: with nothing to fall back on, the
    error reaches the caller, which turns it into the 502 it always did."""

    def boom():
        raise market.ProviderError("yahoo down")

    with pytest.raises(market.ProviderError, match="yahoo down"):
        market._cached("stale:nothing", 0.01, boom)


# --- The door: one address, 240 answers a minute -----------------------------


def test_one_address_gets_240_answers_a_minute(client):
    for _ in range(240):
        assert client.get("/api/market/status").status_code == 200
    r = client.get("/api/market/status")
    assert r.status_code == 429
    assert 1 <= int(r.headers["Retry-After"]) <= 60


# --- /status: what each provider did, and how full the cache is --------------


def test_status_says_what_each_provider_did_and_how_full_the_cache_is(client, monkeypatch):
    def yahoo_down(query):
        raise market.ProviderError("yahoo search down")

    monkeypatch.setattr(market, "_fetch_yahoo_search", yahoo_down)
    monkeypatch.setattr(
        market, "_fetch_tv_search",
        lambda q: [{"symbol": "AAPL", "name": "Apple", "exchange": "NASDAQ", "type": "stock"}],
    )
    before = {p["name"]: p for p in market.provider_status()["providers"]}

    assert client.get("/api/market/search", params={"q": "apple"}).status_code == 200
    r = client.get("/api/market/status")
    assert r.status_code == 200
    body = r.json()

    providers = {p["name"]: p for p in body["providers"]}
    assert providers["yahoo"]["fail"] == before.get("yahoo", {}).get("fail", 0) + 1
    assert "yahoo search down" in providers["yahoo"]["lastError"]
    assert providers["tradingview"]["ok"] == before.get("tradingview", {}).get("ok", 0) + 1
    assert providers["tradingview"]["lastLatencyMs"] is not None
    assert body["cacheSize"] == 1


# --- The boundaries: a symbol is a symbol, a query is not a script -----------


def test_quotes_refuse_a_symbol_with_characters_that_are_not_one(client):
    r = client.get("/api/market/quotes", params={"symbols": "AAPL,<script>"})
    assert r.status_code == 400


def test_a_symbol_longer_than_32_is_refused(client):
    r = client.get("/api/market/history/" + "A" * 33)
    assert r.status_code == 400


def test_a_search_query_longer_than_80_is_refused(client):
    r = client.get("/api/market/search", params={"q": "a" * 81})
    assert r.status_code == 400


def test_the_symbols_the_desk_asks_for_are_symbols(client, monkeypatch):
    """The index strip asks for these ten on every load, punctuation and all:
    a boundary that refused one of them would empty the desk."""
    monkeypatch.setattr(market, "get_quotes", lambda syms: [_quote(s) for s in syms])
    symbols = "^GSPC,^IXIC,^DJI,^RUT,^VIX,EURUSD=X,GC=F,CL=F,BTC-USD,^TNX"
    r = client.get("/api/market/quotes", params={"symbols": symbols})
    assert r.status_code == 200
    assert [q["symbol"] for q in r.json()] == symbols.split(",")


# --- Hyperliquid xyz perps and the earnings calendar contract ----------------


def test_xyz_symbols_pass_the_boundary(client, monkeypatch):
    monkeypatch.setattr(market, "get_quotes", lambda syms: [_quote(s) for s in syms])
    r = client.get("/api/market/quotes", params={"symbols": "xyz:SP500,xyz:NVDA"})
    assert r.status_code == 200
    assert [q["symbol"] for q in r.json()] == ["xyz:SP500", "xyz:NVDA"]


def test_hyperliquid_xyz_quote_uses_the_xyz_dex(monkeypatch):
    calls = []

    def contexts(dex=None):
        calls.append(dex)
        return {"xyz:SP500": {"markPx": "7350.5", "prevDayPx": "7300.0", "dayNtlVlm": "12345"}}

    monkeypatch.setattr(market, "_hyperliquid_contexts", contexts)
    row = market._fetch_hyperliquid_quote("xyz:SP500")
    assert calls == ["xyz"]
    assert row["symbol"] == "xyz:SP500"
    assert row["price"] == 7350.5
    assert row["exchange"] == "Hyperliquid"


def test_hyperliquid_xyz_history_keeps_the_exact_coin(monkeypatch):
    requests = []

    def post(url, body, headers=None):
        requests.append(body)
        return [{"t": 1000, "o": "10", "h": "11", "l": "9", "c": "10.5", "v": "3"}]

    monkeypatch.setattr(market, "_http_post_json", post)
    rows = market._fetch_hyperliquid_history("xyz:NVDA", "1M")
    assert requests[0]["req"]["coin"] == "xyz:NVDA"
    assert rows == [{"time": 1, "open": 10.0, "high": 11.0, "low": 9.0, "close": 10.5, "volume": 3.0}]


def test_funding_includes_native_and_xyz_universes(monkeypatch):
    def contexts(dex=None):
        if dex == "xyz":
            return {"xyz:GOLD": {"funding": "0.0001", "openInterest": "2", "markPx": "3000", "oraclePx": "3001", "dayNtlVlm": "20", "premium": "0"}}
        return {"BTC": {"funding": "0.0002", "openInterest": "3", "markPx": "50000", "oraclePx": "50010", "dayNtlVlm": "30", "premium": "0"}}

    monkeypatch.setattr(market, "_hyperliquid_contexts", contexts)
    assert [row["symbol"] for row in market.get_funding()] == ["BTC", "xyz:GOLD"]


def test_earnings_calendar_defaults_and_filters_the_window(client, monkeypatch):
    now = int(time.time())
    rows = [
        {"symbol": "SOON", "nextEarningsDate": now + 3 * 86400, "lastEarningsDate": now - 90 * 86400, "epsForecast": 1.2, "epsActual": 1.0},
        {"symbol": "LATE", "nextEarningsDate": now + 30 * 86400, "lastEarningsDate": now - 90 * 86400, "epsForecast": 2.2, "epsActual": 2.0},
    ]
    seen = []

    def fetch(symbols):
        seen.append(symbols)
        return rows

    monkeypatch.setattr(market, "_fetch_tv_earnings_calendar", fetch)
    r = client.get("/api/market/calendar", params={"days": 14})
    assert r.status_code == 200
    assert seen == [list(market_router.EARNINGS_CALENDAR_DEFAULT_SYMBOLS)]
    assert [row["symbol"] for row in r.json()] == ["SOON"]
    assert r.json()[0]["epsForecast"] == 1.2
