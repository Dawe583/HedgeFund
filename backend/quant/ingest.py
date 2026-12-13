"""Quant ingest: bars, funding, marks, macro and features from keyless providers.

Run from `backend/`: `python -m quant.ingest --once` or `--interval 300`.
It is read-only toward the trading desk; the only writes are to quant_data.db.
Every feed is tried on its own: one provider that will not answer leaves its
table short, never the whole cycle.
"""

from __future__ import annotations

import argparse
import datetime as dt
import logging
import math
import os
import time
from concurrent.futures import ThreadPoolExecutor, wait
from pathlib import Path
from typing import Any, Callable

from app import market
from quant import cross_section, features, providers, store, universe

log = logging.getLogger("quant.ingest")

UNIVERSE = [s.strip() for s in os.getenv(
    "QUANT_UNIVERSE", "BTC-USD,ETH-USD,SOL-USD,NVDA,MSFT,AAPL,SPY,GLD,xyz:GOLD,xyz:NVDA,xyz:SP500,xyz:SILVER,xyz:XYZ100"
).split(",") if s.strip()]
MACRO = ["DGS10", "DGS2", "VIXCLS", "CPIAUCSL"]
MACRO_YAHOO = {"^VIX": "VIX", "^TNX": "US10Y", "EURUSD=X": "EURUSD"}
CRYPTO = [s for s in UNIVERSE if s.upper().endswith("-USD")]
XYZ = [s for s in UNIVERSE if s.startswith("xyz:")]
TRADED = [s for s in UNIVERSE if s.upper().endswith("-USD") or s.startswith("xyz:")]
EQUITY = [s for s in UNIVERSE if not s.upper().endswith("-USD") and not s.startswith("xyz:")]
# Deribit quotes options and DVOL per underlying currency.
OPTION_CURRENCIES = [s.replace("-USD", "") for s in CRYPTO] or ["BTC"]
ORDERBOOK_LEVELS = 20
FILING_LIMIT = 5


def _now() -> str:
    return dt.datetime.now(dt.UTC).isoformat()


def _stamp(value: Any) -> int | None:
    return int(value) if isinstance(value, (int, float)) else None


def _bars(symbol: str, range_key: str) -> list[dict[str, Any]]:
    crypto = symbol.upper().endswith("-USD")
    hip3 = symbol.startswith("xyz:")
    timeframe = "1h" if (crypto or hip3) and range_key == "1M" else "1d"
    venue = "hyperliquid" if crypto or hip3 else "yahoo"
    history = (providers.hyperliquid_hip3_bars(symbol, range_key)
               if hip3 else market.get_history(symbol, range_key))
    out = []
    for row in history:
        ts = _stamp(row.get("time"))
        if ts is None:
            continue
        out.append({
            "venue": venue, "symbol": symbol, "timeframe": timeframe, "ts": ts,
            "open": float(row["open"]), "high": float(row["high"]),
            "low": float(row["low"]), "close": float(row["close"]),
            "volume": float(row.get("volume") or 0), "trades": row.get("trades"),
            "source": "market", "ingested_at": _now(),
        })
    return out


def ingest_instruments(path: Path | str | None = None) -> int:
    now = _now()
    try:
        discovered = universe.discover()
    except Exception as exc:  # noqa: BLE001 — the fixed core still boots
        log.warning("universe discovery: %s", exc)
        discovered = []
    rows = []
    for item in discovered:
        symbol = item["symbol"]
        rows.append({
            "venue": item["venue"], "symbol": symbol,
            "asset_class": item["asset_class"],
            "base": symbol.replace("-USD", ""), "quote": "USD", "updated_at": now,
        })
    seen = {row["symbol"] for row in rows}
    for symbol in UNIVERSE:
        if symbol in seen:
            continue
        crypto = symbol.upper().endswith("-USD")
        hip3 = symbol.startswith("xyz:")
        rows.append({
            "venue": "hyperliquid" if crypto or hip3 else "yahoo", "symbol": symbol,
            "asset_class": "crypto" if crypto else "perp" if hip3 else "equity",
            "base": symbol.replace("-USD", ""), "quote": "USD", "updated_at": now,
        })
    return store.upsert_instruments(rows, path)


def ingest_bars(path: Path | str | None = None) -> int:
    rows = []
    targets = list(UNIVERSE)
    if os.getenv("QUANT_DYNAMIC_BARS") == "1":
        try:
            extra = [row["symbol"] for row in universe.discover()[:int(os.getenv("QUANT_BAR_UNIVERSE", "12"))]]
            targets += [symbol for symbol in extra if symbol not in targets]
        except Exception as exc:  # noqa: BLE001 — fixed universe still works
            log.warning("dynamic bars: %s", exc)
    for symbol in targets:
        # Crypto gets the 1h month and the 1d year; an equity's 1M is the same
        # daily series as its 1Y, so one call is enough and one less timeout.
        ranges = ("1M", "1Y") if symbol.upper().endswith("-USD") or symbol.startswith("xyz:") else ("1Y",)
        for range_key in ranges:
            try:
                rows.extend(_bars(symbol, range_key))
            except Exception as exc:  # noqa: BLE001 — one symbol must not stop the run
                log.warning("bars %s/%s: %s", symbol, range_key, exc)
    return store.upsert_bars(rows, path)


def ingest_funding(path: Path | str | None = None) -> int:
    now = int(dt.datetime.now(dt.UTC).timestamp())
    rows = []
    for row in market.get_funding():
        raw = str(row["symbol"])
        rows.append({
            "venue": "hyperliquid", "symbol": raw if raw.startswith("xyz:") else providers.desk_symbol(raw),
            "ts": now, "rate": row.get("funding"), "mark_price": row.get("markPrice"),
            "oracle_price": row.get("oraclePrice"), "open_interest": row.get("openInterest"),
            "day_volume": row.get("dayVolume"), "premium": row.get("premium"),
            "source": "hyperliquid",
        })
    for row in providers.hyperliquid_hip3_derivatives(XYZ):
        rows.append({
            "venue": "hyperliquid", "symbol": row["symbol"], "ts": now,
            "rate": row.get("funding_rate"), "mark_price": row.get("mark_price"),
            "oracle_price": row.get("oracle_price"), "open_interest": row.get("open_interest"),
            "day_volume": row.get("day_volume"), "premium": None, "source": "hyperliquid",
        })
    return store.upsert_funding(rows, path)


def ingest_marks(path: Path | str | None = None) -> int:
    now = int(dt.datetime.now(dt.UTC).timestamp())
    rows = []
    native = [s for s in UNIVERSE if not s.startswith("xyz:")]
    for row in market.get_quotes(native):
        price = row.get("price")
        if price is None:
            continue
        rows.append({
            "venue": "hyperliquid" if str(row.get("symbol", "")).upper().endswith("-USD") else "yahoo",
            "symbol": str(row["symbol"]), "ts": now, "price": float(price),
            "source": str(row.get("source") or "market"),
        })
    for row in providers.hyperliquid_hip3_marks(XYZ):
        rows.append({"venue": "hyperliquid", "symbol": row["symbol"], "ts": now,
                     "price": float(row["price"]), "source": row["source"]})
    return store.upsert_marks(rows, path)


def ingest_macro(path: Path | str | None = None) -> int:
    rows = []
    calls = {series: (lambda s=series: market.fred_latest(s)) for series in MACRO}
    calls["EURUSD"] = lambda: market.ecb_latest("EXR", "D.USD.EUR.SP00.A")
    # One dead macro endpoint must not hold the whole ingest cycle for minutes.
    pool = ThreadPoolExecutor(max_workers=len(calls))
    futures = {pool.submit(fn): name for name, fn in calls.items()}
    done, _ = wait(futures, timeout=8)
    for future in done:
        name = futures[future]
        try:
            point = future.result()
        except Exception as exc:  # noqa: BLE001
            log.warning("macro %s: %s", name, exc)
            continue
        if point:
            rows.append({"series": name, "ts": point["date"], "value": point["value"],
                         "source": "ecb" if name == "EURUSD" else "fred"})
    pool.shutdown(wait=False, cancel_futures=True)
    # FRED can be unreachable from a residential Pi. Yahoo is a second,
    # independent read for the same macro facts; a missing series stays missing.
    for symbol, series in MACRO_YAHOO.items():
        try:
            history = market.get_history(symbol, "1M")
            if history:
                rows.append({"series": series, "ts": dt.datetime.fromtimestamp(
                    int(history[-1]["time"]), dt.UTC).date().isoformat(),
                    "value": float(history[-1]["close"]), "source": "yahoo"})
        except Exception as exc:  # noqa: BLE001
            log.warning("macro yahoo %s: %s", symbol, exc)
    return store.upsert_macro(rows, path)


# --- P0-P4 feeds ------------------------------------------------------------
#
# Each takes `fetch`, a name -> callable map that replaces the keyless feeds
# wholesale. Production passes nothing; a test passes its own map, so a run
# offline says exactly what a run online says.


def ingest_derivatives(fetch: dict[str, Callable[[list[str]], list[dict]]] | None = None,
                       path: Path | str | None = None) -> int:
    """Funding, open interest, mark and index per venue; basis is mark - index,
    and basis_pct that gap as a percent of the index."""
    feeds = fetch if fetch is not None else {
        "binance": providers.binance_derivatives,
        "bybit": providers.bybit_derivatives,
        "hyperliquid": providers.hyperliquid_derivatives,
    }
    now = int(dt.datetime.now(dt.UTC).timestamp())
    rows = []
    for name, fn in feeds.items():
        try:
            got = fn(CRYPTO)
        except Exception as exc:  # noqa: BLE001 — one venue must not stop the others
            log.warning("derivatives %s: %s", name, exc)
            continue
        for row in got:
            row = {"venue": name, **row, "ts": now, "source": name}
            mark, index = row.get("mark_price"), row.get("index_price")
            if mark is not None and index:
                row["basis"] = mark - index
                row["basis_pct"] = (mark - index) / index * 100
            rows.append(row)
    if fetch is None:
        for row in providers.hyperliquid_hip3_derivatives(XYZ):
            row = {"venue": "hyperliquid", **row, "ts": now, "source": "hyperliquid"}
            mark, index = row.get("mark_price"), row.get("index_price")
            if mark is not None and index:
                row["basis"] = mark - index
                row["basis_pct"] = (mark - index) / index * 100
            rows.append(row)
    return store.upsert_derivatives(rows, path)


def _level(level: Any) -> tuple[float, float] | None:
    """One book level as (price, size): Binance/Bybit send [price, size],
    Hyperliquid sends {"px": ..., "sz": ...}."""
    if isinstance(level, dict):
        price, size = level.get("px"), level.get("sz")
    else:
        try:
            price, size = level[0], level[1]
        except (TypeError, IndexError, KeyError):
            return None
    try:
        price, size = float(price), float(size)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(price) and math.isfinite(size)):
        return None
    return price, size


def _book_row(venue: str, symbol: str, book: dict, ts: int) -> dict[str, Any] | None:
    bids = [b for b in (_level(x) for x in book.get("bids") or []) if b]
    asks = [a for a in (_level(x) for x in book.get("asks") or []) if a]
    if not bids or not asks:
        return None
    bid, ask = max(b[0] for b in bids), min(a[0] for a in asks)
    mid = (bid + ask) / 2
    return {
        "venue": venue, "symbol": symbol, "ts": ts, "bid": bid, "ask": ask, "mid": mid,
        "spread": ask - bid, "spread_bps": (ask - bid) / mid * 10000 if mid else None,
        "bid_depth": sum(size for _price, size in bids),
        "ask_depth": sum(size for _price, size in asks),
        "levels": len(bids) + len(asks), "source": venue,
    }


def ingest_orderbook(fetch: dict[str, Callable[[str, int], dict]] | None = None,
                     path: Path | str | None = None) -> int:
    """A depth snapshot per venue and coin: top of book, spread, resting size."""
    feeds = fetch if fetch is not None else {
        "binance": providers.binance_book,
        "bybit": providers.bybit_book,
        "hyperliquid": providers.hyperliquid_book,
    }
    now = int(dt.datetime.now(dt.UTC).timestamp())
    rows = []
    for venue, fn in feeds.items():
        for symbol in CRYPTO:
            try:
                book = fn(symbol, ORDERBOOK_LEVELS)
            except Exception as exc:  # noqa: BLE001
                log.warning("orderbook %s/%s: %s", venue, symbol, exc)
                continue
            row = _book_row(venue, symbol, book, now)
            if row:
                rows.append(row)
    if fetch is None:
        for symbol in XYZ:
            try:
                row = _book_row("hyperliquid", symbol, providers.hyperliquid_hip3_book(symbol, ORDERBOOK_LEVELS), now)
            except Exception as exc:  # noqa: BLE001
                log.warning("orderbook hyperliquid/%s: %s", symbol, exc)
                continue
            if row:
                rows.append(row)
    return store.upsert_orderbook(rows, path)


def ingest_options(fetch: dict[str, Callable[..., Any]] | None = None,
                   path: Path | str | None = None) -> int:
    """Deribit's option book summary per currency, plus the DVOL index."""
    feeds = fetch if fetch is not None else {
        "options": providers.deribit_options, "dvol": providers.deribit_dvol,
    }
    now = int(dt.datetime.now(dt.UTC).timestamp())
    rows = []
    for currency in OPTION_CURRENCIES:
        try:
            rows.extend({"source": "deribit", "ts": now, **row}
                        for row in feeds["options"](currency))
        except Exception as exc:  # noqa: BLE001
            log.warning("options %s: %s", currency, exc)
    # DVOL is one index on one currency, not one per coin: read it once.
    try:
        point = feeds["dvol"](OPTION_CURRENCIES[0])
    except Exception as exc:  # noqa: BLE001
        log.warning("dvol: %s", exc)
        point = None
    macro_rows = [{"source": "deribit", **point}] if point else []
    return store.upsert_options(rows, path) + store.upsert_macro(macro_rows, path)


def ingest_onchain(fetch: dict[str, Callable[[], list[dict]]] | None = None,
                   path: Path | str | None = None) -> int:
    """Stablecoin supply and chain TVL. Exchange netflow and borrow rates are
    keyed, so they are reported unavailable rather than faked."""
    feeds = fetch if fetch is not None else {
        "stablecoins": providers.defillama_stablecoins,
        "chains": providers.defillama_chains,
    }
    rows = []
    for name, fn in feeds.items():
        try:
            rows.extend(fn())
        except Exception as exc:  # noqa: BLE001
            log.warning("onchain %s: %s", name, exc)
    return store.upsert_onchain(rows, path)


def ingest_filings(fetch: dict[str, Callable[..., Any]] | None = None,
                   path: Path | str | None = None, symbols: list[str] | None = None) -> int:
    """SEC EDGAR Form 4 filings for the equity universe, with the document URL."""
    feeds = fetch if fetch is not None else {
        "cik": market._edgar_resolve_cik, "form4": market._edgar_recent_form4,
    }
    rows = []
    for symbol in symbols if symbols is not None else EQUITY:
        try:
            cik = feeds["cik"](symbol)
        except Exception as exc:  # noqa: BLE001
            log.warning("filings cik %s: %s", symbol, exc)
            continue
        if not cik:
            continue
        try:
            filings = feeds["form4"](cik, FILING_LIMIT)
        except Exception as exc:  # noqa: BLE001
            log.warning("filings %s: %s", symbol, exc)
            continue
        for filing in filings:
            accession = str(filing.get("accessionNumber") or "")
            document = str(filing.get("primaryDocument") or "").split("/")[-1]
            filed = str(filing.get("filingDate") or "")
            url = (f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/"
                   f"{accession.replace('-', '')}/{document}") if document else None
            rows.append({
                "symbol": symbol.upper(), "source": "secedgar",
                "form": str(filing.get("form") or "4"), "filed": filed,
                "accession": accession, "cik": str(cik),
                "title": f"Form 4 filed {filed}" if filed else "Form 4", "url": url,
            })
    return store.upsert_filings(rows, path)


def ingest_earnings(fetch: dict[str, Callable[..., Any]] | None = None,
                    path: Path | str | None = None, symbols: list[str] | None = None) -> int:
    """The next earnings date and the last EPS pair, one TradingView scan."""
    feeds = fetch if fetch is not None else {"calendar": market._fetch_tv_earnings_calendar}
    try:
        found = feeds["calendar"](symbols if symbols is not None else EQUITY)
    except Exception as exc:  # noqa: BLE001
        log.warning("earnings: %s", exc)
        return 0
    rows = []
    for row in found:
        filed = str(row.get("nextEarningsDate") or row.get("lastEarningsDate") or "")
        if not filed:
            continue
        rows.append({
            "symbol": str(row.get("symbol") or "").upper(), "source": "tradingview",
            "form": "earnings", "filed": filed, "accession": "", "cik": None,
            "title": f"EPS forecast {row.get('epsForecast')} / last actual {row.get('epsActual')}",
            "url": None,
        })
    return store.upsert_filings(rows, path)


def ingest_intraday(include_5m: bool = True, path: Path | str | None = None) -> int:
    """Real 1m/5m Hyperliquid candles for every traded paper symbol."""
    now = _now()
    rows = []
    frames = [("1m", "1m", 2)]
    if include_5m:
        frames.append(("5m", "5m", 7))
    targets = list(TRADED)
    if include_5m:
        targets.extend(EQUITY)
    for symbol in targets:
        for timeframe, interval, days in frames:
            try:
                if symbol in EQUITY:
                    history = providers.yahoo_intraday_bars(symbol, interval, days)
                    venue = "yahoo"
                else:
                    history = providers.hyperliquid_bars(symbol, interval, days)
                    venue = "hyperliquid"
            except Exception as exc:  # noqa: BLE001 — one symbol must not stop the rest
                log.warning("intraday %s/%s: %s", symbol, timeframe, exc)
                continue
            for row in history:
                ts = _stamp(row.get("time"))
                if ts is None:
                    continue
                rows.append({
                    "venue": venue, "symbol": symbol, "timeframe": timeframe,
                    "ts": ts, "open": float(row["open"]), "high": float(row["high"]),
                    "low": float(row["low"]), "close": float(row["close"]),
                    "volume": float(row.get("volume") or 0), "trades": None,
                    "source": venue, "ingested_at": now,
                })
    return store.upsert_bars(rows, path)


def run_fast(path: Path | str | None = None) -> dict[str, Any]:
    """One-minute data plane: marks, funding, 1m bars and features."""
    total = 0
    errors = []
    for name, fn in (("marks", ingest_marks), ("funding", ingest_funding),
                     ("intraday", lambda path=None: ingest_intraday(False, path=path)),
                     ("features", ingest_features), ("cross_section", ingest_cross_section)):
        try:
            total += fn(path=path)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{name}: {exc}")
            log.warning("%s failed: %s", name, exc)
    log.info("quant fast rows=%s errors=%s", total, len(errors))
    return {"status": "ok" if not errors else "partial", "rows": total, "errors": errors}


def ingest_features(path: Path | str | None = None) -> int:
    total = 0
    observed = int(time.time())
    intervals = {"1m": 60, "5m": 300, "15m": 900, "1h": 3600, "1d": 86400}
    with store.connect(path) as con:
        pairs = con.execute("select distinct symbol,timeframe from bars").fetchall()
        for pair in pairs:
            symbol, timeframe = pair["symbol"], pair["timeframe"]
            interval = intervals.get(timeframe)
            if not interval:
                continue
            rows = con.execute(
                "select ts,open,high,low,close,volume from bars where symbol=? and timeframe=? and ts<=? "
                "order by ts desc limit 120", (symbol, timeframe, observed - interval)
            ).fetchall()
            bars = [dict(row) for row in reversed(rows)]
            if not bars:
                continue
            d_rows = con.execute(
                "select * from derivatives where symbol=? order by ts desc limit 120",
                (symbol,)).fetchall()
            derivatives = [{**dict(r), "rate": r["funding_rate"]} for r in d_rows]
            ob_rows = [dict(r) for r in con.execute(
                "select * from orderbook where symbol=? order by ts desc limit 120",
                (symbol,)).fetchall()]
            opt_rows = [dict(r) for r in con.execute(
                "select * from options where symbol=? order by ts desc limit 500",
                (symbol,)).fetchall()]
            # A forming bar's eventual close must never be published at its open.
            closed = int(bars[-1]["ts"]) + interval
            extra_ts = [int(r["ts"]) for r in derivatives + ob_rows + opt_rows
                        if r.get("ts") is not None and int(r["ts"]) <= observed]
            asof = max([closed, *extra_ts])
            values = features.compute(bars, derivatives=derivatives, orderbook=ob_rows,
                                      options=opt_rows, asof=asof)
            if values:
                total += store.upsert_features(features.rows(symbol, timeframe, asof, values), path)
    return total


def ingest_trades(path: Path | str | None = None) -> int:
    rows = []
    targets = list(TRADED)
    if os.getenv("QUANT_DYNAMIC_BARS") == "1":
        try:
            targets += [row["symbol"] for row in universe.discover()[:int(os.getenv("QUANT_BAR_UNIVERSE", "12"))]
                        if row["symbol"] not in targets]
        except Exception as exc:  # noqa: BLE001
            log.warning("trades universe: %s", exc)
    for symbol in targets:
        try:
            rows.extend(providers.hyperliquid_recent_trades(symbol))
        except Exception as exc:  # noqa: BLE001
            log.warning("trades %s: %s", symbol, exc)
    return store.upsert_trades(rows, path)


def ingest_cross_section(path: Path | str | None = None) -> int:
    return store.upsert_features(cross_section.compute(path), path)


def run_once(path: Path | str | None = None) -> dict[str, Any]:
    started = _now()
    total = 0
    errors = []
    # Marks and funding are small and must land even when an equity provider
    # is slow; features use whatever bars already exist, then bars refresh.
    for name, fn in (
        ("instruments", ingest_instruments), ("marks", ingest_marks), ("funding", ingest_funding),
        ("derivatives", ingest_derivatives), ("macro", ingest_macro), ("onchain", ingest_onchain),
        ("options", ingest_options), ("orderbook", ingest_orderbook),
        ("intraday", ingest_intraday), ("trades", ingest_trades), ("features", ingest_features),
        ("cross_section", ingest_cross_section), ("filings", ingest_filings),
        ("earnings", ingest_earnings), ("bars", ingest_bars),
    ):
        try:
            total += fn(path=path)
        except Exception as exc:  # noqa: BLE001 — keep the other feeds alive
            errors.append(f"{name}: {exc}")
            log.warning("%s failed: %s", name, exc)
    status = "ok" if not errors else "partial"
    store.record_run(started, status, total, "; ".join(errors)[:800], _now(), path)
    log.info("quant ingest %s rows=%s errors=%s", status, total, len(errors))
    return {"status": status, "rows": total, "errors": errors,
            "db": str(path or store.DB_PATH)}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--interval", type=int, default=300)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--fast", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    while True:
        started = time.monotonic()
        try:
            run_fast() if args.fast else run_once()
        except Exception:  # noqa: BLE001
            log.exception("quant ingest cycle failed")
        if args.once:
            return
        time.sleep(max(30, args.interval - (time.monotonic() - started)))


if __name__ == "__main__":
    main()
