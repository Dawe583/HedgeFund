"""The market desk endpoints read provider modules, never the network.

Each test pins the fetch seam the route would call, then checks what the
wire shape carries. The conftest's network refusal makes a missed seam fail
loud, which is the point.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app import market
from app.main import app


@pytest.fixture()
def client():
    market._clear_cache()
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
