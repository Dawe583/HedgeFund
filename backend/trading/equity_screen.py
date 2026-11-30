"""Read-only, current-snapshot stock research for trade[XYZ] on Hyperliquid."""

import argparse
import json
import math
import os
import re
import sys
import time
from datetime import UTC, date, datetime, time as wall_time, timedelta
from html import unescape
from zoneinfo import ZoneInfo

import httpx
import yfinance as yf

SPEC = "https://docs.trade.xyz/perpetuals/specifications-and-schedules/specification-index"
VENUE = "https://api.hyperliquid.xyz/info"
TICKERS = "https://www.sec.gov/files/company_tickers.json"
EDGAR = "https://data.sec.gov"
NYSE_TIME = ZoneInfo("America/New_York")
OPERATING_CASH_FLOW = "NetCashProvidedByUsedInOperatingActivities"


def stock_universe(spec: str, meta: list) -> dict:
    """Join the deployer's stated underlying to live, non-delisted venue markets."""
    metadata, contexts = meta
    assets = {asset["name"]: (asset, context)
              for asset, context in zip(metadata["universe"], contexts, strict=True)}
    stocks = {}
    for coin, row in re.findall(r'<tr data-market-coin="(xyz:[A-Z0-9]+)">(.*?)</tr>', spec, re.S):
        cells = re.findall(r"<td>(.*?)</td>", row, re.S)
        if len(cells) < 4 or coin not in assets or assets[coin][0].get("isDelisted", False):
            continue
        description, in_usd, notes = unescape(cells[2]).partition("quoted in USD.")
        match = re.search(
            r"\b(?:common stock|ordinary share)(?: of [^()]+)? \((?:NYSE|Nasdaq): ([A-Z0-9]+)\)",
            description,
        )
        if not in_usd or not match or "closed-end investment" in notes.lower():
            continue
        ticker = match[1]
        if cells[3].strip() not in {f"{ticker} / USD", f"{coin.removeprefix('xyz:')} / USD"}:
            continue
        stocks[coin] = (ticker, assets[coin][1])
    if not stocks:
        raise ValueError("no documented, active XYZ common stocks matched")
    return stocks


def number(value) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError):
        raise ValueError("missing numeric value") from None
    if not math.isfinite(result):
        raise ValueError("non-finite numeric value")
    return result


def filing_url(cik: int, row: dict) -> str:
    accession = row["accessionNumber"].replace("-", "")
    return f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession}/{row['primaryDocument']}"


def filings(recent: dict, as_of: date) -> list[dict]:
    fields = ("form", "filingDate", "reportDate", "accessionNumber", "primaryDocument")
    rows = [
        dict(zip(fields, row))
        for row in zip(*(recent[field] for field in fields), strict=True)
        if row[1] and date.fromisoformat(row[1]) <= as_of
    ]
    return sorted(rows, key=lambda r: (r["filingDate"], r["accessionNumber"]), reverse=True)


def annual_start(facts: dict, annual: dict) -> date:
    end = date.fromisoformat(annual["reportDate"])
    starts = {
        date.fromisoformat(row["start"])
        for row in facts.get(OPERATING_CASH_FLOW, {}).get("units", {}).get("USD", [])
        if row.get("accn") == annual["accessionNumber"] and row.get("end") == end.isoformat()
        and row.get("start") and 350 <= (end - date.fromisoformat(row["start"])).days <= 380
    }
    if len(starts) != 1:
        raise ValueError("no unambiguous full fiscal year in USD")
    return starts.pop()


def fact(rows: list, filing: dict, start: date, end: date, tolerance: int = 0) -> float:
    values = {
        number(row["val"])
        for row in rows
        if row.get("accn") == filing["accessionNumber"] and row.get("start") == start.isoformat()
        and row.get("end") and abs((date.fromisoformat(row["end"]) - end).days) <= tolerance
    }
    if len(values) != 1:
        raise ValueError("absent or ambiguous filing period")
    return values.pop()


def trailing_fundamentals(cik: int, recent: dict, facts: dict, as_of: date) -> dict:
    reports = filings(recent, as_of)
    periodic = [row for row in reports if row["form"] in ("10-K", "10-Q") and row["reportDate"]]
    if not periodic:
        raise ValueError("no 10-K or 10-Q found")
    latest = max(periodic, key=lambda row: row["reportDate"])
    end = date.fromisoformat(latest["reportDate"])
    if not 0 <= (as_of - end).days <= 150:
        raise ValueError("latest SEC reporting period is stale or future dated")
    if any(row["form"] == latest["form"] + "/A" and row["reportDate"] == latest["reportDate"]
           and row["filingDate"] >= latest["filingDate"] for row in reports):
        raise ValueError("latest periodic filing was amended; review it manually")
    annual = max((row for row in periodic if row["form"] == "10-K" and row["reportDate"] <= latest["reportDate"]),
                 key=lambda row: row["reportDate"], default=None)
    if annual is None:
        raise ValueError("no prior 10-K available for trailing calculation")
    start = annual_start(facts, annual)
    annual_end = date.fromisoformat(annual["reportDate"])
    if any(row["form"] == "10-K/A" and row["reportDate"] == annual["reportDate"]
           and row["filingDate"] >= annual["filingDate"] for row in reports):
        raise ValueError("base fiscal year was amended; review it manually")
    new_start = annual_end + timedelta(days=1)
    elapsed = end - new_start
    if latest["form"] == "10-Q" and not 70 <= elapsed.days <= 295:
        raise ValueError("quarter does not align with the preceding fiscal year")

    def trailing(tag: str) -> float:
        rows = facts.get(tag, {}).get("units", {}).get("USD", [])
        try:
            base = fact(rows, annual, start, annual_end)
            if latest["form"] == "10-K":
                return base
            return base + fact(rows, latest, new_start, end) - fact(
                rows, latest, start, start + elapsed, tolerance=8,
            )
        except ValueError as exc:
            raise ValueError(f"no comparable USD facts for {tag}: {exc}") from exc

    earnings_tag = "NetIncomeLoss"
    try:
        earnings = trailing(earnings_tag)
    except ValueError:
        accessions = {annual["accessionNumber"], latest["accessionNumber"]}
        if any(row.get("accn") in accessions and number(row["val"]) != 0
               for tag in ("MinorityInterest", "NetIncomeLossAttributableToNoncontrollingInterest")
               for row in facts.get(tag, {}).get("units", {}).get("USD", [])):
            raise ValueError("consolidated earnings include noncontrolling interests") from None
        earnings_tag = "ProfitLoss"
        earnings = trailing(earnings_tag)
    operating_cash = trailing(OPERATING_CASH_FLOW)
    capex_tag = "PaymentsToAcquirePropertyPlantAndEquipment"
    try:
        capex = trailing(capex_tag)
    except ValueError:
        capex_tag = "PaymentsToAcquireProductiveAssets"
        try:
            capex = trailing(capex_tag)
        except ValueError:
            capex_tag = "PaymentsToAcquireOtherPropertyPlantAndEquipment"
            capex = trailing(capex_tag)
    if capex < 0:
        raise ValueError("reported capital expenditure has unexpected sign")
    current_event = next((row for row in reports if row["form"] == "8-K"
                          and row["filingDate"] >= latest["filingDate"]), None)
    return {
        "period_end": end.isoformat(),
        "filed": latest["filingDate"],
        "filing_url": filing_url(cik, latest),
        "annual_base_url": filing_url(cik, annual),
        "later_8k_url": filing_url(cik, current_event) if current_event else None,
        "earnings_usd": earnings,
        "earnings_tag": earnings_tag,
        "operating_cash_flow_usd": operating_cash,
        "capex_usd": capex,
        "capex_tag": capex_tag,
        "free_cash_flow_usd": operating_cash - capex,
    }


def yahoo_snapshot(ticker: str, now: datetime | None = None) -> dict:
    listing = yf.Ticker(ticker)
    info = listing.info
    if info.get("symbol") != ticker or info.get("quoteType") != "EQUITY" or info.get("currency") != "USD":
        raise ValueError("Yahoo listing is not the expected USD equity")
    sector = info.get("sector")
    if not sector or sector in {"Financial Services", "Real Estate"}:
        raise ValueError("sector missing or not comparable by operating cash flow")
    market_cap = number(info.get("marketCap"))
    quote_time = datetime.fromtimestamp(number(info.get("regularMarketTime")), UTC)
    closes = listing.history(period="1y", auto_adjust=True, timeout=10)["Close"].dropna().sort_index()
    metadata = listing.history_metadata
    now = now or datetime.now(UTC)
    if market_cap <= 0 or not timedelta() <= now - quote_time <= timedelta(days=5):
        raise ValueError("market cap is invalid or the underlying quote is stale")
    today = now.astimezone(NYSE_TIME).date()
    closes = closes[closes.index.date <= today]
    if not closes.empty:
        newest_day = closes.index[-1].date()
        close_time = metadata.get("currentTradingPeriod", {}).get("regular", {}).get("end")
        schedule_matches = (isinstance(close_time, datetime) and close_time.tzinfo is not None
                            and close_time.astimezone(NYSE_TIME).date() == newest_day)
        # Without a schedule for a historical bar, don't assume that it closed at 16:00.
        if schedule_matches or newest_day == today:
            if not schedule_matches:
                close_time = datetime.combine(today, wall_time(16), NYSE_TIME)
            chart_time = metadata.get("regularMarketTime")
            if not isinstance(chart_time, datetime) or chart_time.tzinfo is None or not close_time <= chart_time <= now:
                closes = closes[closes.index.date < newest_day]
    if len(closes) < 127 or (today - closes.index[-1].date()).days > 5:
        raise ValueError("insufficient recent adjusted daily closes")
    latest, past = number(closes.iloc[-1]), number(closes.iloc[-127])
    if min(latest, past) <= 0:
        raise ValueError("non-positive adjusted close")
    return {
        "market_cap_usd": market_cap, "sector": sector, "quote_time": quote_time.isoformat(),
        "observed_at_utc": now.isoformat(timespec="seconds"),
        "price_date": closes.index[-1].date().isoformat(), "return_126_sessions": latest / past - 1,
        "quote_url": f"https://finance.yahoo.com/quote/{ticker}/",
    }


def opportunity(fundamentals: dict, quote: dict) -> dict:
    earnings_yield = fundamentals["earnings_usd"] / quote["market_cap_usd"]
    fcf_yield = fundamentals["free_cash_flow_usd"] / quote["market_cap_usd"]
    result = {"earnings_yield": earnings_yield, "fcf_yield": fcf_yield, "score": None}
    if min(earnings_yield, fcf_yield) <= 0:
        return result | {"status": "non_positive_earnings_or_fcf"}
    momentum = quote["return_126_sessions"]
    score = 45 * min(earnings_yield / 0.12, 1) + 45 * min(fcf_yield / 0.12, 1)
    score += 10 * max(0, min((momentum + 0.20) / 0.40, 1))
    return result | {
        "score": round(score, 3),
        "status": "candidate" if (earnings_yield + fcf_yield) / 2 >= 0.05 else "below_value_floor",
    }


def venue_context(context: dict) -> dict:
    funding, volume, mark, oracle = (
        number(context.get(key)) for key in ("funding", "dayNtlVlm", "markPx", "oraclePx")
    )
    if min(mark, oracle) <= 0 or volume < 0:
        raise ValueError("invalid venue prices or volume")
    return {"funding_rate": funding, "day_notional_volume": volume, "mark_vs_oracle": mark / oracle - 1}


def screen(client: httpx.Client, user_agent: str, symbols: list[str], now: datetime) -> dict:
    last_request = 0.0

    def sec(url: str) -> dict:
        nonlocal last_request
        # Keep this process under the SEC fair-access limit, even on fast responses.
        time.sleep(max(0, 0.25 - (time.monotonic() - last_request)))
        last_request = time.monotonic()
        return client.get(url, headers={"User-Agent": user_agent}).raise_for_status().json()

    spec = client.get(f"{SPEC}.md").raise_for_status().text
    meta = client.post(VENUE, json={"type": "metaAndAssetCtxs", "dex": "xyz"}).raise_for_status().json()
    universe = stock_universe(spec, meta)
    requested = set(symbols)
    unsupported = requested - {ticker for ticker, _ in universe.values()}
    if unsupported:
        raise ValueError(f"not in the active, documented stock universe: {', '.join(sorted(unsupported))}")
    tickers = {row["ticker"]: row["cik_str"] for row in sec(TICKERS).values()}
    as_of = now.astimezone(NYSE_TIME).date()
    entries = []
    for coin, (ticker, ctx) in sorted(universe.items()):
        if requested and ticker not in requested:
            continue
        row = {"ticker": ticker, "perpetual": coin, "score": None}
        entries.append(row)
        try:
            row["venue"] = venue_context(ctx)
            if ticker not in tickers:
                raise ValueError("ticker missing from SEC issuer directory")
            cik = tickers[ticker]
            issuer = sec(f"{EDGAR}/submissions/CIK{cik:010}.json")
            if ticker not in issuer["tickers"]:
                raise ValueError("SEC submission does not confirm ticker")
            row["issuer"] = issuer["name"]
            rows = issuer["filings"]["recent"]
            company_facts = sec(f"{EDGAR}/api/xbrl/companyfacts/CIK{cik:010}.json")
            row["fundamentals"] = trailing_fundamentals(cik, rows, company_facts["facts"]["us-gaap"], as_of)
            row["underlying"] = yahoo_snapshot(ticker)
            row.update(opportunity(row["fundamentals"], row["underlying"]))
        except httpx.HTTPStatusError as exc:
            row.update(status="unavailable", detail=f"{exc.request.url.host} HTTP {exc.response.status_code}")
            if exc.response.status_code in (403, 429):
                raise  # Stop instead of continuing to request a blocked or rate-limited provider.
        except (httpx.RequestError, KeyError, ValueError, TypeError, OverflowError, OSError) as exc:
            row.update(status="unavailable", detail=str(exc))
        except yf.exceptions.YFException as exc:
            row.update(status="unavailable", detail=f"Yahoo Finance: {type(exc).__name__}")
            if isinstance(exc, yf.exceptions.YFRateLimitError):
                raise

    entries.sort(key=lambda row: (
        row["status"] != "candidate", row["score"] is None, -(row["score"] or 0),
        row["ticker"], row["perpetual"],
    ))
    return {
        "as_of_utc": now.isoformat(timespec="seconds"),
        "purpose": "research_only_no_orders",
        "sources": {"venue": VENUE, "contract_specification": SPEC, "sec_tickers": TICKERS},
        "universe_size": len(universe),
        "scanned": len(entries),
        "evaluated": sum(row["status"] != "unavailable" for row in entries),
        "scored": sum(row["score"] is not None for row in entries),
        "candidates": sum(row["status"] == "candidate" for row in entries),
        "results": entries,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("symbols", nargs="*", help="restrict to these underlying tickers (default: all)")
    args = parser.parse_args(argv)
    user_agent = os.environ.get("SEC_USER_AGENT", "")
    if not re.fullmatch(r"[^\r\n]+ [^@\s]+@[^@\s]+\.[^@\s]+", user_agent):
        parser.error("set SEC_USER_AGENT to your organization name and genuine contact email")
    try:
        with httpx.Client(timeout=20) as client:
            report = screen(client, user_agent, [symbol.upper() for symbol in args.symbols], datetime.now(UTC))
        print(json.dumps(report, indent=2, allow_nan=False))
    except (httpx.HTTPError, yf.exceptions.YFException, KeyError, TypeError, ValueError) as exc:
        print(f"Stock screen failed: {exc}", file=sys.stderr)
        return 1
    return 0 if report["evaluated"] else 1


if __name__ == "__main__":
    sys.exit(main())
