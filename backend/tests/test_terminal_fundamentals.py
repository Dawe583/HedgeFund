"""T1.4/W08 screener-to-fundamentals read-model tests."""

from __future__ import annotations

from app import market


def fundamentals_row(**overrides):
    row = {
        "open": 231.0,
        "pe": 31.2,
        "eps": 7.4,
        "dividendYield": 0.005,
        "dividendYieldPercent": 0.5,
        "beta": 1.2,
        "sharesOutstanding": 15_000_000_000.0,
        "marketCap": 3_500_000_000_000.0,
        "fundamentalCurrency": "USD",
    }
    row.update(overrides)
    return row


def test_screener_symbol_resolves_to_exact_fundamentals_identity(client, monkeypatch):
    calls = []

    def scanner(entries):
        calls.append(entries)
        return {"AAPL": fundamentals_row()}

    monkeypatch.setattr(market, "_fetch_tv_fundamentals", scanner)
    response = client.get("/api/terminal/fundamentals", params={"symbol": "aapl", "exchange": "Nasdaq"})
    assert response.status_code == 200
    assert calls == [[{"symbol": "AAPL", "exchange": "NASDAQ"}]]

    payload = response.json()
    assert payload["resolution"]["status"] == "resolved"
    assert payload["resolution"]["query"] == "NASDAQ:AAPL"
    assert payload["resolution"]["instrument"]["instrument_id"] == "instrument:us-equity-nasdaq-aapl"
    assert payload["resolution"]["instrument"]["canonical_symbol"] == "NASDAQ:AAPL"
    assert payload["resolution"]["matched_provider_symbol"] == {
        "provider": "tradingview",
        "symbol": "NASDAQ:AAPL",
        "venue": "america",
        "confidence": 0.9,
    }

    facts = {fact["metric"]: fact for fact in payload["facts"]}
    assert set(facts) == set(payload["requested_metrics"])
    assert payload["missing_metrics"] == []
    assert facts["market_cap"]["unit"] == "USD"
    assert facts["market_cap"]["period_type"] == "instant"
    assert facts["price_earnings_ttm"]["unit"] == "ratio"
    assert facts["price_earnings_ttm"]["fiscal_period"] == "TTM"
    assert facts["dividend_yield_current"]["unit"] == "percent"
    assert facts["dividend_yield_current"]["value"] == 0.5
    assert facts["shares_outstanding"]["unit"] == "shares"

    for fact in facts.values():
        assert fact["instrument_id"] == "instrument:us-equity-nasdaq-aapl"
        assert fact["provenance"]["provider"] == "tradingview"
        assert fact["provenance"]["query"]["parameters"]["tickers"] == ["NASDAQ:AAPL"]
        assert fact["provenance"]["observation_time"] == fact["as_of_time"]
        assert fact["provenance"]["first_known_time"] >= fact["provenance"]["ingestion_time"]


def test_missing_fundamental_fields_stay_explicitly_missing(client, monkeypatch):
    monkeypatch.setattr(
        market,
        "_fetch_tv_fundamentals",
        lambda entries: {
            "MSFT": fundamentals_row(pe=None, dividendYieldPercent=None, beta=None, sharesOutstanding=None)
        },
    )
    response = client.get("/api/terminal/fundamentals", params={"symbol": "MSFT", "exchange": "NASDAQ"})
    assert response.status_code == 200
    payload = response.json()
    assert {fact["metric"] for fact in payload["facts"]} == {"market_cap"}
    assert payload["missing_metrics"] == [
        "beta_1_year",
        "dividend_yield_current",
        "price_earnings_ttm",
        "shares_outstanding",
    ]


def test_fundamentals_provider_failure_and_empty_row_are_not_invented(client, monkeypatch):
    def unavailable(entries):
        raise market.ProviderError("tradingview unavailable")

    monkeypatch.setattr(market, "_fetch_tv_fundamentals", unavailable)
    failed = client.get("/api/terminal/fundamentals", params={"symbol": "AAPL", "exchange": "NASDAQ"})
    assert failed.status_code == 502

    monkeypatch.setattr(market, "_fetch_tv_fundamentals", lambda entries: {})
    missing = client.get("/api/terminal/fundamentals", params={"symbol": "AAPL", "exchange": "NASDAQ"})
    assert missing.status_code == 404
    assert "NASDAQ:AAPL" in missing.json()["detail"]


def test_terminal_equity_identity_does_not_collapse_dot_and_dash_spellings():
    assert market.terminal_us_equity_instrument_id("BRK.B", "NYSE") != market.terminal_us_equity_instrument_id("BRK-B", "NYSE")
    assert market.terminal_us_equity_instrument_id("BRK.B", "NYSE") == "instrument:us-equity-nyse-brk_dot_b"


def test_tradingview_rows_keep_currency_and_percent_units(monkeypatch):
    captured = {}

    def post(url, payload, headers):
        captured.update(payload)
        return {"data": [{"s": "NASDAQ:AAPL", "d": [231.0, 31.2, 7.4, 0.5, 1.2, 15e9, 3.5e12, "USD"]}]}

    monkeypatch.setattr(market, "_http_post_json", post)
    rows = market._fetch_tv_fundamentals([{"symbol": "AAPL", "exchange": "NASDAQ"}])
    assert captured["symbols"] == {"tickers": ["NASDAQ:AAPL"]}
    assert captured["columns"] == market.TV_FUNDAMENTAL_COLUMNS
    assert rows["AAPL"]["dividendYieldPercent"] == 0.5
    assert rows["AAPL"]["marketCap"] == 3.5e12
    assert rows["AAPL"]["fundamentalCurrency"] == "USD"


def test_tradingview_shape_change_is_a_provider_error(monkeypatch):
    monkeypatch.setattr(market, "_http_post_json", lambda url, payload, headers: {"data": [{"s": "NASDAQ:AAPL", "d": [1.0]}]})
    try:
        market._fetch_tv_fundamentals([{"symbol": "AAPL", "exchange": "NASDAQ"}])
    except market.ProviderError as exc:
        assert "changed shape" in str(exc)
    else:
        raise AssertionError("a malformed provider row must not become a 500")
