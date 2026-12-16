"""Pydantic wire shapes for the /api/market desk endpoints.

Mirrors OpenTerminal's market router payloads so the ported frontend widgets
read the same JSON. Camel-cased on the wire like the rest of the desk API.
"""

# Portions ported from OpenTerminal (https://github.com/ErTasselli/OpenTerminal), MIT — see THIRD_PARTY/README.md.

from __future__ import annotations

import datetime as dt

from pydantic import BaseModel, ConfigDict, Field


def _camel(s: str) -> str:
    head, *rest = s.split("_")
    return head + "".join(w.title() for w in rest)


MARKET_OUT = ConfigDict(alias_generator=_camel, populate_by_name=True)


class MarketQuote(BaseModel):
    model_config = MARKET_OUT

    symbol: str
    name: str | None = None
    price: float | None = None
    change: float | None = None
    change_percent: float | None = None
    open: float | None = None
    high: float | None = None
    low: float | None = None
    previous_close: float | None = None
    bid: float | None = None
    ask: float | None = None
    volume: float | None = None
    avg_volume: float | None = None
    market_cap: float | None = None
    pe: float | None = None
    eps: float | None = None
    dividend_yield: float | None = None
    week52_high: float | None = None
    week52_low: float | None = None
    beta: float | None = None
    shares_outstanding: float | None = None
    currency: str | None = None
    exchange: str | None = None
    market_state: str | None = None
    time: float | None = None
    source: str = ""


class MarketCandle(BaseModel):
    model_config = MARKET_OUT

    time: int
    open: float
    high: float
    low: float
    close: float
    volume: float = 0


class SearchResult(BaseModel):
    model_config = MARKET_OUT

    symbol: str
    name: str | None = None
    exchange: str = ""
    type: str = ""


class NewsItem(BaseModel):
    model_config = MARKET_OUT

    title: str
    link: str
    publisher: str | None = None
    published_at: str | None = None
    symbol: str | None = None


class EconEvent(BaseModel):
    model_config = MARKET_OUT

    title: str
    country: str
    date: str
    impact: str = "Low"
    forecast: str | None = None
    previous: str | None = None
    actual: str | None = None


class OptionRow(BaseModel):
    model_config = MARKET_OUT

    strike: float | None = None
    last_price: float | None = None
    bid: float | None = None
    ask: float | None = None
    change: float | None = None
    percent_change: float | None = None
    volume: float | None = None
    open_interest: float | None = None
    implied_volatility: float | None = None
    in_the_money: bool = False


class OptionChain(BaseModel):
    model_config = MARKET_OUT

    symbol: str
    underlying_price: float | None = None
    expiration_dates: list = []
    selected_date: int | str | None = None
    calls: list[OptionRow] = []
    puts: list[OptionRow] = []


class CryptoRow(BaseModel):
    model_config = MARKET_OUT

    id: str | None = None
    symbol: str
    name: str
    price: float | None = None
    change_percent24h: float | None = None
    market_cap: float | None = None
    volume24h: float | None = None
    rank: int | None = None
    sparkline: list[float] = []


class CryptoGlobal(BaseModel):
    model_config = MARKET_OUT

    total_market_cap: float = 0
    btc_dominance: float = 0
    eth_dominance: float = 0


class OrderBook(BaseModel):
    model_config = MARKET_OUT

    bids: list[list] = []
    asks: list[list] = []


class YieldPoint(BaseModel):
    model_config = MARKET_OUT

    tenor: str
    value: float | None = None


class MacroIndex(BaseModel):
    model_config = MARKET_OUT

    symbol: str
    label: str
    price: float | None = None
    change_percent: float | None = None


class MacroBoard(BaseModel):
    model_config = MARKET_OUT

    yields: list[YieldPoint] = []
    vix: float | None = None
    indexes: list[MacroIndex] = []
    policy_rate: float | None = None
    inflation: float | None = None


class MarketRow(BaseModel):
    model_config = MARKET_OUT

    symbol: str
    name: str
    price: float | None = None
    change_percent: float | None = None
    market_cap: float | None = None
    sector: str = "Other"
    volume: float | None = None
    exchange: str = ""
    terminal_instrument_id: str | None = None
    country: str | None = None
    currency: str | None = None


class SectorAverage(BaseModel):
    model_config = MARKET_OUT

    sector: str
    avg_change_percent: float


class Recap(BaseModel):
    model_config = MARKET_OUT

    summary: str
    updated_at: str
    indexes: list[MacroIndex] = []
    vix: float | None = None
    gainers: list[MarketRow] = []
    losers: list[MarketRow] = []
    sectors: list[SectorAverage] = []
    news: list[NewsItem] = []


class EarningsInfo(BaseModel):
    model_config = MARKET_OUT

    symbol: str
    next_earnings_date: int | None = None
    last_earnings_date: int | None = None
    eps_forecast: float | None = None
    eps_actual: float | None = None


class EarningsSurprise(BaseModel):
    model_config = MARKET_OUT

    fiscal_qtr_end: str = ""
    date_reported: int
    eps: float | None = None
    consensus_forecast: float | None = None
    surprise_percent: float | None = None
    day_after_change_percent: float | None = None


class ShortVolume(BaseModel):
    model_config = MARKET_OUT

    date: str
    short_volume: int
    short_exempt_volume: int
    total_volume: int
    short_volume_percent: float | None = None


class InsiderTransaction(BaseModel):
    model_config = MARKET_OUT

    filing_date: str
    transaction_date: str
    owner_name: str | None = None
    owner_title: str | None = None
    is_director: bool = False
    is_officer: bool = False
    is_ten_percent_owner: bool = False
    transaction_code: str | None = None
    acquired_disposed: str | None = None
    shares: float | None = None
    price_per_share: float | None = None
    value: float | None = None
    shares_owned_after: float | None = None


class ProviderStat(BaseModel):
    """One source in a fallback chain: how often it answered, how fast, and
    what it last said when it did not."""

    model_config = MARKET_OUT

    name: str
    state: str = "unknown"
    ok: int = 0
    fail: int = 0
    last_latency_ms: float | None = None
    last_error: str | None = None
    last_error_at: str | None = None


class MarketStatus(BaseModel):
    model_config = MARKET_OUT

    providers: list[ProviderStat] = []
    cache_size: int = 0
    cache_cap: int = 0
