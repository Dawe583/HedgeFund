"""Free quant-data plane for the traditional-asset engine.

The design is point-in-time first: every external observation carries both
its nominal timestamp and the time the strategy may use it. FRED daily data
is conservatively usable 36h after the observation date; venue telemetry is
usable at its observed instant. Missing series stay missing — never zero.
"""

from __future__ import annotations

import csv
import datetime as dt
import email.utils
import re
import xml.etree.ElementTree as ET
from io import StringIO

import httpx
import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from trading.models import QuantSeriesPoint

FRED_BASE = "https://fred.stlouisfed.org/graph/fredgraph.csv"
NEWS_MAX_AGE = pd.Timedelta(hours=24)

# Free FRED series covering rates, real rates, inflation expectations, money
# market liquidity, credit, broad dollar, growth/inflation and labour macro.
FRED_SERIES: dict[str, dict[str, object]] = {
    "macro.rate.3m": {"fred": "DGS3MO", "unit": "pct"},
    "macro.rate.2y": {"fred": "DGS2", "unit": "pct"},
    "macro.rate.10y": {"fred": "DGS10", "unit": "pct"},
    "macro.rate.30y": {"fred": "DGS30", "unit": "pct"},
    "macro.real.10y": {"fred": "DFII10", "unit": "pct"},
    "macro.inflation.breakeven10y": {"fred": "T10YIE", "unit": "pct"},
    "macro.money.sofr": {"fred": "SOFR", "unit": "pct", "lag_hours": 48},
    "macro.money.rrp": {"fred": "RRPONTSYD", "unit": "usd_bn", "lag_hours": 48},
    "macro.credit.hy_oas": {"fred": "BAMLH0A0HYM2", "unit": "pct", "lag_hours": 48},
    "macro.credit.ig_oas": {"fred": "BAMLC0A0CM", "unit": "pct", "lag_hours": 48},
    "macro.financial_conditions": {"fred": "NFCI", "unit": "index", "lag_hours": 240},
    "macro.dollar.broad": {"fred": "DTWEXBGS", "unit": "index", "lag_hours": 192},
    "macro.growth.industrial_production": {"fred": "INDPRO", "unit": "index", "lag_hours": 1080},
    "macro.inflation.cpi": {"fred": "CPIAUCSL", "unit": "index", "lag_hours": 1080},
    "macro.inflation.pce": {"fred": "PCEPI", "unit": "index", "lag_hours": 1080},
    "macro.labour.unemployment": {"fred": "UNRATE", "unit": "pct", "lag_hours": 960},
    "macro.labour.payrolls": {"fred": "PAYEMS", "unit": "thousands", "lag_hours": 960},
    "volatility.vix": {"fred": "VIXCLS", "unit": "index"},
    "volatility.vxn": {"fred": "VXNCLS", "unit": "index"},
}

MACRO_COLUMNS = {
    "macro.rate.2y": "macro_rate_2y",
    "macro.rate.10y": "macro_rate_10y",
    "macro.real.10y": "macro_real_10y",
    "macro.inflation.breakeven10y": "macro_breakeven_10y",
    "macro.money.sofr": "macro_sofr",
    "macro.money.rrp": "macro_rrp",
    "macro.credit.hy_oas": "macro_hy_oas",
    "macro.credit.ig_oas": "macro_ig_oas",
    "macro.financial_conditions": "macro_nfci",
    "macro.dollar.broad": "macro_dollar",
    "volatility.vix": "vol_vix",
    "volatility.vxn": "vol_vxn",
}


COT_MARKETS = {
    "gold": {"file": "f_disagg.txt", "match": "GOLD - COMMODITY EXCHANGE INC.", "long_idx": 13, "short_idx": 14},
    "silver": {"file": "f_disagg.txt", "match": "SILVER - COMMODITY EXCHANGE INC.", "long_idx": 13, "short_idx": 14},
    "nasdaq": {"file": "FinFutWk.txt", "match": "NASDAQ MINI - CHICAGO MERCANTILE EXCHANGE", "long_idx": 12, "short_idx": 13},
}
COT_BASE = "https://www.cftc.gov/dea/newcot/"

NEWS_QUERIES = {
    "gold": "gold price OR bullion",
    "silver": "silver price OR bullion",
    "nasdaq": "Nasdaq 100 OR Nasdaq futures",
}
POSITIVE_WORDS = {"surge", "rally", "rises", "rise", "higher", "gain", "gains", "bullish", "record", "jump", "jumps", "beats", "strong"}
NEGATIVE_WORDS = {"fall", "falls", "fell", "drop", "drops", "lower", "selloff", "bearish", "slump", "plunge", "misses", "weak", "fear"}

ASSET_COT = {"xyz:GOLD": "gold", "xyz:SILVER": "silver", "xyz:XYZ100": "nasdaq"}

VENUE_CONTEXT_COLUMNS = {
    "funding": "venue_funding",
    "open_interest": "venue_open_interest",
    "premium": "venue_premium",
    "day_notional_volume": "venue_day_notional_volume",
    "oracle_price": "venue_oracle_price",
}


def upsert_series_points(session: Session, rows: list[dict]) -> int:
    """Insert series points idempotently by (series_key, ts)."""
    if not rows:
        return 0
    inserted = 0
    for row in rows:
        exists = session.scalar(
            select(QuantSeriesPoint.id).where(
                QuantSeriesPoint.series_key == row["series_key"],
                QuantSeriesPoint.ts == row["ts"],
            )
        )
        if exists is not None:
            continue
        session.add(QuantSeriesPoint(**row))
        inserted += 1
    session.commit()
    return inserted


async def fetch_fred_series(series_id: str, start: dt.date, end: dt.date | None = None) -> pd.DataFrame:
    params = {"id": series_id, "cosd": start.isoformat()}
    if end is not None:
        params["coed"] = end.isoformat()
    async with httpx.AsyncClient(timeout=30, follow_redirects=True) as client:
        response = await client.get(FRED_BASE, params=params)
        response.raise_for_status()
    frame = pd.read_csv(StringIO(response.text), na_values=".")
    frame.columns = ["ts", "value"]
    frame["ts"] = pd.to_datetime(frame["ts"], utc=True)
    return frame.dropna()


def fred_rows(series_key: str, frame: pd.DataFrame, *, lag_hours: int | None = None) -> list[dict]:
    meta = FRED_SERIES[series_key]
    lag = pd.Timedelta(hours=lag_hours if lag_hours is not None else int(meta.get("lag_hours", 36)))
    return [
        {
            "series_key": series_key,
            "ts": row.ts.to_pydatetime().replace(tzinfo=None),
            "available_time": (row.ts + lag).to_pydatetime().replace(tzinfo=None),
            "value": float(row.value),
            "source": f"fred:{meta['fred']}",
            "unit": meta["unit"],
        }
        for row in frame.itertuples()
    ]


def _headline_sentiment(title: str) -> float:
    words = set(re.findall(r"[a-z]+", title.lower()))
    pos = len(words & POSITIVE_WORDS)
    neg = len(words & NEGATIVE_WORDS)
    if pos == neg:
        return 0.0
    return (pos - neg) / max(pos + neg, 1)


async def fetch_news_attention() -> list[dict]:
    """Free keyless Google News RSS attention/NLP snapshot.

    This is an attention measure, not a licensed news archive: only currently
    exposed RSS headlines are available, so history accumulates forward.
    """
    rows: list[dict] = []
    now = dt.datetime.now(dt.UTC)
    cutoff = now - dt.timedelta(hours=24)
    async with httpx.AsyncClient(timeout=25, follow_redirects=True, headers={"user-agent": "Mozilla/5.0"}) as client:
        for asset, query in NEWS_QUERIES.items():
            response = await client.get(
                "https://news.google.com/rss/search",
                params={"q": query, "hl": "en-US", "gl": "US", "ceid": "US:en"},
            )
            response.raise_for_status()
            root = ET.fromstring(response.content)
            recent = []
            for item in root.findall(".//item"):
                published = email.utils.parsedate_to_datetime(item.findtext("pubDate") or "")
                if published.tzinfo is None:
                    published = published.replace(tzinfo=dt.UTC)
                if published >= cutoff:
                    recent.append(item)
            sentiments = [_headline_sentiment(item.findtext("title") or "") for item in recent]
            stamp = now.replace(tzinfo=None)
            for metric, value, unit in (
                ("attention_24h", float(len(recent)), "articles"),
                ("sentiment", float(sum(sentiments) / len(sentiments)) if sentiments else 0.0, "lexicon_score"),
            ):
                rows.append({
                    "series_key": f"news.{asset}.{metric}",
                    "ts": stamp,
                    "available_time": stamp,
                    "value": value,
                    "source": "google_news_rss",
                    "unit": unit,
                })
    return rows


async def fetch_cot_positioning() -> list[dict]:
    """Current weekly CFTC COT positioning, keyless public CSV.

    The report is published weekly for Tuesday positions. We conservatively
    make it available Friday evening UTC, three days after its nominal Tuesday
    date plus a publication-margin buffer; the exact publication hour is not
    represented in the text file.
    """
    rows: list[dict] = []
    async with httpx.AsyncClient(timeout=30, follow_redirects=True, headers={"user-agent": "Mozilla/5.0"}) as client:
        files = {spec["file"]: None for spec in COT_MARKETS.values()}
        for filename in files:
            response = await client.get(COT_BASE + filename)
            response.raise_for_status()
            files[filename] = response.text
    for asset, spec in COT_MARKETS.items():
        for line in csv.reader(StringIO(files[spec["file"]])):
            if not line or line[0].strip() != spec["match"]:
                continue
            report_date = pd.Timestamp(line[2], tz="UTC")
            open_interest = float(line[7])
            net = (float(line[spec["long_idx"]]) - float(line[spec["short_idx"]])) / max(open_interest, 1.0)
            stamp = report_date.to_pydatetime().replace(tzinfo=None)
            rows.append({
                "series_key": f"cot.{asset}.spec_net_oi",
                "ts": stamp,
                "available_time": (report_date + pd.Timedelta(days=3, hours=22)).to_pydatetime().replace(tzinfo=None),
                "value": net,
                "source": f"cftc:{spec['file']}:{spec['match']}",
                "unit": "net_positions_per_oi",
            })
            rows.append({
                "series_key": f"cot.{asset}.open_interest",
                "ts": stamp,
                "available_time": (report_date + pd.Timedelta(days=3, hours=22)).to_pydatetime().replace(tzinfo=None),
                "value": open_interest,
                "source": f"cftc:{spec['file']}:{spec['match']}",
                "unit": "contracts",
            })
            break
    return rows


def load_series_frame(session: Session, series_key: str) -> pd.DataFrame:
    rows = session.execute(
        select(QuantSeriesPoint)
        .where(QuantSeriesPoint.series_key == series_key)
        .order_by(QuantSeriesPoint.available_time)
    ).scalars().all()
    if not rows:
        return pd.DataFrame(columns=["available_time", "value"])
    return pd.DataFrame(
        {
            "available_time": pd.to_datetime([r.available_time for r in rows], utc=True),
            "value": [r.value for r in rows],
        }
    )


def _merge_asof(frame: pd.DataFrame, series: pd.DataFrame, column: str, *, max_age=None) -> pd.DataFrame:
    if series.empty:
        frame[column] = pd.NA
        return frame
    # Merge chronologically, then restore row positions (timestamps may repeat).
    left = pd.DataFrame({"open_time": frame.index, "_row": range(len(frame))}).sort_values("open_time")
    merged = pd.merge_asof(
        left,
        series.sort_values("available_time"),
        left_on="open_time",
        right_on="available_time",
        direction="backward",
        tolerance=max_age,
    )
    frame[column] = merged.sort_values("_row")["value"].to_numpy()
    return frame


def attach_quant_context(frame: pd.DataFrame, session: Session, symbol: str) -> pd.DataFrame:
    """Attach causally available macro and venue series to an hourly frame."""
    if frame.empty:
        return frame
    out = frame.copy()
    out.index = pd.to_datetime(out.index, utc=True)
    if out.index.name is None:
        out.index.name = "open_time"
    for key, column in MACRO_COLUMNS.items():
        out = _merge_asof(out, load_series_frame(session, key), column)
    for field, column in VENUE_CONTEXT_COLUMNS.items():
        key = f"venue.hyperliquid.{symbol}.{field}"
        out = _merge_asof(out, load_series_frame(session, key), column)
    cot_asset = ASSET_COT.get(symbol)
    if cot_asset:
        for metric in ("spec_net_oi", "open_interest"):
            key = f"cot.{cot_asset}.{metric}"
            out = _merge_asof(out, load_series_frame(session, key), f"cot_{metric}")
        for metric in ("attention_24h", "sentiment"):
            key = f"news.{cot_asset}.{metric}"
            out = _merge_asof(out, load_series_frame(session, key), f"news_{metric}", max_age=NEWS_MAX_AGE)
    upper = symbol.upper()
    if any(x in upper for x in ("GOLD", "SILVER")):
        asset_class = "precious_metal"
    elif "XYZ100" in upper or "NASDAQ" in upper or "NDX" in upper:
        asset_class = "equity_index"
    elif upper.endswith("USDT") or upper.endswith("USD") or ":" in upper:
        asset_class = "crypto"
    else:
        asset_class = ""
    out["asset_class"] = asset_class
    out.attrs.update(frame.attrs)
    return out


async def fetch_funding_history(symbol: str, days: int) -> list[dict]:
    """Historical hourly HIP-3 funding rows, paginated rather than truncated."""
    end = dt.datetime.now(dt.UTC)
    start = end - dt.timedelta(days=days)
    end_ms = int(end.timestamp() * 1000)
    cursor_ms = int(start.timestamp() * 1000)
    rows = []
    async with httpx.AsyncClient(timeout=30) as client:
        while cursor_ms < end_ms:
            response = await client.post(
                "https://api.hyperliquid.xyz/info",
                json={
                    "type": "fundingHistory",
                    "coin": symbol,
                    "startTime": cursor_ms,
                    "endTime": end_ms,
                },
            )
            response.raise_for_status()
            page = response.json()
            if not isinstance(page, list):
                raise ValueError(f"unexpected Hyperliquid funding response for {symbol}")
            for item in page:
                if item.get("coin") == symbol:
                    rows.append(item)
            if len(page) < 500:
                break
            next_cursor = max(int(item["time"]) for item in page) + 1
            if next_cursor <= cursor_ms:
                raise ValueError(f"Hyperliquid funding pagination did not advance for {symbol}")
            cursor_ms = next_cursor
    dedup = {int(item["time"]): item for item in rows}
    return [dedup[key] for key in sorted(dedup)]


async def fetch_funding_history_rows(symbol: str, days: int) -> list[dict]:
    """Funding/premium as point-in-time quant series rows."""
    rows = []
    for item in await fetch_funding_history(symbol, days):
        stamp = dt.datetime.fromtimestamp(int(item["time"]) / 1000, dt.UTC).replace(tzinfo=None)
        for field, source in (("funding", "fundingRate"), ("premium", "premium")):
            if item.get(source) is None:
                continue
            rows.append({
                "series_key": f"venue.hyperliquid.{symbol}.{field}",
                "ts": stamp,
                "available_time": stamp + dt.timedelta(minutes=1),
                "value": float(item[source]),
                "source": "hyperliquid:fundingHistory",
                "unit": "native",
            })
    return rows


def hyperliquid_funding_event_rows(funding_rows: list[dict], candles: list[dict]) -> list[dict]:
    """Convert venue funding history to kernel settlement events.

    Hyperliquid does not expose the historical oracle mark in fundingHistory.
    As in the live desk, the 1h trade-candle open at the settlement hour is
    the documented mark approximation; coverage remains explicit downstream.
    """
    hour_ms = 3_600_000
    marks = {}
    for row in candles:
        opened = row["open_time"]
        if opened.tzinfo is None:
            opened = opened.replace(tzinfo=dt.UTC)
        marks[int(opened.timestamp() * 1000) // hour_ms] = float(row["open"])
    out = []
    for row in funding_rows:
        if not row["series_key"].endswith(".funding"):
            continue
        stamp = row["ts"]
        stamp = stamp.replace(tzinfo=dt.UTC) if stamp.tzinfo is None else stamp.astimezone(dt.UTC)
        mark = marks.get(int(stamp.timestamp() * 1000) // hour_ms)
        if mark is None or mark <= 0:
            continue
        out.append({"funding_time": row["ts"], "rate": float(row["value"]), "mark_price": mark})
    return out


def venue_context_rows(symbol: str, context: dict, observed_at: dt.datetime) -> list[dict]:
    """Normalize one metaAndAssetCtxs context into appendable points."""
    mapping = {
        "funding": "funding",
        "openInterest": "open_interest",
        "premium": "premium",
        "dayNtlVlm": "day_notional_volume",
        "oraclePx": "oracle_price",
    }
    rows = []
    stamp = observed_at.replace(tzinfo=None)
    for source_field, field in mapping.items():
        raw = context.get(source_field)
        if raw is None:
            continue
        rows.append(
            {
                "series_key": f"venue.hyperliquid.{symbol}.{field}",
                "ts": stamp,
                "available_time": stamp,
                "value": float(raw),
                "source": "hyperliquid:metaAndAssetCtxs",
                "unit": "native",
            }
        )
    return rows


def series_value_at(session: Session, series_key: str, ts: pd.Timestamp) -> float | None:
    """Latest point whose availability time is not after `ts`."""
    naive = ts.tz_convert(None).to_pydatetime() if ts.tzinfo is not None else ts.to_pydatetime()
    row = session.execute(
        select(QuantSeriesPoint.value)
        .where(QuantSeriesPoint.series_key == series_key, QuantSeriesPoint.available_time <= naive)
        .order_by(QuantSeriesPoint.available_time.desc())
        .limit(1)
    ).first()
    return None if row is None else float(row[0])


def make_quant_enrichment(symbol: str, research_db: str):
    """Live-desk enrichment callback backed by the research quant-data plane.

    Series are cached for fifteen minutes so seeding 1,500 warm-up bars does
    not mean tens of thousands of SQL round-trips. Every lookup remains
    point-in-time (`available_time <= bar_open`).
    """
    import time

    import numpy as np

    from trading.models import OrderFlowBar, make_engine, make_session_factory

    engine = make_engine(research_db)
    session_factory = make_session_factory(engine)
    cot_asset = ASSET_COT.get(symbol)
    keys = dict(MACRO_COLUMNS)
    keys.update({f"venue.hyperliquid.{symbol}.{field}": column for field, column in VENUE_CONTEXT_COLUMNS.items()})
    if cot_asset:
        keys.update({
            f"cot.{cot_asset}.spec_net_oi": "cot_spec_net_oi",
            f"cot.{cot_asset}.open_interest": "cot_open_interest",
            f"news.{cot_asset}.attention_24h": "news_attention_24h",
            f"news.{cot_asset}.sentiment": "news_sentiment",
        })
    cache = {"loaded": 0.0, "series": {}, "flow": {}}
    asset_class = "precious_metal" if any(x in symbol.upper() for x in ("GOLD", "SILVER")) else "equity_index"

    def refresh() -> None:
        now = time.monotonic()
        if now - cache["loaded"] < 900 and cache["series"]:
            return
        session = session_factory()
        series = {}
        flow_map = {}
        try:
            for key in keys:
                frame = load_series_frame(session, key)
                if frame.empty:
                    series[key] = (np.array([], dtype="datetime64[ns]"), np.array([]))
                else:
                    frame = frame.sort_values("available_time")
                    series[key] = (
                        frame["available_time"].dt.tz_convert(None).to_numpy(dtype="datetime64[ns]"),
                        frame["value"].to_numpy(dtype=float),
                    )
            rows = session.execute(
                select(OrderFlowBar).where(
                    OrderFlowBar.symbol == symbol,
                    OrderFlowBar.timeframe == "1h",
                    OrderFlowBar.venue == "hyperliquid",
                )
            ).scalars().all()
            for row in rows:
                flow_map[row.open_time] = {
                    column: getattr(row, column)
                    for column in (
                        "trade_count", "buy_volume", "sell_volume", "signed_volume", "book_imbalance",
                        "book_spread_bps", "book_micro_skew_bps", "book_bid_depth", "book_ask_depth", "book_samples",
                    )
                    if getattr(row, column) is not None
                }
        finally:
            session.close()
        cache["series"] = series
        cache["flow"] = flow_map
        cache["loaded"] = now

    def enrich(ts: pd.Timestamp) -> dict:
        refresh()
        out = {"asset_class": asset_class}
        naive = ts.tz_convert(None) if ts.tzinfo is not None else ts
        key64 = np.datetime64(naive.to_datetime64())
        for key, column in keys.items():
            times, values = cache["series"].get(key, (np.array([]), np.array([])))
            if len(times) == 0:
                continue
            pos = int(np.searchsorted(times, key64, side="right") - 1)
            if pos >= 0:
                if key.startswith("news.") and key64 - times[pos] > NEWS_MAX_AGE.to_timedelta64():
                    continue
                out[column] = float(values[pos])
        out.update(cache["flow"].get(naive.to_pydatetime(), {}))
        return out

    return enrich
