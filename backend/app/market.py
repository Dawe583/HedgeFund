"""Whole-market data for the quant desk, ported from OpenTerminal's server.

One provider per free public source, each behind a small TTL cache, and a
fallback chain so one provider's hiccup never takes a screen down. Every
network call lives in a ``_fetch_*`` function so tests can monkeypatch them
and never hit the network.

Sources (all keyless):
- Yahoo Finance chart/quote/search/options endpoints (crumb session for v7)
- Stooq daily CSV (quote/history fallback)
- Nasdaq public API (quotes, option chains, earnings surprises, history)
- TradingView scanner (screener/heatmap rows, fundamentals, earnings calendar)
- FRED fredgraph.csv (Treasury yields, VIX, macro actuals)
- ECB Statistical Data Warehouse (euro yields, FX, policy rate, HICP)
- Binance public tickers/klines/depth (crypto fallback + order book)
- CoinGecko (crypto board + dominance)
- Forex Factory weekly calendar JSON (econ events; actuals backfilled from FRED)
- FINRA Reg SHO daily short-volume file
- SEC EDGAR (Form 4 insider transactions)
- RSS feeds (Yahoo per-symbol headlines, Google News top stories)
"""

# Portions ported from OpenTerminal (https://github.com/ErTasselli/OpenTerminal), MIT — see THIRD_PARTY/README.md.

from __future__ import annotations

import datetime as dt
import logging
import math
import os
import random
import re
import threading
import time
import xml.etree.ElementTree as ET
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

import httpx

logger = logging.getLogger(__name__)


class ProviderError(Exception):
    """A provider answered with an error, or could not be reached."""


# --------------------------------------------------------------------------
# HTTP plumbing
# --------------------------------------------------------------------------

_UA_POOL = [
    "Mozilla/5.0 (X11; Linux x86_64; rv:141.0) Gecko/20100101 Firefox/141.0",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/139.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/139.0.0.0 Safari/537.36 Edg/139.0.0.0",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10.15; rv:140.0) Gecko/20100101 Firefox/140.0",
]

UA = random.choice(_UA_POOL)
_TIMEOUT = httpx.Timeout(15.0)


def _sec_ua() -> str:
    """SEC asks every caller to name a contact, and refuses the ones that do
    not. Read per call so a contact set after import (backend/.env) is the one
    sent, and say plainly when none is configured rather than invent one."""
    contact = os.environ.get("SEC_EDGAR_CONTACT", "").strip()
    return f"AurelioDesk {contact}" if contact else "AurelioDesk SEC_EDGAR_CONTACT unset"


def _http_get(url: str, headers: dict[str, str] | None = None) -> httpx.Response:
    h = {"User-Agent": UA, "Accept": "application/json"}
    if headers:
        h.update(headers)
    res = httpx.get(url, headers=h, timeout=_TIMEOUT, follow_redirects=True)
    return res


def _http_get_json(url: str, headers: dict[str, str] | None = None) -> Any:
    res = _http_get(url, headers)
    if res.status_code != 200:
        raise ProviderError(f"http {res.status_code} for {url}")
    return res.json()


def _http_get_text(url: str, headers: dict[str, str] | None = None) -> str:
    res = _http_get(url, headers)
    if res.status_code != 200:
        raise ProviderError(f"http {res.status_code} for {url}")
    return res.text


def _http_post_json(url: str, body: dict, headers: dict[str, str] | None = None) -> Any:
    h = {
        "User-Agent": UA,
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    if headers:
        h.update(headers)
    res = httpx.post(url, json=body, headers=h, timeout=_TIMEOUT)
    if res.status_code != 200:
        raise ProviderError(f"http {res.status_code} for {url}")
    return res.json()


# --------------------------------------------------------------------------
# TTL cache — process-local, like OpenTerminal's
# --------------------------------------------------------------------------

# Bounded: the desk asks about whatever tickers the reader opens, and an
# unbounded dict would keep every one of them for as long as the process
# lives. A thousand keys is several screens' worth of answers; the oldest goes
# first, which is the one a reader has moved on from.
CACHE_MAX = 1000

_cache: OrderedDict[str, tuple[float, Any]] = OrderedDict()
_cache_lock = threading.Lock()
_MISSING = object()


def _cached(key: str, ttl_s: float, fn: Callable[[], Any]) -> Any:
    """`fn()`'s answer, kept `ttl_s` seconds.

    An expired answer is not thrown away when `fn` then fails: a provider
    hiccup costs the screen its freshness, not its figures. Only a key that
    never had an answer re-raises."""
    now = time.monotonic()
    with _cache_lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < ttl_s:
            _cache.move_to_end(key)
            return hit[1]
        stale = hit[1] if hit is not None else _MISSING
    try:
        value = fn()
    except Exception:
        if stale is _MISSING:
            raise
        logger.warning("market cache: %s serves its stale answer, provider failed", key)
        return stale
    with _cache_lock:
        _cache[key] = (now, value)
        _cache.move_to_end(key)
        while len(_cache) > CACHE_MAX:
            _cache.popitem(last=False)
    return value


def cache_size() -> int:
    """How many answers are held right now, for `/api/market/status`."""
    with _cache_lock:
        return len(_cache)


def _clear_cache() -> None:
    with _cache_lock:
        _cache.clear()


# --------------------------------------------------------------------------
# Provider stats — what each source in a fallback chain did, and how fast
# --------------------------------------------------------------------------

KNOWN_PROVIDERS = (
    "nasdaq", "yahoo", "stooq", "tradingview", "fred", "ecb",
    "binance", "coingecko", "hyperliquid", "news", "econcalendar", "finra", "secedgar",
)

_provider_stats: dict[str, dict] = {}
_provider_lock = threading.Lock()


def _record_provider(name: str, ok: bool, latency_ms: float, error: str | None = None) -> None:
    with _provider_lock:
        stat = _provider_stats.setdefault(
            name,
            {
                "name": name,
                "ok": 0,
                "fail": 0,
                "last_latency_ms": None,
                "last_error": None,
                "last_error_at": None,
            },
        )
        if ok:
            stat["ok"] += 1
        else:
            stat["fail"] += 1
            stat["last_error"] = (error or "")[:300]
            stat["last_error_at"] = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
        stat["last_latency_ms"] = round(latency_ms, 1)


def provider_status() -> dict:
    """Every provider a fallback chain has tried, by name, with what it
    answered and how long it took; plus how full the cache is. Read-only."""
    with _provider_lock:
        observed = {s["name"]: dict(s) for s in _provider_stats.values()}
    providers = []
    for name in KNOWN_PROVIDERS:
        stat = observed.pop(name, {
            "name": name, "ok": 0, "fail": 0,
            "last_latency_ms": None, "last_error": None, "last_error_at": None,
        })
        stat["state"] = "unknown" if stat["ok"] + stat["fail"] == 0 else (
            "ok" if stat["fail"] == 0 else "degraded"
        )
        providers.append(stat)
    for stat in observed.values():
        stat["state"] = "unknown" if stat["ok"] + stat["fail"] == 0 else (
            "ok" if stat["fail"] == 0 else "degraded"
        )
        providers.append(stat)
    return {"providers": sorted(providers, key=lambda s: s["name"]), "cache_size": cache_size(), "cache_cap": CACHE_MAX}


def probe_providers() -> dict:
    """Ask one cheap question of each family so /status is useful before the
    desk has been used. Errors are recorded, never raised."""
    probes = (
        ("quotes", lambda: get_quotes(["AAPL"])),
        ("news", lambda: _fetch_top_news("stock market")),
        ("crypto", lambda: _fetch_coingecko_markets(5)),
        ("macro", lambda: fred_latest("DGS10")),
    )
    for _name, fn in probes:
        try:
            fn()
        except Exception:  # noqa: BLE001 — the status endpoint reports, never crashes
            continue
    return provider_status()


def _with_fallback(providers: Iterable[tuple[str, Callable[[], Any]]]) -> Any:
    errors = []
    for name, fn in providers:
        started = time.monotonic()
        try:
            value = fn()
        except Exception as e:  # noqa: BLE001 — fallback is the contract
            _record_provider(name, False, (time.monotonic() - started) * 1000, f"{name}: {e}")
            errors.append(f"{name}: {e}")
            continue
        _record_provider(name, True, (time.monotonic() - started) * 1000)
        return value
    raise ProviderError("; ".join(errors) if errors else "no providers")


def _num(v: Any) -> float | None:
    if isinstance(v, str):
        try:
            v = float(v.strip())
        except ValueError:
            return None
    return float(v) if isinstance(v, (int, float)) and math.isfinite(v) else None


# --------------------------------------------------------------------------
# Yahoo
# --------------------------------------------------------------------------

@dataclass
class _YahooSession:
    cookie: str
    crumb: str
    fetched: float


_yahoo_session: _YahooSession | None = None
_yahoo_session_failed_until = 0.0
_yahoo_lock = threading.Lock()
_yahoo_sem = threading.Semaphore(2)
_yahoo_next_slot = 0.0
_yahoo_cooldown_until = 0.0
_yahoo_consecutive_429 = 0


def _yahoo_get_session() -> _YahooSession:
    global _yahoo_session, _yahoo_session_failed_until
    if _yahoo_session and time.time() - _yahoo_session.fetched < 30 * 60:
        return _yahoo_session
    if time.time() < _yahoo_session_failed_until:
        raise ProviderError("yahoo: crumb fetch failed (cached failure)")
    try:
        res = httpx.get(
            "https://fc.yahoo.com/",
            headers={"User-Agent": UA},
            timeout=_TIMEOUT,
            follow_redirects=False,
        )
        cookie = (res.headers.get("set-cookie") or "").split(";")[0]
        if not cookie:
            raise ProviderError("yahoo: no session cookie")
        crumb_res = httpx.get(
            "https://query2.finance.yahoo.com/v1/test/getcrumb",
            headers={"User-Agent": UA, "Cookie": cookie},
            timeout=_TIMEOUT,
        )
        crumb = crumb_res.text.strip()
        if crumb_res.status_code != 200 or not crumb or "<" in crumb:
            raise ProviderError("yahoo: crumb fetch failed")
        _yahoo_session = _YahooSession(cookie, crumb, time.time())
        return _yahoo_session
    except Exception:
        _yahoo_session_failed_until = time.time() + 60
        raise


def _fetch_yahoo(url: str, with_crumb: bool = False) -> Any:
    global _yahoo_next_slot, _yahoo_cooldown_until, _yahoo_consecutive_429, _yahoo_session
    if time.time() < _yahoo_cooldown_until:
        raise ProviderError("yahoo rate-limited (cooling down)")
    headers: dict[str, str] = {}
    full = url
    with _yahoo_lock:
        if with_crumb:
            session = _yahoo_get_session()
            headers["Cookie"] = session.cookie
            full += ("&" if "?" in url else "?") + "crumb=" + session.crumb
    _yahoo_sem.acquire()
    try:
        wait = _yahoo_next_slot - time.time()
        _yahoo_next_slot = max(time.time(), _yahoo_next_slot) + 0.15
        if wait > 0:
            time.sleep(wait)
        res = httpx.get(full, headers={"User-Agent": UA, "Accept": "application/json", **headers}, timeout=_TIMEOUT)
        if res.status_code == 429:
            _yahoo_consecutive_429 += 1
            _yahoo_cooldown_until = time.time() + min(30 * _yahoo_consecutive_429, 300)
            raise ProviderError("yahoo 429")
        if with_crumb and res.status_code in (401, 403):
            _yahoo_session = None
        if res.status_code != 200:
            raise ProviderError(f"yahoo {res.status_code} for {url}")
        _yahoo_consecutive_429 = 0
        return res.json()
    finally:
        _yahoo_sem.release()


def _yahoo_quote_rows(r: dict) -> dict:
    return {
        "symbol": r.get("symbol"),
        "name": r.get("longName") or r.get("shortName"),
        "price": _num(r.get("regularMarketPrice")),
        "change": _num(r.get("regularMarketChange")),
        "changePercent": _num(r.get("regularMarketChangePercent")),
        "open": _num(r.get("regularMarketOpen")),
        "high": _num(r.get("regularMarketDayHigh")),
        "low": _num(r.get("regularMarketDayLow")),
        "previousClose": _num(r.get("regularMarketPreviousClose")),
        "bid": _num(r.get("bid")),
        "ask": _num(r.get("ask")),
        "volume": _num(r.get("regularMarketVolume")),
        "avgVolume": _num(r.get("averageDailyVolume3Month")),
        "marketCap": _num(r.get("marketCap")),
        "pe": _num(r.get("trailingPE")),
        "eps": _num(r.get("epsTrailingTwelveMonths")),
        "dividendYield": _num(r.get("trailingAnnualDividendYield")),
        "week52High": _num(r.get("fiftyTwoWeekHigh")),
        "week52Low": _num(r.get("fiftyTwoWeekLow")),
        "beta": _num(r.get("beta")),
        "sharesOutstanding": _num(r.get("sharesOutstanding")),
        "currency": r.get("currency"),
        "exchange": r.get("fullExchangeName") or r.get("exchange"),
        "marketState": r.get("marketState"),
        "time": _num(r.get("regularMarketTime")),
        "source": "yahoo",
    }


def _fetch_yahoo_quotes(symbols: list[str]) -> list[dict]:
    url = "https://query1.finance.yahoo.com/v7/finance/quote?symbols=" + httpx.QueryParams({"s": ",".join(symbols)})["s"]
    json = _fetch_yahoo(url, with_crumb=True)
    return [_yahoo_quote_rows(r) for r in (json or {}).get("quoteResponse", {}).get("result", [])]


def _fetch_yahoo_quote_from_chart(symbol: str) -> dict:
    json = _fetch_yahoo(
        f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?range=1d&interval=1d"
    )
    meta = ((json or {}).get("chart", {}).get("result") or [{}])[0].get("meta")
    if not meta:
        raise ProviderError(f"yahoo chart: no meta for {symbol}")
    price = _num(meta.get("regularMarketPrice"))
    prev = _num(meta.get("chartPreviousClose") or meta.get("previousClose"))
    row = _yahoo_quote_rows({})
    row.update(
        {
            "symbol": meta.get("symbol") or symbol,
            "name": meta.get("longName") or meta.get("shortName"),
            "price": price,
            "change": price - prev if price is not None and prev is not None else None,
            "changePercent": (price - prev) / prev * 100
            if price is not None and prev
            else None,
            "high": _num(meta.get("regularMarketDayHigh")),
            "low": _num(meta.get("regularMarketDayLow")),
            "previousClose": prev,
            "volume": _num(meta.get("regularMarketVolume")),
            "week52High": _num(meta.get("fiftyTwoWeekHigh")),
            "week52Low": _num(meta.get("fiftyTwoWeekLow")),
            "currency": meta.get("currency"),
            "exchange": meta.get("fullExchangeName") or meta.get("exchangeName"),
            "time": _num(meta.get("regularMarketTime")),
            "source": "yahoo-chart",
        }
    )
    return row


def _fetch_yahoo_history(symbol: str, range_: str, interval: str) -> list[dict]:
    url = (
        f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
        f"?range={range_}&interval={interval}&includePrePost=false"
    )
    json = _fetch_yahoo(url)
    result = ((json or {}).get("chart", {}).get("result") or [None])[0]
    if not result:
        raise ProviderError(f"yahoo: no chart data for {symbol}")
    ts = result.get("timestamp") or []
    q = (result.get("indicators", {}).get("quote") or [{}])[0]
    candles = []
    for i, t in enumerate(ts):
        try:
            o, h, l, c = q["open"][i], q["high"][i], q["low"][i], q["close"][i]
        except (KeyError, IndexError, TypeError):
            continue
        if o is None or h is None or l is None or c is None:
            continue
        candles.append(
            {"time": int(t), "open": o, "high": h, "low": l, "close": c, "volume": (q.get("volume") or [0] * len(ts))[i] or 0}
        )
    return candles


def _fetch_yahoo_search(query: str) -> list[dict]:
    url = f"https://query2.finance.yahoo.com/v1/finance/search?q={query}&quotesCount=12&newsCount=0"
    json = _fetch_yahoo(url)
    return [
        {
            "symbol": r.get("symbol"),
            "name": r.get("longname") or r.get("shortname") or r.get("symbol"),
            "exchange": r.get("exchDisp") or r.get("exchange") or "",
            "type": r.get("quoteType") or r.get("typeDisp") or "",
        }
        for r in (json or {}).get("quotes", [])
        if r.get("symbol")
    ]


def _fetch_yahoo_options(symbol: str, date: int | None = None) -> dict:
    url = f"https://query2.finance.yahoo.com/v7/finance/options/{symbol}"
    if date:
        url += f"?date={date}"
    json = _fetch_yahoo(url, with_crumb=True)
    result = ((json or {}).get("optionChain", {}).get("result") or [None])[0]
    if not result:
        raise ProviderError(f"yahoo: no option chain for {symbol}")
    chain = (result.get("options") or [{}])[0]

    def pick(o: dict) -> dict:
        return {
            "strike": _num(o.get("strike")),
            "lastPrice": _num(o.get("lastPrice")),
            "bid": _num(o.get("bid")),
            "ask": _num(o.get("ask")),
            "change": _num(o.get("change")),
            "percentChange": _num(o.get("percentChange")),
            "volume": _num(o.get("volume")),
            "openInterest": _num(o.get("openInterest")),
            "impliedVolatility": _num(o.get("impliedVolatility")),
            "inTheMoney": bool(o.get("inTheMoney")),
        }

    return {
        "symbol": symbol,
        "underlyingPrice": _num((result.get("quote") or {}).get("regularMarketPrice")),
        "expirationDates": result.get("expirationDates") or [],
        "selectedDate": chain.get("expirationDate"),
        "calls": [pick(o) for o in chain.get("calls") or []],
        "puts": [pick(o) for o in chain.get("puts") or []],
    }


# --------------------------------------------------------------------------
# Stooq
# --------------------------------------------------------------------------

def _stooq_symbol(symbol: str) -> str:
    s = symbol.lower()
    if s.startswith("^"):
        return s
    if "." in s or "=" in s or "-" in s:
        return s
    return s + ".us"


def _fetch_stooq_history(symbol: str) -> list[dict]:
    url = f"https://stooq.com/q/d/l/?s={_stooq_symbol(symbol)}&i=d"
    text = _http_get_text(url)
    lines = text.strip().split("\n")
    if len(lines) < 2 or not lines[0].startswith("Date"):
        raise ProviderError(f"stooq: no data for {symbol}")
    candles = []
    for line in lines[1:]:
        parts = line.split(",")
        if len(parts) < 6:
            continue
        date, o, h, l, c, v = parts[:6]
        try:
            t = int(dt.datetime.fromisoformat(date).replace(tzinfo=dt.UTC).timestamp())
            close = float(c)
        except (ValueError, TypeError):
            continue
        candles.append(
            {"time": t, "open": float(o), "high": float(h), "low": float(l), "close": close, "volume": float(v or 0)}
        )
    return candles


def _fetch_stooq_quote(symbol: str) -> dict:
    url = f"https://stooq.com/q/l/?s={_stooq_symbol(symbol)}&f=sd2t2ohlcv&h&e=csv"
    text = _http_get_text(url)
    lines = text.strip().split("\n")
    if len(lines) < 2:
        raise ProviderError("stooq: empty quote")
    parts = lines[1].split(",")
    if len(parts) < 8:
        raise ProviderError(f"stooq: bad row for {symbol}")
    sym, _, _, o, h, l, c, v = parts[:8]
    try:
        price = float(c)
    except ValueError:
        raise ProviderError(f"stooq: no quote for {symbol}")
    row = _yahoo_quote_rows({})
    row.update(
        {
            "symbol": symbol.upper(),
            "name": sym,
            "price": price,
            "open": float(o) if o else None,
            "high": float(h) if h else None,
            "low": float(l) if l else None,
            "volume": float(v) if v else None,
            "source": "stooq",
        }
    )
    return row


# --------------------------------------------------------------------------
# Nasdaq
# --------------------------------------------------------------------------

_nasdaq_headers = {
    "User-Agent": UA,
    "Accept": "application/json",
    "Origin": "https://www.nasdaq.com",
    "Referer": "https://www.nasdaq.com/",
}
_nasdaq_sem = threading.Semaphore(6)
_nasdaq_asset_class: dict[str, str] = {}
_NASDAQ_KNOWN_ETFS = {
    "SPY", "DIA", "QQQ", "GLD", "USO", "UUP", "IWM", "VTI", "TLT",
    "FEZ", "IEUR", "EWG", "EWU", "EWQ", "EWI",
}


def _nasdaq_fetch(url: str) -> Any:
    with _nasdaq_sem:
        json = _http_get_json(url, _nasdaq_headers)
    data = (json or {}).get("data")
    if data is None:
        raise ProviderError(f"nasdaq: no data in response for {url}")
    return data


def _nasdaq_money(s: Any) -> float | None:
    if not isinstance(s, str):
        return None
    try:
        return float(s.replace("$", "").replace(",", ""))
    except ValueError:
        return None


def _nasdaq_asset_class_for(symbol: str) -> str:
    sym = symbol.upper()
    if sym in _nasdaq_asset_class:
        return _nasdaq_asset_class[sym]
    try:
        rows = _nasdaq_fetch(
            f"https://api.nasdaq.com/api/autocomplete/slookup/10?search={symbol}&limit=10"
        )
        match = next((r for r in rows if str(r.get("symbol", "")).upper() == sym), None)
        if match:
            klass = "etf" if str(match.get("asset", "")).upper() == "ETF" else "stocks"
            _nasdaq_asset_class[sym] = klass
            return klass
    except Exception:
        pass
    return "etf" if sym in _NASDAQ_KNOWN_ETFS else "stocks"


def _fetch_nasdaq_quote(symbol: str) -> dict:
    klass = _nasdaq_asset_class_for(symbol)
    info = _nasdaq_fetch(f"https://api.nasdaq.com/api/quote/{symbol}/info?assetclass={klass}")
    try:
        summary = _nasdaq_fetch(f"https://api.nasdaq.com/api/quote/{symbol}/summary?assetclass={klass}")
    except Exception:
        summary = {}
    price = _nasdaq_money((info.get("primaryData") or {}).get("lastSalePrice"))
    prev = _nasdaq_money(((summary.get("summaryData") or {}).get("PreviousClose") or {}).get("value"))
    row = _yahoo_quote_rows({})
    row.update(
        {
            "symbol": symbol.upper(),
            "name": (info.get("companyName") or symbol).split(" Common Stock")[0],
            "price": price,
            "change": price - prev if price is not None and prev is not None else None,
            "changePercent": (price - prev) / prev * 100
            if price is not None and prev
            else None,
            "previousClose": prev,
            "open": _nasdaq_money(((summary.get("summaryData") or {}).get("Open") or {}).get("value")),
            "high": _nasdaq_money(((summary.get("summaryData") or {}).get("High") or {}).get("value")),
            "low": _nasdaq_money(((summary.get("summaryData") or {}).get("Low") or {}).get("value")),
            "volume": _nasdaq_money(((summary.get("summaryData") or {}).get("Volume") or {}).get("value")),
            "marketCap": _nasdaq_money(((summary.get("summaryData") or {}).get("MarketCap") or {}).get("value")),
            "week52High": _nasdaq_money(((summary.get("summaryData") or {}).get("FiftTwoWeekHighLow") or {}).get("value", "").split(" - ")[-1])
            or _nasdaq_money(((summary.get("summaryData") or {}).get("FiftTwoWeekHighLow") or {}).get("value")),
            "week52Low": None,
            "source": "nasdaq",
        }
    )
    return row


_NASDAQ_RANGE_DAYS = {"1D": 5, "5D": 10, "1M": 35, "6M": 190, "YTD": 400, "1Y": 400, "5Y": 1900, "MAX": 7300}


def _fetch_nasdaq_history(symbol: str, range_key: str) -> list[dict]:
    days = _NASDAQ_RANGE_DAYS.get(range_key, 190)
    to = dt.datetime.now(dt.UTC)
    from_ = to - dt.timedelta(days=days)
    klass = _nasdaq_asset_class_for(symbol)
    data = _nasdaq_fetch(
        f"https://api.nasdaq.com/api/quote/{symbol}/chart?assetclass={klass}"
        f"&fromdate={from_.date()}&todate={to.date()}"
    )
    candles = []
    for p in data.get("chart") or []:
        z = p.get("z") or {}
        o, h, l, c = (_nasdaq_money(z.get(k)) for k in ("open", "high", "low", "close"))
        if o is None or h is None or l is None or c is None:
            continue
        candles.append({"time": int(p.get("x", 0) / 1000), "open": o, "high": h, "low": l, "close": c, "volume": _nasdaq_money(z.get("volume")) or 0})
    return candles


def _fetch_nasdaq_options(symbol: str, expiry: str | None = None) -> dict:
    to = dt.datetime.now(dt.UTC) + dt.timedelta(days=60)
    from_ = dt.datetime.now(dt.UTC)
    data = _nasdaq_fetch(
        f"https://api.nasdaq.com/api/quote/{symbol}/option-chain?assetclass=stocks&limit=2000"
        f"&fromdate={from_.date()}&todate={to.date()}"
    )
    rows = [r for r in ((data.get("table") or {}).get("rows") or []) if r.get("strike")]
    dates = sorted({r.get("expiryDate") for r in rows if r.get("expiryDate")})
    selected = expiry if expiry in dates else (dates[0] if dates else None)
    selected_rows = [r for r in rows if r.get("expiryDate") == selected]

    def num(s: Any) -> float | None:
        if not isinstance(s, str) or s == "--":
            return None
        try:
            return float(s.replace(",", ""))
        except ValueError:
            return None

    calls, puts = [], []
    for r in selected_rows:
        strike = num(r.get("strike"))
        calls.append(
            {"strike": strike, "lastPrice": num(r.get("c_Last")), "bid": num(r.get("c_Bid")), "ask": num(r.get("c_Ask")), "volume": num(r.get("c_Volume")), "openInterest": num(r.get("c_Openinterest")), "inTheMoney": bool(r.get("c_colour"))}
        )
        puts.append(
            {"strike": strike, "lastPrice": num(r.get("p_Last")), "bid": num(r.get("p_Bid")), "ask": num(r.get("p_Ask")), "volume": num(r.get("p_Volume")), "openInterest": num(r.get("p_Openinterest")), "inTheMoney": bool(r.get("p_colour"))}
        )
    m = re.search(r"\$([\d.,]+)", str(data.get("lastTrade") or ""))
    return {
        "symbol": symbol,
        "underlyingPrice": float(m.group(1).replace(",", "")) if m else None,
        "expirationDates": dates,
        "selectedDate": selected,
        "calls": calls,
        "puts": puts,
    }


def _fetch_nasdaq_earnings_surprise(symbol: str) -> list[dict]:
    data = _nasdaq_fetch(f"https://api.nasdaq.com/api/company/{symbol}/earnings-surprise")
    rows = ((data.get("earningsSurpriseTable") or {}).get("rows") or [])
    out = []
    for r in rows:
        try:
            m, d, y = [int(x) for x in str(r.get("dateReported") or "").split("/")]
        except (ValueError, TypeError):
            continue
        out.append(
            {
                "fiscalQtrEnd": r.get("fiscalQtrEnd") or "",
                "dateReported": int(dt.datetime(y, m, d, tzinfo=dt.UTC).timestamp()),
                "eps": _nasdaq_money(str(r.get("eps") or "")) if r.get("eps") is not None else None,
                "consensusForecast": _nasdaq_money(str(r.get("consensusForecast") or "")) if r.get("consensusForecast") is not None else None,
                "surprisePercent": _nasdaq_money(str(r.get("percentageSurprise") or "")) if r.get("percentageSurprise") is not None else None,
            }
        )
    return out


# --------------------------------------------------------------------------
# TradingView scanner
# --------------------------------------------------------------------------

_TV_HEADERS = {
    "User-Agent": UA,
    "Referer": "https://www.tradingview.com/",
    "Origin": "https://www.tradingview.com",
}


def _tv_to_exchange(exchange: str | None) -> str:
    e = (exchange or "").upper()
    if "NASDAQ" in e:
        return "NASDAQ"
    if e == "NYSE":
        return "NYSE"
    if "AMERICAN" in e or e == "PSE" or "ARCA" in e or "AMEX" in e:
        return "AMEX"
    return "NASDAQ"


def terminal_us_equity_instrument_id(symbol: str, exchange: str | None) -> str:
    """The deterministic terminal identity for a scanner-verified US equity."""

    def part(value: str) -> str:
        escaped = value.lower().replace(".", "_dot_")
        return re.sub(r"[^a-z0-9:_-]+", "-", escaped).strip("-")

    return f"instrument:us-equity-{part(_tv_to_exchange(exchange))}-{part(symbol)}"


TV_FUNDAMENTAL_COLUMNS = [
    "open",
    "price_earnings_ttm",
    "earnings_per_share_basic_ttm",
    "dividends_yield_current",
    "beta_1_year",
    "total_shares_outstanding",
    "market_cap_basic",
    "fundamental_currency_code",
]


def _fetch_tv_fundamentals(entries: list[dict]) -> dict[str, dict]:
    tickers = [f"{_tv_to_exchange(e.get('exchange'))}:{e['symbol']}" for e in entries]
    if not tickers:
        return {}
    json = _http_post_json(
        "https://scanner.tradingview.com/america/scan",
        {"symbols": {"tickers": tickers}, "columns": TV_FUNDAMENTAL_COLUMNS},
        _TV_HEADERS,
    )
    out = {}
    try:
        for row in (json or {}).get("data") or []:
            sym = row["s"].split(":")[1]
            o, pe, eps, dy, beta, shares, market_cap, currency = row["d"]
            out[sym] = {
                "open": _num(o),
                "pe": _num(pe),
                "eps": _num(eps),
                "dividendYield": dy / 100 if dy is not None else None,
                "dividendYieldPercent": _num(dy),
                "beta": _num(beta),
                "sharesOutstanding": _num(shares),
                "marketCap": _num(market_cap),
                "fundamentalCurrency": currency if isinstance(currency, str) else None,
            }
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        raise ProviderError("TradingView fundamentals changed shape") from exc
    return out


def _fetch_tv_market_scan(limit: int = 1500) -> list[dict]:
    json = _http_post_json(
        "https://scanner.tradingview.com/america/scan",
        {
            "columns": ["description", "close", "change", "market_cap_basic", "sector", "volume", "exchange"],
            "filter": [
                {"left": "type", "operation": "equal", "right": "stock"},
                {"left": "typespecs", "operation": "has", "right": ["common"]},
            ],
            "sort": {"sortBy": "market_cap_basic", "sortOrder": "desc"},
            "range": [0, limit],
        },
        _TV_HEADERS,
    )
    rows = []
    for r in (json or {}).get("data") or []:
        name, close, change, cap, sector, vol, exch = r["d"]
        symbol = r["s"].split(":")[1]
        if not symbol or exch == "OTC":
            continue
        rows.append(
            {
                "symbol": symbol,
                "name": name or symbol,
                "price": _num(close),
                "changePercent": _num(change),
                "marketCap": _num(cap),
                "sector": sector or "Other",
                "volume": _num(vol),
                "exchange": exch or "",
            }
        )
    return rows


_TV_EUROPE_MARKETS = [
    {"region": "uk", "exchange": "LSE", "country": "United Kingdom"},
    {"region": "germany", "exchange": "XETR", "country": "Germany"},
    {"region": "france", "exchange": "EURONEXT", "country": "France"},
    {"region": "netherlands", "exchange": "EURONEXT", "country": "Netherlands"},
    {"region": "switzerland", "exchange": "SIX", "country": "Switzerland"},
    {"region": "italy", "exchange": "MIL", "country": "Italy"},
    {"region": "spain", "exchange": "BME", "country": "Spain"},
    {"region": "sweden", "exchange": "OMXSTO", "country": "Sweden"},
    {"region": "belgium", "exchange": "EURONEXT", "country": "Belgium"},
]


def _fetch_tv_europe_scan_one(m: dict, per_market_limit: int) -> list[dict]:
    json = _http_post_json(
        f"https://scanner.tradingview.com/{m['region']}/scan",
        {
            "columns": ["description", "close", "change", "market_cap_basic", "sector", "volume", "fundamental_currency_code"],
            "filter": [
                {"left": "type", "operation": "equal", "right": "stock"},
                {"left": "typespecs", "operation": "has", "right": ["common"]},
                {"left": "country", "operation": "equal", "right": m["country"]},
                {"left": "exchange", "operation": "equal", "right": m["exchange"]},
            ],
            "sort": {"sortBy": "market_cap_basic", "sortOrder": "desc"},
            "range": [0, per_market_limit],
        },
        _TV_HEADERS,
    )
    rows = []
    for r in (json or {}).get("data") or []:
        name, close, change, cap, sector, vol, ccy = r["d"]
        symbol = r["s"].split(":")[1]
        if not symbol:
            continue
        rows.append(
            {
                "symbol": symbol,
                "name": name or symbol,
                "price": _num(close),
                "changePercent": _num(change),
                "marketCap": _num(cap),
                "sector": sector or "Other",
                "volume": _num(vol),
                "exchange": m["exchange"],
                "country": m["country"],
                "currency": ccy or None,
            }
        )
    return rows


def _fetch_tv_europe_market_scan(limit: int = 1500) -> list[dict]:
    rows: list[dict] = []
    for m in _TV_EUROPE_MARKETS:
        try:
            rows.extend(_fetch_tv_europe_scan_one(m, 300))
        except Exception:
            continue
    rows.sort(key=lambda r: r.get("marketCap") or 0, reverse=True)
    return rows[:limit]


_TV_EARNINGS_COLUMNS = [
    "earnings_release_next_date",
    "earnings_release_date",
    "earnings_per_share_forecast_next_fq",
    "earnings_per_share_fq",
]


def _fetch_tv_earnings_calendar(symbols: list[str]) -> list[dict]:
    tickers = [f"NASDAQ:{s}" for s in symbols]
    json = _http_post_json(
        "https://scanner.tradingview.com/america/scan",
        {"symbols": {"tickers": tickers}, "columns": _TV_EARNINGS_COLUMNS},
        _TV_HEADERS,
    )
    out = []
    for r in (json or {}).get("data") or []:
        symbol = r["s"].split(":")[1]
        next_d, last_d, fcast, last_eps = r["d"]
        out.append(
            {
                "symbol": symbol,
                "nextEarningsDate": next_d,
                "lastEarningsDate": last_d,
                "epsForecast": _num(fcast),
                "epsActual": _num(last_eps),
            }
        )
    return out


def _fetch_tv_search(query: str) -> list[dict]:
    json = _http_get_json(
        f"https://symbol-search.tradingview.com/symbol_search/?text={query}&hl=1&exchange=&lang=en&search_type=undefined&domain=production",
        _TV_HEADERS,
    )
    rows = json if isinstance(json, list) else (json or {}).get("symbols", [])
    return [
        {
            "symbol": r.get("symbol"),
            "name": r.get("description") or r.get("symbol"),
            "exchange": r.get("exchange") or "",
            "type": r.get("type") or "",
        }
        for r in rows
        if r.get("symbol")
    ][:12]


# --------------------------------------------------------------------------
# FRED / ECB
# --------------------------------------------------------------------------

def _fetch_fred_series(series_id: str, last_n: int = 260) -> list[dict]:
    text = _http_get_text(f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}")
    lines = text.strip().split("\n")[1:]
    points = []
    for line in lines:
        parts = line.split(",")
        if len(parts) < 2:
            continue
        date, raw = parts[0], parts[1]
        try:
            value = float(raw)
        except ValueError:
            continue
        points.append({"date": date, "value": value})
    return points[-last_n:]


def fred_latest(series_id: str) -> dict | None:
    points = _fetch_fred_series(series_id, 5)
    return points[-1] if points else None


def _fetch_ecb_series(flow_ref: str, key: str, last_n: int = 260) -> list[dict]:
    url = f"https://data-api.ecb.europa.eu/service/data/{flow_ref}/{key}?format=csvdata&lastNObservations={last_n}"
    text = _http_get_text(url)
    lines = text.strip().split("\n")
    if len(lines) < 2:
        return []
    header = lines[0].split(",")
    try:
        t_idx = header.index("TIME_PERIOD")
        v_idx = header.index("OBS_VALUE")
    except ValueError:
        return []
    points = []
    for line in lines[1:]:
        cols = line.split(",")
        if len(cols) <= max(t_idx, v_idx):
            continue
        date, raw = cols[t_idx], cols[v_idx]
        if not date or not raw:
            continue
        try:
            value = float(raw)
        except ValueError:
            continue
        points.append({"date": date, "value": value})
    return points[-last_n:]


def ecb_latest(flow_ref: str, key: str) -> dict | None:
    points = _fetch_ecb_series(flow_ref, key, 5)
    return points[-1] if points else None


# --------------------------------------------------------------------------
# Binance / CoinGecko
# --------------------------------------------------------------------------

_BINANCE_NAMES = {
    "BTCUSDT": "Bitcoin", "ETHUSDT": "Ethereum", "SOLUSDT": "Solana", "BNBUSDT": "BNB",
    "XRPUSDT": "XRP", "ADAUSDT": "Cardano", "DOGEUSDT": "Dogecoin", "AVAXUSDT": "Avalanche",
    "DOTUSDT": "Polkadot", "LINKUSDT": "Chainlink", "LTCUSDT": "Litecoin", "MATICUSDT": "Polygon",
}
CRYPTO_SYMBOLS = {s.replace("USDT", "") for s in _BINANCE_NAMES}
# api.binance.com is geo-blocked (HTTP 451) from some networks; the public
# data-api mirror serves the same REST surface and is reachable from cloud VMs.
_BINANCE_BASES = ["https://api.binance.com", "https://data-api.binance.vision"]


def _fetch_binance(path: str) -> Any:
    last_err: Exception | None = None
    for base in _BINANCE_BASES:
        try:
            res = _http_get(base + path)
            if res.status_code == 200:
                return res.json()
            last_err = ProviderError(f"binance {res.status_code}")
        except Exception as e:  # noqa: BLE001
            last_err = e
    raise last_err or ProviderError("binance unreachable")


def _fetch_binance_markets() -> list[dict]:
    symbols = list(_BINANCE_NAMES)
    url = "/api/v3/ticker/24hr?symbols=" + httpx.QueryParams({"s": str(symbols).replace("'", '"')})["s"]
    rows = _fetch_binance(url)
    out = [
        {
            "id": r["symbol"],
            "symbol": r["symbol"].replace("USDT", ""),
            "name": _BINANCE_NAMES.get(r["symbol"], r["symbol"]),
            "price": float(r["lastPrice"]),
            "changePercent24H": float(r["priceChangePercent"]),
            "marketCap": None,
            "volume24h": float(r["quoteVolume"]),
            "rank": None,
            "sparkline": [],
        }
        for r in rows
    ]
    out.sort(key=lambda r: r["volume24h"] or 0, reverse=True)
    return out


def _fetch_binance_order_book(symbol: str, limit: int = 20) -> dict:
    pair = symbol.upper() + "USDT"
    data = _fetch_binance(f"/api/v3/depth?symbol={pair}&limit={limit}")
    return {"bids": data.get("bids") or [], "asks": data.get("asks") or []}


def _fetch_binance_quote(symbol: str) -> dict:
    pair = symbol.upper() + "USDT"
    d = _fetch_binance(f"/api/v3/ticker/24hr?symbol={pair}")
    row = _yahoo_quote_rows({})
    row.update(
        {
            "symbol": symbol.upper(),
            "name": _BINANCE_NAMES.get(pair, symbol.upper()),
            "price": float(d["lastPrice"]),
            "change": float(d["priceChange"]),
            "changePercent": float(d["priceChangePercent"]),
            "open": float(d["openPrice"]),
            "high": float(d["highPrice"]),
            "low": float(d["lowPrice"]),
            "previousClose": float(d["prevClosePrice"]),
            "bid": float(d["bidPrice"]) if d.get("bidPrice") else None,
            "ask": float(d["askPrice"]) if d.get("askPrice") else None,
            "volume": float(d["volume"]),
            "currency": "USD",
            "exchange": "Binance",
            "marketState": "Open",
            "source": "binance",
        }
    )
    return row


_BINANCE_RANGE_TO_KLINE = {
    "1D": {"interval": "1h", "limit": 24},
    "5D": {"interval": "4h", "limit": 30},
    "1M": {"interval": "1d", "limit": 30},
    "6M": {"interval": "1d", "limit": 180},
    "YTD": {"interval": "1d", "limit": 365},
    "1Y": {"interval": "1d", "limit": 365},
    "5Y": {"interval": "1w", "limit": 260},
    "MAX": {"interval": "1w", "limit": 400},
}


def _fetch_binance_history(symbol: str, range_key: str) -> list[dict]:
    cfg = _BINANCE_RANGE_TO_KLINE.get(range_key, _BINANCE_RANGE_TO_KLINE["6M"])
    pair = symbol.upper().replace("/", "") if "/" in symbol else _crypto_base(symbol) + "USDT"
    rows = _fetch_binance(f"/api/v3/klines?symbol={pair}&interval={cfg['interval']}&limit={cfg['limit']}")
    return [
        {
            "time": int(r[0] / 1000),
            "open": float(r[1]),
            "high": float(r[2]),
            "low": float(r[3]),
            "close": float(r[4]),
            "volume": float(r[5]),
        }
        for r in rows
    ]


def _fetch_coingecko_markets(per_page: int = 50) -> list[dict]:
    url = (
        "https://api.coingecko.com/api/v3/coins/markets?vs_currency=usd&order=market_cap_desc"
        f"&per_page={per_page}&page=1&sparkline=true&price_change_percentage=24h"
    )
    rows = _http_get_json(url)
    return [
        {
            "id": r.get("id"),
            "symbol": (r.get("symbol") or "").upper(),
            "name": r.get("name"),
            "price": r.get("current_price"),
            "changePercent24H": _num(r.get("price_change_percentage_24h")),
            "marketCap": _num(r.get("market_cap")),
            "volume24h": _num(r.get("total_volume")),
            "rank": r.get("market_cap_rank"),
            "sparkline": (r.get("sparkline_in_7d") or {}).get("price") or [],
        }
        for r in rows
    ]


def _fetch_coingecko_global() -> dict:
    d = (_http_get_json("https://api.coingecko.com/api/v3/global") or {}).get("data") or {}
    return {
        "totalMarketCap": (d.get("total_market_cap") or {}).get("usd") or 0,
        "btcDominance": (d.get("market_cap_percentage") or {}).get("btc") or 0,
        "ethDominance": (d.get("market_cap_percentage") or {}).get("eth") or 0,
    }


# --------------------------------------------------------------------------
# News (RSS)
# --------------------------------------------------------------------------

def _parse_rss(url: str, publisher: str, symbol: str | None) -> list[dict]:
    text = _http_get_text(url, {"User-Agent": UA})
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        raise ProviderError(f"rss: bad xml for {url}")
    items = []
    for item in root.iter("item"):
        title = item.findtext("title")
        link = item.findtext("link")
        if not title or not link:
            continue
        pub = item.findtext("pubDate")
        source = item.findtext("{http://rssnamespace.org/feedburner/ext/0.9}source") or item.findtext("source")
        items.append(
            {
                "title": title,
                "link": link,
                "publisher": (source or publisher),
                "publishedAt": pub,
                "symbol": symbol,
            }
        )
    return items


def _fetch_symbol_news(symbol: str) -> list[dict]:
    url = f"https://feeds.finance.yahoo.com/rss/2.0/headline?s={symbol}&region=US&lang=en-US"
    return _parse_rss(url, "Yahoo Finance", symbol)


def _fetch_top_news(query: str = "stock market") -> list[dict]:
    url = f"https://news.google.com/rss/search?q={query}&hl=en-US&gl=US&ceid=US:en"
    return _parse_rss(url, "Google News", None)


def news_dedupe(lists: list[list[dict]]) -> list[dict]:
    seen: set[str] = set()
    out = []
    for items in lists:
        for item in items:
            key = re.sub(r"[^a-z0-9]+", " ", item["title"].lower()).strip()[:80]
            if key in seen:
                continue
            seen.add(key)
            out.append(item)
    out.sort(key=lambda i: i.get("publishedAt") or "", reverse=True)
    return out


# --------------------------------------------------------------------------
# Econ calendar (Forex Factory + FRED actuals)
# --------------------------------------------------------------------------

def _fetch_ff_week(which: str = "thisweek") -> list[dict]:
    json = _http_get_json(
        f"https://nfs.faireconomy.media/ff_calendar_{which}.json",
        {"User-Agent": "Mozilla/5.0"},
    )
    return json if isinstance(json, list) else []


_FF_MATCHERS = [
    {"test": lambda t, c: c == "USD" and re.search(r"federal funds rate", t, re.I) is not None, "seriesId": "DFEDTARU", "kind": "level", "cadence": "rate"},
    {"test": lambda t, c: c == "EUR" and re.search(r"main refinancing rate", t, re.I) is not None, "seriesId": "ECBMRRFR", "kind": "level", "cadence": "rate"},
    {"test": lambda t, c: c == "EUR" and re.search(r"deposit facility rate", t, re.I) is not None, "seriesId": "ECBDFR", "kind": "level", "cadence": "rate"},
    {"test": lambda t, c: c == "USD" and re.search(r"non-?farm employment change", t, re.I) is not None, "seriesId": "PAYEMS", "kind": "change", "cadence": "monthly"},
    {"test": lambda t, c: c == "USD" and re.search(r"^unemployment rate$", t, re.I) is not None, "seriesId": "UNRATE", "kind": "level", "cadence": "monthly"},
    {"test": lambda t, c: c == "USD" and re.search(r"^core cpi y/y$", t, re.I) is not None, "seriesId": "CPILFESL", "kind": "yoy_pct", "cadence": "monthly"},
    {"test": lambda t, c: c == "USD" and re.search(r"^core cpi m/m$", t, re.I) is not None, "seriesId": "CPILFESL", "kind": "mom_pct", "cadence": "monthly"},
    {"test": lambda t, c: c == "USD" and re.search(r"^cpi y/y$", t, re.I) is not None, "seriesId": "CPIAUCSL", "kind": "yoy_pct", "cadence": "monthly"},
    {"test": lambda t, c: c == "USD" and re.search(r"^cpi m/m$", t, re.I) is not None, "seriesId": "CPIAUCSL", "kind": "mom_pct", "cadence": "monthly"},
]


def _ff_actual_for(title: str, country: str, event_date: dt.datetime) -> str | None:
    if event_date.timestamp() > time.time():
        return None
    matcher = next((m for m in _FF_MATCHERS if m["test"](title, country)), None)
    if not matcher:
        return None
    try:
        points = _fetch_fred_series(matcher["seriesId"], 24)
        if not points:
            return None
        last = points[-1]
        last_date = dt.datetime.fromisoformat(last["date"]).replace(tzinfo=dt.UTC)
        if matcher["cadence"] == "rate":
            if last_date.timestamp() < event_date.timestamp() - 3 * 86400:
                return None
        else:
            ref = dt.datetime(event_date.year, event_date.month, 1, tzinfo=dt.UTC) - dt.timedelta(days=1)
            if not (last_date.year == ref.year and last_date.month == ref.month):
                return None
        if matcher["kind"] == "level":
            return f"{last['value']:.2f}%"
        prev = points[-2] if len(points) >= 2 else None
        if matcher["kind"] == "change":
            return f"{round(last['value'] - prev['value'])}K" if prev else None
        if matcher["kind"] == "mom_pct":
            return f"{(last['value'] - prev['value']) / prev['value'] * 100:.1f}%" if prev else None
        year_ago = next((p for p in reversed(points) if last_date.timestamp() - dt.datetime.fromisoformat(p["date"]).replace(tzinfo=dt.UTC).timestamp() >= 360 * 86400), None)
        return f"{(last['value'] - year_ago['value']) / year_ago['value'] * 100:.1f}%" if year_ago else None
    except Exception:
        return None


def _fetch_weekly_econ_events() -> list[dict]:
    raw = _fetch_ff_week("thisweek")
    events = []
    for e in raw:
        date = dt.datetime.fromisoformat(e["date"].replace("Z", "+00:00"))
        events.append(
            {
                "title": e.get("title"),
                "country": e.get("country"),
                "date": date.isoformat(),
                "impact": e.get("impact") or "Low",
                "forecast": e.get("forecast") or None,
                "previous": e.get("previous") or None,
                "actual": _ff_actual_for(e.get("title") or "", e.get("country") or "", date),
            }
        )
    events.sort(key=lambda e: e["date"])
    return events


# --------------------------------------------------------------------------
# FINRA short volume
# --------------------------------------------------------------------------

def _fetch_finra_day(date_str: str) -> dict[str, dict] | None:
    url = f"https://cdn.finra.org/equity/regsho/daily/CNMSshvol{date_str}.txt"
    res = _http_get(url, {"User-Agent": UA})
    if res.status_code != 200:
        return None
    lines = res.text.strip().split("\n")
    out = {}
    for line in lines[1:]:
        parts = line.split("|")
        if len(parts) < 5:
            continue
        date, symbol, short_vol, short_ex, total_vol = parts[:5]
        try:
            out[symbol] = {
                "date": date,
                "shortVolume": int(short_vol),
                "shortExemptVolume": int(short_ex or 0),
                "totalVolume": int(total_vol),
            }
        except ValueError:
            continue
    return out


def finra_latest_day() -> dict[str, dict]:
    today = dt.datetime.now(dt.UTC)
    for i in range(7):
        d = today - dt.timedelta(days=i)
        data = _fetch_finra_day(d.strftime("%Y%m%d"))
        if data:
            return data
    raise ProviderError("finra: no short volume file found in the last 7 days")


# --------------------------------------------------------------------------
# SEC EDGAR insider transactions
# --------------------------------------------------------------------------

_edgar_ticker_map: dict[str, str] | None = None


def _fetch_edgar(url: str) -> Any:
    res = httpx.get(url, headers={"User-Agent": _sec_ua(), "Accept": "application/json"}, timeout=_TIMEOUT)
    if res.status_code != 200:
        raise ProviderError(f"sec edgar {res.status_code} for {url}")
    return res.json()


def _edgar_resolve_cik(symbol: str) -> str | None:
    global _edgar_ticker_map
    if _edgar_ticker_map is None:
        data = _fetch_edgar("https://www.sec.gov/files/company_tickers.json")
        _edgar_ticker_map = {
            r["ticker"].upper(): str(r["cik_str"]).zfill(10)
            for r in data.values()
        }
    return _edgar_ticker_map.get(symbol.upper())


def _edgar_recent_form4(cik: str, limit: int) -> list[dict]:
    data = _fetch_edgar(f"https://data.sec.gov/submissions/CIK{cik}.json")
    recent = (data.get("filings") or {}).get("recent") or {}
    out = []
    forms = recent.get("form") or []
    for i, form in enumerate(forms):
        if len(out) >= limit:
            break
        if form != "4":
            continue
        out.append(
            {
                "accessionNumber": recent["accessionNumber"][i],
                "filingDate": recent["filingDate"][i],
                "primaryDocument": recent["primaryDocument"][i],
            }
        )
    return out


def _edgar_parse_form4(cik: str, filing: dict) -> list[dict]:
    accession = filing["accessionNumber"].replace("-", "")
    filename = filing["primaryDocument"].split("/")[-1]
    url = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accession}/{filename}"
    res = httpx.get(url, headers={"User-Agent": _sec_ua()}, timeout=_TIMEOUT)
    if res.status_code != 200:
        return []
    try:
        root = ET.fromstring(res.text)
    except ET.ParseError:
        return []

    def txt(el, *path):
        cur = el
        for p in path:
            cur = cur.find(p) if cur is not None else None
        return cur.text if cur is not None else None

    owner = root.find(".//reportingOwner")
    txns = []
    for txn in root.findall(".//nonDerivativeTransaction") + root.findall(".//derivativeTransaction"):
        shares = txt(txn, "transactionAmounts", "transactionShares", "value")
        price = txt(txn, "transactionAmounts", "transactionPricePerShare", "value")
        acq = txt(txn, "transactionAmounts", "transactionAcquiredDisposedCode", "value")
        owned = txt(txn, "postTransactionAmounts", "sharesOwnedFollowingTransaction", "value")
        try:
            shares_n = float(shares) if shares else None
            price_n = float(price) if price else None
            owned_n = float(owned) if owned else None
        except ValueError:
            shares_n = price_n = owned_n = None
        txns.append(
            {
                "filingDate": filing["filingDate"],
                "transactionDate": txt(txn, "transactionDate", "value") or filing["filingDate"],
                "ownerName": txt(owner, "reportingOwnerId", "rptOwnerName") if owner is not None else None,
                "ownerTitle": txt(owner, "reportingOwnerRelationship", "officerTitle") if owner is not None else None,
                "isDirector": txt(owner, "reportingOwnerRelationship", "isDirector") == "1" if owner is not None else False,
                "isOfficer": txt(owner, "reportingOwnerRelationship", "isOfficer") == "1" if owner is not None else False,
                "isTenPercentOwner": txt(owner, "reportingOwnerRelationship", "isTenPercentOwner") == "1" if owner is not None else False,
                "transactionCode": txt(txn, "transactionCoding", "transactionCode"),
                "acquiredDisposed": acq,
                "shares": shares_n,
                "pricePerShare": price_n,
                "value": shares_n * price_n if shares_n is not None and price_n is not None else None,
                "sharesOwnedAfter": owned_n,
            }
        )
    return txns


def _fetch_edgar_insider(symbol: str, limit: int = 20) -> list[dict]:
    cik = _edgar_resolve_cik(symbol)
    if not cik:
        raise ProviderError(f"sec edgar: no CIK for {symbol}")
    filings = _edgar_recent_form4(cik, limit)
    out = []
    for f in filings:
        try:
            out.extend(_edgar_parse_form4(cik, f))
        except Exception:
            continue
    out.sort(key=lambda t: t["filingDate"], reverse=True)
    return out[:limit]


# --------------------------------------------------------------------------
# Quotes fan-out (the multi-provider chain)
# --------------------------------------------------------------------------

def _is_vix(symbol: str) -> bool:
    return symbol.upper() in {"VIX", "^VIX"}


def _vix_quote() -> dict:
    row = _yahoo_quote_rows({})
    latest = fred_latest("VIXCLS")
    if not latest:
        raise ProviderError("fred: no VIX")
    prev_points = _fetch_fred_series("VIXCLS", 5)
    prev = prev_points[-2]["value"] if len(prev_points) >= 2 else None
    row.update(
        {
            "symbol": "^VIX",
            "name": "CBOE Volatility Index",
            "price": latest["value"],
            "change": latest["value"] - prev if prev is not None else None,
            "changePercent": (latest["value"] - prev) / prev * 100 if prev else None,
            "previousClose": prev,
            "currency": "USD",
            "exchange": "CBOE",
            "source": "fred",
        }
    )
    return row


def _vix_history(range_key: str) -> list[dict]:
    points = _fetch_fred_series("VIXCLS", 365)
    return [
        {
            "time": int(dt.datetime.fromisoformat(p["date"]).replace(tzinfo=dt.UTC).timestamp()),
            "open": p["value"],
            "high": p["value"],
            "low": p["value"],
            "close": p["value"],
            "volume": 0,
        }
        for p in points
    ]


_HL_INFO = "https://api.hyperliquid.xyz/info"


def _crypto_base(symbol: str) -> str:
    s = symbol.upper()
    for suffix in ("/USDT", "/USD", "-USDT", "-USD", "USDT"):
        if s.endswith(suffix):
            return s.removesuffix(suffix)
    return s


def _is_crypto_symbol(symbol: str) -> bool:
    return _crypto_base(symbol) in CRYPTO_SYMBOLS


def _is_xyz_symbol(symbol: str) -> bool:
    """A Hyperliquid HIP-3 equity/index/gold perp in the deployer's exact
    namespace (`xyz:SP500`, never a guessed Yahoo ticker)."""
    return bool(re.fullmatch(r"xyz:[A-Z0-9]{2,15}", symbol.lower(), flags=re.IGNORECASE))


def _hyperliquid_contexts(dex: str | None = None) -> dict[str, dict]:
    body = {"type": "metaAndAssetCtxs"}
    if dex is not None:
        body["dex"] = dex
    data = _http_post_json(_HL_INFO, body)
    meta, contexts = data[0], data[1]
    return {row["name"]: ctx for row, ctx in zip(meta.get("universe", []), contexts)}


def _hyperliquid_coin(symbol: str) -> tuple[str, str | None]:
    if _is_xyz_symbol(symbol):
        # Hyperliquid's dex prefix is lowercase and case-significant; the
        # market name after it is uppercase. `XYZ:NVDA` is a different coin
        # the venue does not have.
        return "xyz:" + symbol.split(":", 1)[1].upper(), "xyz"
    return _crypto_base(symbol), None


def _fetch_hyperliquid_quote(symbol: str) -> dict:
    coin, dex = _hyperliquid_coin(symbol)
    ctx = _hyperliquid_contexts(dex).get(coin)
    if ctx is None:
        raise ProviderError(f"hyperliquid has no {coin}")
    mark = _num(ctx.get("markPx"))
    prev = _num(ctx.get("prevDayPx"))
    change = (mark - prev) if mark is not None and prev is not None else None
    return {
        "symbol": coin if dex == "xyz" else symbol.upper(),
        "name": coin,
        "price": mark,
        "change": change,
        "changePercent": (change / prev * 100) if change is not None and prev else None,
        "open": None,
        "high": None,
        "low": None,
        "previousClose": prev,
        "bid": None,
        "ask": None,
        "volume": _num(ctx.get("dayNtlVlm")),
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
        "exchange": "Hyperliquid",
        "marketState": "perp",
        "time": dt.datetime.now(dt.UTC).timestamp(),
        "source": "hyperliquid",
    }


def _fetch_hyperliquid_history(symbol: str, range_key: str) -> list[dict]:
    coin, _dex = _hyperliquid_coin(symbol)
    interval = "1h" if range_key in ("1D", "5D", "1M") else "1d"
    days = {"1D": 2, "5D": 7, "1M": 35, "3M": 90, "6M": 190, "YTD": 370, "1Y": 370, "5Y": 1900, "MAX": 4000}.get(range_key, 190)
    start = int((dt.datetime.now(dt.UTC) - dt.timedelta(days=days)).timestamp() * 1000)
    data = _http_post_json(_HL_INFO, {"type": "candleSnapshot", "req": {
        "coin": coin, "interval": interval, "startTime": start,
    }})
    if not isinstance(data, list) or not data:
        raise ProviderError(f"hyperliquid returned no candles for {coin}")
    return [
        {"time": int(row["t"] / 1000), "open": float(row["o"]), "high": float(row["h"]),
         "low": float(row["l"]), "close": float(row["c"]), "volume": float(row.get("v") or 0)}
        for row in data
    ]


def get_funding() -> list[dict]:
    """Perp funding and open interest straight from the venue the paper desks
    trade on: native crypto perps plus the xyz equity/index/gold perps."""
    rows = []
    for dex in (None, "xyz"):
        for coin, ctx in _hyperliquid_contexts(dex).items():
            rows.append({
                "symbol": coin,
                "funding": _num(ctx.get("funding")),
                "openInterest": _num(ctx.get("openInterest")),
                "markPrice": _num(ctx.get("markPx")),
                "oraclePrice": _num(ctx.get("oraclePx")),
                "dayVolume": _num(ctx.get("dayNtlVlm")),
                "premium": _num(ctx.get("premium")),
            })
    return rows


def _is_hyperliquid_symbol(symbol: str) -> bool:
    return _is_crypto_symbol(symbol) or _is_xyz_symbol(symbol)


def get_quotes(symbols: list[str]) -> list[dict]:
    out = []
    crypto = [s for s in symbols if _is_hyperliquid_symbol(s)]
    rest = [s for s in symbols if not _is_hyperliquid_symbol(s)]
    if crypto:
        for s in crypto:
            providers = [("hyperliquid", lambda s=s: _fetch_hyperliquid_quote(s))]
            if not _is_xyz_symbol(s):
                providers.append(("binance", lambda s=s: _fetch_binance_quote(s)))
            for name, fn in providers:
                started = time.monotonic()
                try:
                    out.append(fn())
                    _record_provider(name, True, (time.monotonic() - started) * 1000)
                    break
                except Exception as e:  # noqa: BLE001
                    _record_provider(name, False, (time.monotonic() - started) * 1000, f"{name}: {e}")
    if rest:
        vix = [s for s in rest if _is_vix(s)]
        others = [s for s in rest if not _is_vix(s)]
        if vix:
            for s in vix:
                try:
                    out.append(_vix_quote())
                except Exception:
                    continue
        if others:
            try:
                out.extend(_fetch_yahoo_quotes(others))
                got = {q["symbol"] for q in out}
                missing = [s for s in others if s not in got]
            except Exception:
                missing = others
            for s in missing:
                for name, fn in (
                    ("nasdaq", lambda s=s: _fetch_nasdaq_quote(s)),
                    ("yahoo", lambda s=s: _fetch_yahoo_quote_from_chart(s)),
                    ("stooq", lambda s=s: _fetch_stooq_quote(s)),
                ):
                    started = time.monotonic()
                    try:
                        out.append(fn())
                        _record_provider(name, True, (time.monotonic() - started) * 1000)
                        break
                    except Exception as e:  # noqa: BLE001
                        _record_provider(name, False, (time.monotonic() - started) * 1000, f"{name}: {e}")
    return out


_YAHOO_RANGES = {
    "1D": ("1d", "5m"),
    "5D": ("5d", "15m"),
    "1M": ("1mo", "1d"),
    "3M": ("3mo", "1d"),
    "6M": ("6mo", "1d"),
    "YTD": ("ytd", "1d"),
    "1Y": ("1y", "1d"),
    "5Y": ("5y", "1wk"),
    "MAX": ("max", "1mo"),
}


def _yahoo_range(range_key: str) -> tuple[str, str]:
    return _YAHOO_RANGES.get(range_key, ("6mo", "1d"))


def get_history(symbol: str, range_key: str) -> list[dict]:
    if "/" in symbol:
        return _with_fallback([("binance", lambda: _fetch_binance_history(symbol, range_key))])
    if _is_vix(symbol):
        return _vix_history(range_key)
    if _is_hyperliquid_symbol(symbol):
        providers = [("hyperliquid", lambda: _fetch_hyperliquid_history(symbol, range_key))]
        if not _is_xyz_symbol(symbol):
            providers.append(("binance", lambda: _fetch_binance_history(symbol, range_key)))
        return _with_fallback(providers)
    range_, interval = _yahoo_range(range_key)
    return _with_fallback(
        [
            ("yahoo", lambda: _fetch_yahoo_history(symbol, range_, interval)),
            ("nasdaq", lambda: _fetch_nasdaq_history(symbol, range_key)),
            ("stooq", lambda: _fetch_stooq_history(symbol)),
        ]
    )
