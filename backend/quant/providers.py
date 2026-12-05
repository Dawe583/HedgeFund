"""Keyless venue and provider reads for the quant data plane.

Every function returns normalized rows or raises ProviderError; `quant.ingest`
stamps the time and stores them. No key, no account, no order path: a venue
that will not answer for free is reported as unavailable, never invented.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

import httpx

from app import market
from app.market import ProviderError

BINANCE_FAPI = "https://fapi.binance.com"
BYBIT = "https://api.bybit.com"
DERIBIT = "https://www.deribit.com/api/v2/public"
LLAMA = "https://api.llama.fi"
STABLECOINS = "https://stablecoins.llama.fi"

__all__ = [
    "ProviderError", "binance_derivatives", "bybit_derivatives", "hyperliquid_derivatives",
    "binance_book", "bybit_book", "hyperliquid_book", "deribit_options", "deribit_dvol",
    "defillama_stablecoins", "defillama_chains",
    "parse_option_instrument", "unavailable_features",
]


def _quick_json(url: str, timeout: float = 8.0) -> Any:
    """Venue reads must fail fast: one slow venue cannot hold the whole ingest."""
    try:
        response = httpx.get(url, timeout=timeout, follow_redirects=True,
                             headers={"User-Agent": "AurelioQuant/1.0", "Accept": "application/json"})
    except httpx.HTTPError as exc:
        raise ProviderError(f"bybit: {exc}") from exc
    if response.status_code != 200:
        raise ProviderError(f"http {response.status_code} for {url}")
    return response.json()


def _num(value: Any) -> float | None:
    return market._num(value)


def _today() -> str:
    return dt.datetime.now(dt.UTC).date().isoformat()


def _secs(millis: Any) -> int | None:
    """A venue's millisecond timestamp as seconds, the unit the store uses."""
    value = _num(millis)
    return int(value / 1000) if value else None


def base_symbol(symbol: str) -> str:
    """BTC-USD and btcusdt both name the coin BTC."""
    return symbol.upper().replace("-USD", "").replace("USDT", "")


def desk_symbol(name: str) -> str:
    return f"{base_symbol(name)}-USD"


def _wanted(symbols: list[str] | None) -> set[str] | None:
    return {desk_symbol(s) for s in symbols} if symbols else None


# --- P0: perp funding, open interest, mark and index ------------------------


def binance_derivatives(symbols: list[str]) -> list[dict]:
    """USD-M perpetuals. One premiumIndex and one openInterest call a coin."""
    rows = []
    for symbol in symbols:
        pair = base_symbol(symbol) + "USDT"
        mark = market._http_get_json(f"{BINANCE_FAPI}/fapi/v1/premiumIndex?symbol={pair}")
        oi = market._http_get_json(f"{BINANCE_FAPI}/fapi/v1/openInterest?symbol={pair}")
        rows.append({
            "venue": "binance", "symbol": desk_symbol(pair),
            "funding_rate": _num(mark.get("lastFundingRate")),
            "funding_next": _secs(mark.get("nextFundingTime")),
            "mark_price": _num(mark.get("markPrice")),
            "index_price": _num(mark.get("indexPrice")),
            "open_interest": _num(oi.get("openInterest")),
        })
    return rows


def bybit_derivatives(symbols: list[str]) -> list[dict]:
    """Linear perpetuals, one batched tickers call for the whole board."""
    data = _quick_json(f"{BYBIT}/v5/market/tickers?category=linear")
    wanted = _wanted(symbols)
    rows = []
    for row in (data.get("result") or {}).get("list") or []:
        if not str(row.get("symbol", "")).endswith("USDT"):
            continue
        symbol = desk_symbol(row["symbol"])
        if wanted is not None and symbol not in wanted:
            continue
        rows.append({
            "venue": "bybit", "symbol": symbol,
            "funding_rate": _num(row.get("fundingRate")),
            "funding_next": _secs(row.get("nextFundingTime")),
            "mark_price": _num(row.get("markPrice")),
            "index_price": _num(row.get("indexPrice")),
            "open_interest": _num(row.get("openInterest")),
            "open_interest_value": _num(row.get("openInterestValue")),
            "day_volume": _num(row.get("turnover24h")),
        })
    return rows


def hyperliquid_derivatives(symbols: list[str]) -> list[dict]:
    """The venue the paper desks trade on; one batched metaAndAssetCtxs call."""
    wanted = _wanted(symbols)
    rows = []
    for coin, ctx in market._hyperliquid_contexts().items():
        symbol = desk_symbol(coin)
        if wanted is not None and symbol not in wanted:
            continue
        rows.append({
            "venue": "hyperliquid", "symbol": symbol,
            "funding_rate": _num(ctx.get("funding")),
            "mark_price": _num(ctx.get("markPx")),
            # Hyperliquid's oracle price is its index price.
            "index_price": _num(ctx.get("oraclePx")),
            "oracle_price": _num(ctx.get("oraclePx")),
            "open_interest": _num(ctx.get("openInterest")),
            "day_volume": _num(ctx.get("dayNtlVlm")),
        })
    return rows


# --- P1: order book depth ---------------------------------------------------


def binance_book(symbol: str, limit: int = 20) -> dict:
    return market._fetch_binance_order_book(base_symbol(symbol), limit)


def bybit_book(symbol: str, limit: int = 20) -> dict:
    pair = base_symbol(symbol) + "USDT"
    data = _quick_json(
        f"{BYBIT}/v5/market/orderbook?category=linear&symbol={pair}&limit={limit}"
    )
    result = data.get("result") or {}
    return {"bids": result.get("b") or [], "asks": result.get("a") or []}


def hyperliquid_book(symbol: str, limit: int = 20) -> dict:
    data = market._http_post_json(market._HL_INFO, {"type": "l2Book", "coin": base_symbol(symbol)})
    levels = data.get("levels") or []
    return {
        "bids": levels[0] if len(levels) > 0 else [],
        "asks": levels[1] if len(levels) > 1 else [],
    }


# --- P2: Deribit options book and DVOL --------------------------------------


def parse_option_instrument(name: str) -> dict | None:
    """"BTC-27DEC24-100000-C" -> its expiry, strike and kind. None if it is not one."""
    parts = name.split("-")
    if len(parts) != 4:
        return None
    _, expiry_raw, strike_raw, kind_raw = parts
    try:
        expiry = dt.datetime.strptime(expiry_raw.upper(), "%d%b%y").date().isoformat()
        strike = float(strike_raw)
    except ValueError:
        return None
    kind = {"C": "call", "P": "put"}.get(kind_raw.upper())
    if kind is None:
        return None
    return {"expiry": expiry, "strike": strike, "kind": kind}


def deribit_options(currency: str = "BTC") -> list[dict]:
    """The whole option book's summary. `iv` is Deribit's mark IV, in percent."""
    data = market._http_get_json(
        f"{DERIBIT}/get_book_summary_by_currency?currency={currency.upper()}&kind=option"
    )
    rows = []
    for row in data.get("result") or []:
        parsed = parse_option_instrument(str(row.get("instrument_name") or ""))
        if parsed is None:
            continue
        rows.append({
            "venue": "deribit", "symbol": desk_symbol(currency), **parsed,
            "iv": _num(row.get("mark_iv")),
            "mark_price": _num(row.get("mark_price")),
            "open_interest": _num(row.get("open_interest")),
            "volume": _num(row.get("volume")),
            "underlying": _num(row.get("underlying_price")),
        })
    return rows


def deribit_dvol(currency: str = "BTC") -> dict | None:
    """The latest daily DVOL close, as a macro-style point. None if it has none."""
    end = dt.datetime.now(dt.UTC)
    start = end - dt.timedelta(days=3)
    data = market._http_get_json(
        f"{DERIBIT}/get_volatility_index_data?currency={currency.upper()}"
        f"&start_timestamp={int(start.timestamp() * 1000)}"
        f"&end_timestamp={int(end.timestamp() * 1000)}&resolution=1D"
    )
    rows = (data.get("result") or {}).get("data") or []
    if not rows:
        return None
    close = _num(rows[-1][4])
    if close is None:
        return None
    day = dt.datetime.fromtimestamp(int(rows[-1][0]) / 1000, dt.UTC).date().isoformat()
    return {"series": "DVOL", "ts": day, "value": close, "source": "deribit"}


# --- P3: stablecoin supply, chain TVL ---------------------------------------


def defillama_stablecoins(limit: int = 10) -> list[dict]:
    data = market._http_get_json(f"{STABLECOINS}/stablecoins?includePrices=false")
    today = _today()
    rows = []
    for asset in data.get("peggedAssets") or []:
        circulating = _num((asset.get("circulating") or {}).get("peggedUSD"))
        if circulating is None:
            continue
        rows.append({"metric": "stablecoin_supply", "entity": str(asset.get("symbol") or "?"),
                     "ts": today, "value": circulating, "source": "defillama"})
    rows.sort(key=lambda r: r["value"], reverse=True)
    return rows[:limit]


def defillama_chains(limit: int = 15) -> list[dict]:
    today = _today()
    rows = []
    for chain in market._http_get_json(f"{LLAMA}/v2/chains"):
        tvl = _num(chain.get("tvl"))
        if tvl is None:
            continue
        rows.append({"metric": "chain_tvl", "entity": str(chain.get("name") or "?"),
                     "ts": today, "value": tvl, "source": "defillama"})
    rows.sort(key=lambda r: r["value"], reverse=True)
    return rows[:limit]


# --- feeds that are closed without a key ------------------------------------


def unavailable_features() -> dict[str, dict]:
    """Feature detection without spending a key: these exist but are closed.

    Reported by /api/quant/status so an empty table is read as "not available"
    rather than "nothing happened"."""
    return {
        "liquidations": {
            "available": False,
            "reason": "requires an API key on binance/bybit; hyperliquid publishes "
                      "liquidations only over an authenticated websocket",
        },
        "exchange_netflow": {
            "available": False,
            "reason": "exchange netflow requires a keyed provider (glassnode/cryptoquant); skipped",
        },
        "borrow_rates": {
            "available": False,
            "reason": "defillama yields publishes no borrow apy and aave's public api "
                      "now needs a key; skipped",
        },
    }


# --- HIP-3 xyz perps (the main paper desk's GOLD/NVDA/SP500) -----------------

def _hip3_contexts() -> dict[str, dict]:
    data = market._http_post_json(market._HL_INFO, {"type": "metaAndAssetCtxs", "dex": "xyz"})
    if not isinstance(data, list) or len(data) != 2:
        raise ProviderError("hyperliquid xyz: malformed metaAndAssetCtxs")
    return {row["name"]: ctx for row, ctx in zip(data[0].get("universe", []), data[1])}


def hyperliquid_hip3_derivatives(symbols: list[str]) -> list[dict]:
    wanted = {s for s in symbols if s.startswith("xyz:")}
    rows = []
    for coin, ctx in _hip3_contexts().items():
        if coin not in wanted:
            continue
        rows.append({
            "venue": "hyperliquid", "symbol": coin,
            "funding_rate": _num(ctx.get("funding")),
            "mark_price": _num(ctx.get("markPx")),
            "index_price": _num(ctx.get("oraclePx")),
            "oracle_price": _num(ctx.get("oraclePx")),
            "open_interest": _num(ctx.get("openInterest")),
            "day_volume": _num(ctx.get("dayNtlVlm")),
        })
    return rows


def hyperliquid_hip3_marks(symbols: list[str]) -> list[dict]:
    wanted = {s for s in symbols if s.startswith("xyz:")}
    rows = []
    for coin, ctx in _hip3_contexts().items():
        if coin in wanted and _num(ctx.get("markPx")) is not None:
            rows.append({"symbol": coin, "price": _num(ctx.get("markPx")), "source": "hyperliquid"})
    return rows


def hyperliquid_hip3_bars(symbol: str, range_key: str) -> list[dict]:
    interval = "1h" if range_key in ("1D", "5D", "1M") else "1d"
    days = {"1D": 2, "5D": 7, "1M": 35, "6M": 190, "YTD": 370, "1Y": 370, "5Y": 1900, "MAX": 4000}.get(range_key, 190)
    start = int((dt.datetime.now(dt.UTC) - dt.timedelta(days=days)).timestamp() * 1000)
    data = market._http_post_json(market._HL_INFO, {"type": "candleSnapshot", "req": {
        "coin": symbol, "interval": interval, "startTime": start,
    }})
    if not isinstance(data, list) or not data:
        raise ProviderError(f"hyperliquid xyz returned no candles for {symbol}")
    return [
        {"time": int(row["t"] / 1000), "open": float(row["o"]), "high": float(row["h"]),
         "low": float(row["l"]), "close": float(row["c"]), "volume": float(row.get("v") or 0)}
        for row in data
    ]


def hyperliquid_hip3_book(symbol: str, limit: int = 20) -> dict:
    data = market._http_post_json(market._HL_INFO, {"type": "l2Book", "coin": symbol})
    levels = data.get("levels") or []
    return {"bids": levels[0] if len(levels) > 0 else [],
            "asks": levels[1] if len(levels) > 1 else []}


def hyperliquid_bars(symbol: str, interval: str, days: int) -> list[dict]:
    """Real Hyperliquid candles for a native coin or an xyz HIP-3 symbol."""
    coin = symbol if symbol.startswith("xyz:") else base_symbol(symbol)
    start = int((dt.datetime.now(dt.UTC) - dt.timedelta(days=days)).timestamp() * 1000)
    data = market._http_post_json(market._HL_INFO, {"type": "candleSnapshot", "req": {
        "coin": coin, "interval": interval, "startTime": start,
    }})
    if not isinstance(data, list) or not data:
        raise ProviderError(f"hyperliquid returned no {interval} candles for {coin}")
    return [
        {"time": int(row["t"] / 1000), "open": float(row["o"]), "high": float(row["h"]),
         "low": float(row["l"]), "close": float(row["c"]), "volume": float(row.get("v") or 0)}
        for row in data
    ]


def yahoo_intraday_bars(symbol: str, interval: str = "1m", days: int = 5) -> list[dict]:
    """Yahoo intraday bars for equities/ETFs; no synthetic resampling."""
    range_key = "5d" if interval == "1m" else "1mo"
    return market._fetch_yahoo_history(symbol, range_key, interval)


def hyperliquid_recent_trades(symbol: str, limit: int = 100) -> list[dict]:
    """Public recent trade prints for one Hyperliquid coin."""
    coin = symbol if symbol.startswith("xyz:") else market._crypto_base(symbol)
    data = market._http_post_json(market._HL_INFO, {"type": "recentTrades", "coin": coin})
    rows = []
    for row in (data or [])[:max(1, limit)]:
        try:
            rows.append({"venue": "hyperliquid", "symbol": symbol,
                         "ts": int(row["time"]) // 1000, "tid": str(row["tid"]),
                         "price": float(row["px"]), "size": float(row["sz"]),
                         "side": "buy" if row["side"] == "B" else "sell",
                         "source": "hyperliquid"})
        except (KeyError, TypeError, ValueError):
            continue
    return rows
