from datetime import UTC, date, datetime

import httpx
import pandas as pd
import pytest

from tests.yahoo_chart import Listing as ChartListing, install as install_yahoo
from trading import equity_screen as screen

AS_OF = datetime(2026, 11, 10, 23, tzinfo=UTC)
PERIODIC = [
    ("10-K", "2026-02-10", "2025-12-31", "00001-26-1", "annual.htm"),
    ("10-Q", "2026-10-28", "2026-09-30", "00001-26-2", "quarter.htm"),
    ("8-K", "2026-11-01", "2026-11-01", "00001-26-3", "update.htm"),
    ("10-Q", "2026-11-11", "2026-10-31", "00001-26-4", "future.htm"),
]
CONTEXT = {"funding": "0.0001", "dayNtlVlm": "1000000", "markPx": "101", "oraclePx": "100"}


def recent(rows=PERIODIC):
    return dict(zip(("form", "filingDate", "reportDate", "accessionNumber", "primaryDocument"), zip(*rows)))


@pytest.fixture
def facts():
    periods = [
        ("00001-26-1", "2025-01-01", "2025-12-31"),
        ("00001-26-2", "2026-01-01", "2026-09-30"),
        ("00001-26-2", "2025-01-01", "2025-09-30"),
        ("00001-26-2", "2026-07-01", "2026-09-30"),  # standalone quarter is not YTD
        ("different", "2026-01-01", "2026-09-30"),
    ]
    metrics = {
        "NetIncomeLoss": [80, 63, 50, 900, 999],
        "NetCashProvidedByUsedInOperatingActivities": [100, 90, 75, 900, 999],
        "PaymentsToAcquireProductiveAssets": [40, 35, 30, 900, 999],
    }
    return {tag: {"units": {"USD": [
        {"accn": accession, "start": start, "end": end, "val": value}
        for (accession, start, end), value in zip(periods, amounts, strict=True)
    ]}} for tag, amounts in metrics.items()}


def contract(coin, listing, underlying, notes=""):
    return (f'<tr data-market-coin="xyz:{coin}"><td>1</td><td>{coin}</td>'
            f"<td>References one {listing}, quoted in USD. {notes}</td>"
            f"<td>{underlying}</td></tr>")


def venue(*coins, delisted=()):
    return [{"universe": [{"name": f"xyz:{coin}", "isDelisted": coin in delisted} for coin in coins]},
            [CONTEXT for _ in coins]]


def test_universe_requires_documented_underlying_and_active_contract():
    spec = (
        contract("ACME", "Acme common stock (Nasdaq: ACME)", "ACME / USD")
        + contract("ALIAS", "Class A common stock (NYSE: REAL)", "ALIAS / USD")
        + contract("ASML", "registered ordinary share of ASML Holding N.V. (Nasdaq: ASML)", "ASML / USD")
        + contract("OLD", "Old Inc. common stock (NYSE: OLD)", "OLD / USD")
        + contract("GOLD", "ounce of gold", "GOLD / USD")
        + contract("FUND", "sector ETF (NYSE: FUND)", "FUND / USD")
        + contract("NOPE", "ETF (Nasdaq: NOPE)", "NOPE / USD", "Tracks common stock (NYSE: ACME)")
        + contract("DOCONLY", "common stock (NYSE: DOCONLY)", "DOCONLY / USD")
        + contract("AMBIGUOUS", "common stock (NYSE: WRONG)", "NEITHER / USD")
    )
    meta = venue("ACME", "ALIAS", "ASML", "OLD", "GOLD", "FUND", "NOPE", "AMBIGUOUS", "LIVEONLY", delisted=("OLD",))
    assert screen.stock_universe(spec, meta) == {
        "xyz:ACME": ("ACME", CONTEXT), "xyz:ALIAS": ("REAL", CONTEXT), "xyz:ASML": ("ASML", CONTEXT),
    }
    with pytest.raises(ValueError, match="no documented"):
        screen.stock_universe("<html>changed upstream</html>", meta)
    with pytest.raises(ValueError, match="shorter"):
        screen.stock_universe(spec, [meta[0], meta[1][:-1]])


def test_trailing_uses_comparable_ytd_and_actual_accessions(facts):
    trailing = screen.trailing_fundamentals(1, recent(), facts, AS_OF.date())
    assert (trailing["earnings_usd"], trailing["free_cash_flow_usd"]) == (93, 70)
    assert trailing["capex_tag"] == "PaymentsToAcquireProductiveAssets"
    assert trailing["filing_url"].endswith("/00001262/quarter.htm")
    assert trailing["annual_base_url"].endswith("/annual.htm")
    assert trailing["later_8k_url"].endswith("/update.htm")


def test_annual_uses_full_year_not_quarter(facts):
    annual = screen.trailing_fundamentals(1, recent(), facts, date(2026, 3, 1))
    assert annual["period_end"] == "2025-12-31"
    assert annual["earnings_usd"] == 80
    assert annual["free_cash_flow_usd"] == 60
    assert annual["later_8k_url"] is None


def test_consolidated_earnings_require_no_reported_minority_interest(facts):
    facts["ProfitLoss"] = facts.pop("NetIncomeLoss")
    report = screen.trailing_fundamentals(1, recent(), facts, AS_OF.date())
    assert report["earnings_tag"] == "ProfitLoss"
    assert report["earnings_usd"] == 93
    facts["MinorityInterest"] = {"units": {"USD": [{"accn": "00001-26-2", "val": 10}]}}
    with pytest.raises(ValueError, match="noncontrolling interests"):
        screen.trailing_fundamentals(1, recent(), facts, AS_OF.date())


def test_other_ppe_capex_tag_requires_complete_periods(facts):
    other = "PaymentsToAcquireOtherPropertyPlantAndEquipment"
    facts[other] = facts.pop("PaymentsToAcquireProductiveAssets")
    report = screen.trailing_fundamentals(1, recent(), facts, AS_OF.date())
    assert report["capex_tag"] == other
    assert report["free_cash_flow_usd"] == 70
    facts[other]["units"]["USD"].pop(2)
    with pytest.raises(ValueError, match=f"no comparable USD facts for {other}"):
        screen.trailing_fundamentals(1, recent(), facts, AS_OF.date())


@pytest.mark.parametrize("defect", ["missing", "conflicting", "amended", "stale"])
def test_invalid_fundamentals_do_not_rank(facts, defect):
    reports, as_of = PERIODIC, AS_OF.date()
    cash = facts["NetCashProvidedByUsedInOperatingActivities"]["units"]["USD"]
    if defect == "missing":
        cash.pop(2)
    elif defect == "conflicting":
        cash.append(cash[2] | {"val": 1})
    elif defect == "amended":
        reports = [*reports, ("10-K/A", "2026-10-29", "2025-12-31", "amendment", "amendment.htm")]
    else:
        reports, as_of = PERIODIC[:3], date(2027, 4, 1)
    with pytest.raises(ValueError):
        screen.trailing_fundamentals(1, recent(reports), facts, as_of)


def test_yahoo_snapshot_uses_actual_close_and_observation_time(monkeypatch, tmp_path):
    now = AS_OF.replace(hour=18, minute=30)

    class Listing(ChartListing):
        session_close = now.replace(minute=0)
        last_trade = now.replace(minute=0, second=1)

        def chart(self, symbol, params):
            payload = super().chart(symbol, params)
            meta = payload["chart"]["result"][0]["meta"]
            meta["regularMarketTime"] = int(self.last_trade.timestamp())
            meta["currentTradingPeriod"] = {"regular": {
                "start": int(self.session_close.replace(hour=14, minute=30).timestamp()),
                "end": int(self.session_close.timestamp()),
                "gmtoffset": -18000, "timezone": "EST",
            }}
            return payload

    info = {"symbol": "ACME", "quoteType": "EQUITY", "currency": "USD", "sector": "Technology",
            "marketCap": 1000, "regularMarketTime": now.replace(minute=0, second=2).timestamp()}
    monkeypatch.setattr(screen.yf.Ticker, "info", property(lambda _: info))
    yahoo = install_yahoo(monkeypatch, tmp_path)
    days = pd.bdate_range(end=now.date(), periods=128).strftime("%Y-%m-%d")
    listing = yahoo.listings["ACME"] = Listing(
        closes=dict(zip(days, [100] * 128, strict=True)),
        adjusted={days[-2]: 125, days[-1]: 999}, currency="USD", timezone="America/New_York",
    )
    quote = screen.yahoo_snapshot("ACME", now)
    assert quote["price_date"] == "2026-11-10"
    listing.last_trade -= pd.Timedelta(minutes=5)
    quote = screen.yahoo_snapshot("ACME", now)
    assert quote["price_date"] == "2026-11-09"
    assert quote["return_126_sessions"] == 0.25
    listing.last_trade += pd.Timedelta(minutes=5)
    listing.session_close += pd.Timedelta(days=1)
    assert screen.yahoo_snapshot("ACME", now.replace(day=11, hour=12))["price_date"] == "2026-11-10"
    with pytest.raises(ValueError, match="stale"):
        screen.yahoo_snapshot("ACME", AS_OF.replace(day=20))


def test_score_requires_real_positive_yields_and_deemphasizes_momentum():
    quote = {"market_cap_usd": 1000, "return_126_sessions": 0.25}
    good_value = {"earnings_usd": 90, "free_cash_flow_usd": 80}
    cheap = screen.opportunity(good_value, quote | {"return_126_sessions": -0.50})
    expensive = screen.opportunity(good_value, quote | {"market_cap_usd": 3000})
    loss = screen.opportunity(good_value | {"free_cash_flow_usd": -1}, quote)
    assert cheap["status"] == "candidate"
    assert expensive["status"] == "below_value_floor"
    assert cheap["score"] > expensive["score"]
    assert loss["score"] is None and loss["status"] == "non_positive_earnings_or_fcf"


def test_scan_reports_coverage_source_failures_and_selection(facts, monkeypatch):
    spec = "".join(contract(t, f"common stock (NYSE: {t})", f"{t} / USD") for t in ("ACME", "RICH", "FAIL"))
    agent = "Test Research contact@example.com"
    requested_ciks = []

    def upstream(request):
        if request.url.host == "docs.trade.xyz":
            return httpx.Response(200, text=spec)
        if request.url.host == "api.hyperliquid.xyz":
            assert request.method == "POST"
            assert request.content == b'{"type":"metaAndAssetCtxs","dex":"xyz"}'
            return httpx.Response(200, json=venue("ACME", "RICH", "FAIL"))
        assert request.headers["User-Agent"] == agent
        if request.url.path.endswith("company_tickers.json"):
            return httpx.Response(200, json={
                i: {"ticker": ticker, "cik_str": i} for i, ticker in enumerate(("ACME", "RICH", "FAIL"), 1)
            })
        cik = int(request.url.path.split("CIK")[1].split(".")[0])
        if "/submissions/" in request.url.path:
            requested_ciks.append(cik)
            return httpx.Response(200, json={"name": "Issuer", "tickers": [("ACME", "RICH", "FAIL")[cik-1]],
                                             "filings": {"recent": recent()}})
        if cik == 3:
            return httpx.Response(503)
        return httpx.Response(200, json={"facts": {"us-gaap": facts}})

    monkeypatch.setattr(screen.time, "sleep", lambda _: None)
    monkeypatch.setattr(screen, "yahoo_snapshot", lambda ticker: {
        "market_cap_usd": 1000 if ticker == "ACME" else 5000, "return_126_sessions": 0.0,
    })
    with httpx.Client(transport=httpx.MockTransport(upstream)) as client:
        result = screen.screen(client, agent, [], AS_OF)
        assert (result["universe_size"], result["scanned"], result["scored"], result["candidates"]) == (3, 3, 2, 1)
        assert result["evaluated"] == 2
        assert [row["status"] for row in result["results"]] == ["candidate", "below_value_floor", "unavailable"]
        assert result["results"][-1]["detail"] == "data.sec.gov HTTP 503"
        assert result["results"][0]["venue"]["mark_vs_oracle"] == pytest.approx(0.01)
        requested_ciks.clear()
        assert screen.screen(client, agent, ["RICH"], AS_OF)["scanned"] == 1
        assert requested_ciks == [2]
        with pytest.raises(ValueError, match="not in the active"):
            screen.screen(client, agent, ["GOLD"], AS_OF)
