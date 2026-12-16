"""The desk's whole-market endpoints, ported from OpenTerminal's market router.

Every handler is a thin shell over app.market's providers: a TTL cache, a
fallback chain, and 502 (not a crash page) when every source refuses. Nothing
here writes; a provider that has never answered is an empty list or a null,
never an invented number.
"""

# Portions ported from OpenTerminal (https://github.com/ErTasselli/OpenTerminal), MIT — see THIRD_PARTY/README.md.

from __future__ import annotations

import datetime as dt
import logging
import math
import re
import threading
import time
from collections import OrderedDict, deque

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from app import market, market_data, schemas_market as sm

logger = logging.getLogger(__name__)


# --------------------------------------------------------------------------
# The door: 240 answers a minute per address
# --------------------------------------------------------------------------

# A screen of the desk asks a dozen endpoints on load and refreshes them on a
# timer, so a reader never comes near this. A script polling the desk, or a
# page stuck in a reload loop, does — and would spend the providers' patience
# (Yahoo's 429 cooldown, Nasdaq's) for everyone sharing the address.
RATE_LIMIT_PER_MINUTE = 240
_RATE_WINDOW_S = 60.0
# How many addresses are tracked at once. Past it the longest-idle address is
# dropped, so a sweep from a thousand addresses cannot grow this dict forever.
_RATE_MAX_ADDRESSES = 4096

_hits: OrderedDict[str, deque[float]] = OrderedDict()
_hits_lock = threading.Lock()


def _rate_limit(request: Request) -> None:
    """Count this request against its address, and refuse the 241st minute.

    A dependency of every route in this router, so a new endpoint cannot
    forget it. The 429 carries Retry-After: how long until the oldest hit in
    the window leaves it."""
    address = request.client.host if request.client else "unknown"
    now = time.monotonic()
    with _hits_lock:
        hits = _hits.get(address)
        if hits is None:
            if len(_hits) >= _RATE_MAX_ADDRESSES:
                _hits.popitem(last=False)
            hits = _hits[address] = deque()
        else:
            _hits.move_to_end(address)
        while hits and now - hits[0] >= _RATE_WINDOW_S:
            hits.popleft()
        if len(hits) >= RATE_LIMIT_PER_MINUTE:
            raise HTTPException(
                status_code=429,
                detail=f"more than {RATE_LIMIT_PER_MINUTE} market requests a minute from this address",
                headers={"Retry-After": str(math.ceil(_RATE_WINDOW_S - (now - hits[0])))},
            )
        hits.append(now)


def _reset_rate_limit() -> None:
    """Forget every address's hits. The tests start each case from a fresh
    minute; nothing in the app calls it."""
    with _hits_lock:
        _hits.clear()


# --------------------------------------------------------------------------
# The boundaries: what a symbol and a query may be
# --------------------------------------------------------------------------

# A symbol is what a ticker looks like: letters, digits, and the punctuation
# the sources themselves use (^GSPC, EURUSD=X, GC=F, BTC-USD, BRK-B,
# xyz:SP500). Anything else is a 400 here rather than a provider URL built
# out of it.
_SYMBOL_RE = re.compile(r"[A-Za-z0-9.^=_:-]+")
SYMBOL_MAX = 32
# A query is words: what the reader types into the desk's search box, plus the
# punctuation a company name carries.
_QUERY_RE = re.compile(r"[\w .,'&+:/%$()-]+")
QUERY_MAX = 80


def _symbol(value: str) -> str:
    s = value.strip()
    if not (0 < len(s) <= SYMBOL_MAX and _SYMBOL_RE.fullmatch(s)):
        raise HTTPException(status_code=400, detail=f"not a symbol: {value[:SYMBOL_MAX]!r}")
    return s


def _query(value: str) -> str:
    q = value.strip()
    if len(q) > QUERY_MAX or (q and not _QUERY_RE.fullmatch(q)):
        raise HTTPException(status_code=400, detail=f"not a query: {value[:QUERY_MAX]!r}")
    return q


router = APIRouter(
    prefix="/api/market",
    tags=["market"],
    dependencies=[Depends(_rate_limit)],
)


def _fail(e: Exception) -> HTTPException:
    logger.warning("market endpoint failed: %s", e)
    return HTTPException(status_code=502, detail=str(e))


@router.get("/funding")
def get_funding() -> list[dict]:
    """Hyperliquid perp funding, open interest and mark/oracle prices."""
    try:
        return market.get_funding()
    except market.ProviderError as e:
        raise _fail(e)


@router.get("/allocation")
def get_allocation() -> dict:
    """Paper-only target weights from the collector's snapshots. No order path."""
    return market_data.allocation()


@router.get("/collected")
def get_collected(kind: str | None = None, symbol: str | None = None, limit: int = 50) -> dict:
    """Latest snapshots written by the 24/7 collector. Read-only; an empty
    list means the collector has not run yet, not that the market is empty."""
    return {"items": market_data.latest(kind, symbol, limit)}


@router.get("/status", response_model=sm.MarketStatus)
def get_status(probe: bool = False) -> dict:
    """What each provider in the desk's fallback chains has answered, and how
    full the cache is. No provider is called: this is what the calls so far
    left behind."""
    return market.probe_providers() if probe else market.provider_status()


@router.get("/quotes", response_model=list[sm.MarketQuote])
def get_quotes(symbols: str = Query(...)) -> list[dict]:
    syms = [_symbol(s) for s in symbols.split(",") if s.strip()][:60]
    if not syms:
        raise HTTPException(status_code=400, detail="symbols required")
    try:
        return market.get_quotes(syms)
    except market.ProviderError as e:
        raise _fail(e)


@router.get("/history/{symbol}", response_model=list[sm.MarketCandle])
def get_history(symbol: str, range: str = "6M", *, paper_perp: bool = False) -> list[dict]:
    symbol = _symbol(symbol)
    try:
        if paper_perp:
            return market._cached(
                f"hist:hyperliquid:{symbol}:{range}", 60,
                lambda: market._fetch_hyperliquid_history(symbol, range),
            )
        return market._cached(f"hist:{symbol}:{range}", 60, lambda: market.get_history(symbol, range))
    except market.ProviderError as e:
        raise _fail(e)


@router.get("/history", response_model=list[sm.MarketCandle])
def get_pair_history(symbol: str, range: str = "6M") -> list[dict]:
    if not re.fullmatch(r"[A-Za-z0-9]{2,15}/[A-Za-z0-9]{2,15}", symbol):
        raise HTTPException(status_code=400, detail="expected a base/quote pair")
    try:
        return market._cached(f"hist:{symbol}:{range}", 60, lambda: market.get_history(symbol, range))
    except market.ProviderError as e:
        raise _fail(e)


@router.get("/search", response_model=list[sm.SearchResult])
def search(q: str = Query(...)) -> list[dict]:
    q = _query(q)
    if not q:
        return []
    try:
        return market._cached(
            f"search:{q}",
            30,
            lambda: market._with_fallback(
                [
                    ("yahoo", lambda: market._fetch_yahoo_search(q)),
                    ("tradingview", lambda: market._fetch_tv_search(q)),
                ]
            ),
        )
    except market.ProviderError as e:
        raise _fail(e)


@router.get("/news", response_model=list[sm.NewsItem])
def get_news(symbol: str | None = None, topic: str | None = None) -> list[dict]:
    if symbol:
        symbol = _symbol(symbol)
    topic = _query(topic or "") or None
    try:
        if symbol:
            return market._cached(
                f"news:{symbol}",
                300,
                lambda: market._with_fallback(
                    [
                        ("yahoo", lambda: market._fetch_symbol_news(symbol)),
                        ("google", lambda: market._fetch_top_news(symbol)),
                    ]
                ),
            )
        query = topic or "stock market"
        return market._cached(f"news:top:{query}", 300, lambda: market._fetch_top_news(query))
    except market.ProviderError as e:
        raise _fail(e)


@router.get("/econ-calendar", response_model=list[sm.EconEvent])
def get_econ_calendar() -> list[dict]:
    try:
        return market._cached("econcal", 3600, market._fetch_weekly_econ_events)
    except market.ProviderError as e:
        raise _fail(e)


@router.get("/options/{symbol}", response_model=sm.OptionChain)
def get_options(symbol: str, date: int | None = None, expiry: str | None = None) -> dict:
    sym = _symbol(symbol).upper()
    try:
        return market._cached(
            f"options:{sym}:{date or expiry or 'first'}",
            60,
            lambda: market._with_fallback(
                [
                    ("yahoo", lambda: market._fetch_yahoo_options(sym, date)),
                    ("nasdaq", lambda: market._fetch_nasdaq_options(sym, expiry)),
                ]
            ),
        )
    except market.ProviderError as e:
        raise _fail(e)


@router.get("/crypto", response_model=list[sm.CryptoRow])
def get_crypto() -> list[dict]:
    try:
        return market._cached(
            "crypto:board",
            60,
            lambda: market._with_fallback(
                [
                    ("coingecko", market._fetch_coingecko_markets),
                    ("binance", market._fetch_binance_markets),
                ]
            ),
        )
    except market.ProviderError as e:
        raise _fail(e)


@router.get("/crypto/global", response_model=sm.CryptoGlobal)
def get_crypto_global() -> dict:
    try:
        return market._cached("crypto:global", 300, market._fetch_coingecko_global)
    except market.ProviderError as e:
        raise _fail(e)


@router.get("/crypto/orderbook/{symbol}", response_model=sm.OrderBook)
def get_order_book(symbol: str) -> dict:
    sym = _symbol(symbol).upper()
    if sym not in market.CRYPTO_SYMBOLS:
        raise HTTPException(status_code=400, detail="unsupported crypto symbol")
    try:
        return market._cached(f"orderbook:{sym}", 5, lambda: market._fetch_binance_order_book(sym))
    except market.ProviderError as e:
        raise _fail(e)


_US_YIELD_SERIES = [
    {"id": "DGS3MO", "tenor": "3M"},
    {"id": "DGS5", "tenor": "5Y"},
    {"id": "DGS10", "tenor": "10Y"},
    {"id": "DGS30", "tenor": "30Y"},
]
_US_INDEX_PROXIES = {
    "SPY": "S&P 500 (SPY)",
    "DIA": "Dow Jones (DIA)",
    "QQQ": "Nasdaq 100 (QQQ)",
    "IWM": "Russell 2000 (IWM)",
    "GLD": "Gold (GLD)",
    "USO": "WTI Crude (USO)",
    "TLT": "20Y+ Treasury (TLT)",
    "UUP": "Dollar Index (UUP)",
}
_EU_YIELD_SERIES = [
    {"flowRef": "YC", "key": "B.U2.EUR.4F.G_N_A.SV_C_YM.SR_3M", "tenor": "3M"},
    {"flowRef": "YC", "key": "B.U2.EUR.4F.G_N_A.SV_C_YM.SR_5Y", "tenor": "5Y"},
    {"flowRef": "YC", "key": "B.U2.EUR.4F.G_N_A.SV_C_YM.SR_10Y", "tenor": "10Y"},
    {"flowRef": "YC", "key": "B.U2.EUR.4F.G_N_A.SV_C_YM.SR_30Y", "tenor": "30Y"},
]
_EU_POLICY_RATE = {"flowRef": "FM", "key": "D.U2.EUR.4F.KR.DFR.LEV"}
_EU_INFLATION = {"flowRef": "ICP", "key": "M.U2.N.000000.4.ANR"}
_EU_INDEX_PROXIES = {
    "FEZ": "Euro Stoxx 50 (FEZ)",
    "IEUR": "MSCI Europe (IEUR)",
    "EWG": "Germany (EWG)",
    "EWU": "UK (EWU)",
    "EWQ": "France (EWQ)",
    "EWI": "Italy (EWI)",
}


@router.get("/macro", response_model=sm.MacroBoard)
def get_macro(region: str = "us") -> dict:
    try:
        if region == "eu":
            yields = []
            for s in _EU_YIELD_SERIES:
                try:
                    pt = market._cached(f"ecb:{s['key']}", 300, lambda s=s: market.ecb_latest(s["flowRef"], s["key"]))
                    yields.append({"tenor": s["tenor"], "value": pt["value"] if pt else None})
                except Exception:
                    continue
            yields = [y for y in yields if y["value"] is not None]
            policy = market._cached(
                f"ecb:{_EU_POLICY_RATE['key']}", 300, lambda: market.ecb_latest(_EU_POLICY_RATE["flowRef"], _EU_POLICY_RATE["key"])
            )
            inflation = market._cached(
                f"ecb:{_EU_INFLATION['key']}", 300, lambda: market.ecb_latest(_EU_INFLATION["flowRef"], _EU_INFLATION["key"])
            )
            quotes = market.get_quotes(list(_EU_INDEX_PROXIES))
            indexes = [
                {"symbol": q["symbol"], "label": _EU_INDEX_PROXIES.get(q["symbol"], q["symbol"]), "price": q["price"], "changePercent": q["changePercent"]}
                for q in quotes
            ]
            if not yields and not indexes:
                raise market.ProviderError("no EU macro data from any provider")
            return {
                "yields": yields,
                "vix": None,
                "indexes": indexes,
                "policyRate": (policy or {}).get("value"),
                "inflation": (inflation or {}).get("value"),
            }

        yields = []
        for s in _US_YIELD_SERIES:
            try:
                pt = market._cached(f"fred:{s['id']}", 300, lambda s=s: market.fred_latest(s["id"]))
                yields.append({"tenor": s["tenor"], "value": pt["value"] if pt else None})
            except Exception:
                continue
        yields = [y for y in yields if y["value"] is not None]
        vix = market._cached("fred:VIXCLS", 300, lambda: market.fred_latest("VIXCLS"))
        quotes = market.get_quotes(list(_US_INDEX_PROXIES))
        indexes = [
            {"symbol": q["symbol"], "label": _US_INDEX_PROXIES.get(q["symbol"], q["symbol"]), "price": q["price"], "changePercent": q["changePercent"]}
            for q in quotes
        ]
        if not yields and not indexes:
            raise market.ProviderError("no macro data from any provider")
        return {
            "yields": yields,
            "vix": (vix or {}).get("value"),
            "indexes": indexes,
            "policyRate": None,
            "inflation": None,
        }
    except market.ProviderError as e:
        raise _fail(e)


_EU_FX_SERIES = {
    "GBP": {"flowRef": "EXR", "key": "D.GBP.EUR.SP00.A"},
    "SEK": {"flowRef": "EXR", "key": "D.SEK.EUR.SP00.A"},
    "CHF": {"flowRef": "EXR", "key": "D.CHF.EUR.SP00.A"},
}


def _eur_fx_rates() -> dict[str, float]:
    rates = {"EUR": 1.0}
    for ccy, s in _EU_FX_SERIES.items():
        try:
            pt = market._cached(f"ecb:fx:{ccy}", 3600, lambda s=s: market.ecb_latest(s["flowRef"], s["key"]))
            if pt:
                rates[ccy] = pt["value"]
        except Exception:
            continue
    return rates


def _market_rows(mkt: str) -> list[dict]:
    if mkt == "eu":
        def scan():
            rows = market._fetch_tv_europe_market_scan(1500)
            fx = _eur_fx_rates()
            for r in rows:
                rate = fx.get(r.get("currency") or "")
                if rate and r.get("marketCap"):
                    r["marketCap"] = r["marketCap"] / rate
            return rows
        return market._cached("marketscan:eu", 5, scan)
    def scan_us():
        rows = market._fetch_tv_market_scan(1500)
        for row in rows:
            row["terminalInstrumentId"] = market.terminal_us_equity_instrument_id(row["symbol"], row.get("exchange"))
        return rows

    return market._cached("marketscan:full", 3, scan_us)


@router.get("/heatmap", response_model=list[sm.MarketRow])
def get_heatmap(market_: str = Query("us", alias="market")) -> list[dict]:
    try:
        rows = _market_rows(market_)
        return [r for r in rows if r.get("marketCap")][:150]
    except market.ProviderError as e:
        raise _fail(e)


@router.get("/screener", response_model=list[sm.MarketRow])
def get_screener(
    market_: str = Query("us", alias="market"),
    sector: str | None = None,
    marketCapMin: float | None = None,
    changeMin: float | None = None,
    changeMax: float | None = None,
    volumeMin: float | None = None,
    sort: str = "marketCap",
    dir: str = "desc",
) -> list[dict]:
    try:
        rows = _market_rows(market_)

        def keep(r: dict) -> bool:
            if sector and r.get("sector") != sector:
                return False
            if marketCapMin is not None and (r.get("marketCap") or 0) < marketCapMin:
                return False
            if changeMin is not None and (r.get("changePercent") or -1e18) < changeMin:
                return False
            if changeMax is not None and (r.get("changePercent") or 1e18) > changeMax:
                return False
            if volumeMin is not None and (r.get("volume") or 0) < volumeMin:
                return False
            return True

        rows = [r for r in rows if keep(r)]
        d = 1 if dir == "asc" else -1
        rows.sort(key=lambda r: (r.get(sort) if isinstance(r.get(sort), (int, float)) else -1e18), reverse=d == -1)
        return rows[:500]
    except market.ProviderError as e:
        raise _fail(e)


@router.get("/sectors", response_model=list[str])
def get_sectors(market_: str = Query("us", alias="market")) -> list[str]:
    try:
        return sorted({r.get("sector") or "Other" for r in _market_rows(market_)})
    except market.ProviderError:
        return []


def _fmt_pct(n: float | None) -> str:
    if n is None:
        return "flat"
    return f"{'+' if n >= 0 else ''}{n:.2f}%"


@router.get("/recap", response_model=sm.Recap)
def get_recap() -> dict:
    def build() -> dict:
        quotes = market.get_quotes(list(_US_INDEX_PROXIES))
        vix = market._cached("fred:VIXCLS", 300, lambda: market.fred_latest("VIXCLS"))
        rows = _market_rows("us")
        try:
            headlines = market._cached(
                "news:recap",
                300,
                lambda: market.news_dedupe(
                    [
                        market._fetch_top_news("stock market"),
                        market._fetch_top_news("federal reserve economy"),
                    ]
                ),
            )
        except Exception:
            headlines = []

        indexes = [
            {"symbol": q["symbol"], "label": _US_INDEX_PROXIES.get(q["symbol"], q["symbol"]), "price": q["price"], "changePercent": q["changePercent"]}
            for q in quotes
        ]
        ranked = [r for r in rows if (r.get("marketCap") or 0) > 2_000_000_000 and r.get("changePercent") is not None]
        gainers = sorted(ranked, key=lambda r: r["changePercent"], reverse=True)[:5]
        losers = sorted(ranked, key=lambda r: r["changePercent"])[:5]

        sector_map: dict[str, list[float]] = {}
        for r in rows:
            if r.get("changePercent") is None or not r.get("sector"):
                continue
            sector_map.setdefault(r["sector"], []).append(r["changePercent"])
        sectors = sorted(
            [{"sector": s, "avgChangePercent": sum(v) / len(v)} for s, v in sector_map.items()],
            key=lambda s: s["avgChangePercent"],
            reverse=True,
        )
        best = sectors[0] if sectors else None
        worst = sectors[-1] if sectors else None

        spy = next((i for i in indexes if i["symbol"] == "SPY"), None)
        qqq = next((i for i in indexes if i["symbol"] == "QQQ"), None)
        dia = next((i for i in indexes if i["symbol"] == "DIA"), None)
        spy_change = (spy or {}).get("changePercent") or 0
        direction = "trading higher" if spy_change > 0.15 else "trading lower" if spy_change < -0.15 else "little changed"
        parts = [
            f"US stocks are {direction}, with the S&P 500 {_fmt_pct((spy or {}).get('changePercent'))}, "
            f"the Nasdaq 100 {_fmt_pct((qqq or {}).get('changePercent'))} and the Dow {_fmt_pct((dia or {}).get('changePercent'))}."
        ]
        if best and worst and best["sector"] != worst["sector"]:
            parts.append(
                f"{best['sector']} is leading sector performance ({_fmt_pct(best['avgChangePercent'])}), "
                f"while {worst['sector']} lags ({_fmt_pct(worst['avgChangePercent'])})."
            )
        if gainers and losers:
            parts.append(
                f"{gainers[0]['name']} paces advancers, up {_fmt_pct(gainers[0]['changePercent'])}, "
                f"while {losers[0]['name']} is the biggest decliner, down {_fmt_pct(losers[0]['changePercent'])}."
            )
        vix_value = (vix or {}).get("value")
        if vix_value is not None:
            parts.append(f"The VIX volatility index is at {vix_value:.2f}.")

        return {
            "summary": " ".join(parts),
            "updatedAt": dt.datetime.now(dt.UTC).isoformat(),
            "indexes": indexes,
            "vix": vix_value,
            "gainers": gainers,
            "losers": losers,
            "sectors": sectors[:3] + (sectors[-3:] if len(sectors) > 3 else []),
            "news": headlines[:6],
        }

    try:
        return market._cached("recap:full", 15, build)
    except market.ProviderError as e:
        raise _fail(e)


EARNINGS_CALENDAR_DEFAULT_SYMBOLS = (
    "AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "META", "TSLA", "AVGO", "LLY", "JPM",
)


@router.get("/calendar", response_model=list[sm.EarningsInfo])
def get_calendar(symbols: str | None = None, days: int = Query(default=14, ge=1, le=90)) -> list[dict]:
    syms = (
        [_symbol(s).upper() for s in symbols.split(",") if s.strip()][:30]
        if symbols is not None
        else list(EARNINGS_CALENDAR_DEFAULT_SYMBOLS)
    )
    if not syms:
        raise HTTPException(status_code=400, detail="symbols required")
    try:
        rows = market._cached(f"calendar:{','.join(syms)}", 3600, lambda: market._fetch_tv_earnings_calendar(syms))
    except market.ProviderError as e:
        raise _fail(e)
    cutoff = time.time() + days * 86400
    return [
        row for row in rows
        if row.get("nextEarningsDate") is not None and row["nextEarningsDate"] <= cutoff
    ]


@router.get("/earnings-history/{symbol}", response_model=list[sm.EarningsSurprise])
def get_earnings_history(symbol: str) -> list[dict]:
    sym = _symbol(symbol).upper()

    def build() -> list[dict]:
        surprises = market._fetch_nasdaq_earnings_surprise(sym)
        candles = market._with_fallback(
            [
                ("nasdaq", lambda: market._fetch_nasdaq_history(sym, "1Y")),
                ("yahoo", lambda: market._fetch_yahoo_history(sym, "1y", "1d")),
                ("stooq", lambda: market._fetch_stooq_history(sym)),
            ]
        )
        ordered = sorted(candles, key=lambda c: c["time"])

        def idx_on_or_after(unix_s: int) -> int:
            for i, c in enumerate(ordered):
                if c["time"] >= unix_s - 3 * 86400:
                    return i
            return -1

        out = []
        for s in surprises:
            idx = idx_on_or_after(s["dateReported"])
            day_after = None
            if idx >= 0 and idx + 1 < len(ordered):
                day_after = (ordered[idx + 1]["close"] - ordered[idx]["close"]) / ordered[idx]["close"] * 100
            out.append({**s, "dayAfterChangePercent": day_after})
        return out

    try:
        return market._cached(f"earnings-history:{sym}", 3600, build)
    except market.ProviderError as e:
        raise _fail(e)


@router.get("/short-volume/{symbol}", response_model=sm.ShortVolume | None)
def get_short_volume(symbol: str) -> dict | None:
    sym = _symbol(symbol).upper()
    try:
        day = market._cached("finra-shortvol-day", 6 * 3600, market.finra_latest_day)
        row = day.get(sym)
        if not row:
            return None
        return {**row, "shortVolumePercent": row["shortVolume"] / row["totalVolume"] * 100}
    except market.ProviderError as e:
        raise _fail(e)


@router.get("/insider/{symbol}", response_model=list[sm.InsiderTransaction])
def get_insider(symbol: str) -> list[dict]:
    sym = _symbol(symbol).upper()
    try:
        return market._cached(f"insider:{sym}", 3600, lambda: market._fetch_edgar_insider(sym))
    except market.ProviderError as e:
        raise _fail(e)
