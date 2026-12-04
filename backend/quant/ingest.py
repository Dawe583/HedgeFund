"""Quant ingest: bars, funding, marks, macro and features from keyless providers.

Run from `backend/`: `python -m quant.ingest --once` or `--interval 300`.
It is read-only toward the trading desk; the only writes are to quant_data.db.
"""

from __future__ import annotations

import argparse
import datetime as dt
import logging
import os
import time
from typing import Any

from app import market
from quant import features, store

log = logging.getLogger("quant.ingest")

UNIVERSE = [s.strip() for s in os.getenv(
    "QUANT_UNIVERSE", "BTC-USD,ETH-USD,SOL-USD,NVDA,MSFT,AAPL,SPY,GLD"
).split(",") if s.strip()]
MACRO = ["DGS10", "DGS2", "VIXCLS", "CPIAUCSL"]
MACRO_YAHOO = {"^VIX": "VIX", "^TNX": "US10Y", "EURUSD=X": "EURUSD"}


def _now() -> str:
    return dt.datetime.now(dt.UTC).isoformat()


def _stamp(value: Any) -> int:
    if isinstance(value, (int, float)):
        return int(value)
    return int(dt.datetime.now(dt.UTC).timestamp())


def _bars(symbol: str, range_key: str) -> list[dict[str, Any]]:
    crypto = symbol.upper().endswith("-USD")
    timeframe = "1h" if crypto and range_key == "1M" else "1d"
    venue = "hyperliquid" if crypto else "yahoo"
    out = []
    for row in market.get_history(symbol, range_key):
        ts = _stamp(row.get("time"))
        out.append({
            "venue": venue, "symbol": symbol, "timeframe": timeframe, "ts": ts,
            "open": float(row["open"]), "high": float(row["high"]),
            "low": float(row["low"]), "close": float(row["close"]),
            "volume": float(row.get("volume") or 0), "trades": row.get("trades"),
            "source": "market", "ingested_at": _now(),
        })
    return out


def ingest_instruments() -> int:
    now = _now()
    rows = []
    for symbol in UNIVERSE:
        crypto = symbol.upper().endswith("-USD")
        rows.append({
            "venue": "hyperliquid" if crypto else "yahoo", "symbol": symbol,
            "asset_class": "crypto" if crypto else "equity",
            "base": symbol.replace("-USD", ""), "quote": "USD", "updated_at": now,
        })
    return store.upsert_instruments(rows)


def ingest_bars() -> int:
    rows = []
    for symbol in UNIVERSE:
        # Crypto gets the 1h month and the 1d year; an equity's 1M is the same
        # daily series as its 1Y, so one call is enough and one less timeout.
        ranges = ("1M", "1Y") if symbol.upper().endswith("-USD") else ("1Y",)
        for range_key in ranges:
            try:
                rows.extend(_bars(symbol, range_key))
            except Exception as exc:  # noqa: BLE001 — one symbol must not stop the run
                log.warning("bars %s/%s: %s", symbol, range_key, exc)
    return store.upsert_bars(rows)


def ingest_funding() -> int:
    now = int(dt.datetime.now(dt.UTC).timestamp())
    rows = []
    for row in market.get_funding():
        rows.append({
            "venue": "hyperliquid", "symbol": str(row["symbol"]), "ts": now,
            "rate": row.get("funding"), "mark_price": row.get("markPrice"),
            "oracle_price": row.get("oraclePrice"), "open_interest": row.get("openInterest"),
            "day_volume": row.get("dayVolume"), "premium": row.get("premium"),
            "source": "hyperliquid",
        })
    return store.upsert_funding(rows)


def ingest_marks() -> int:
    now = int(dt.datetime.now(dt.UTC).timestamp())
    rows = []
    for row in market.get_quotes(UNIVERSE):
        price = row.get("price")
        if price is None:
            continue
        rows.append({
            "venue": "hyperliquid" if str(row.get("symbol", "")).upper().endswith("-USD") else "yahoo",
            "symbol": str(row["symbol"]), "ts": now, "price": float(price),
            "source": str(row.get("source") or "market"),
        })
    return store.upsert_marks(rows)


def ingest_macro() -> int:
    rows = []
    for series in MACRO:
        try:
            point = market.fred_latest(series)
        except Exception as exc:  # noqa: BLE001
            log.warning("macro %s: %s", series, exc)
            continue
        if point:
            rows.append({"series": series, "ts": point["date"], "value": point["value"], "source": "fred"})
    try:
        point = market.ecb_latest("EXR", "D.USD.EUR.SP00.A")
    except Exception as exc:  # noqa: BLE001
        log.warning("macro ECB: %s", exc)
        point = None
    if point:
        rows.append({"series": "EURUSD", "ts": point["date"], "value": point["value"], "source": "ecb"})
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
    return store.upsert_macro(rows)


def ingest_features() -> int:
    total = 0
    with store.connect() as con:
        pairs = con.execute("select distinct symbol,timeframe from bars").fetchall()
        for pair in pairs:
            symbol, timeframe = pair["symbol"], pair["timeframe"]
            rows = con.execute(
                "select ts,open,high,low,close,volume from bars where symbol=? and timeframe=? "
                "order by ts desc limit 120", (symbol, timeframe)
            ).fetchall()
            bars = [dict(row) for row in reversed(rows)]
            values = features.compute(bars)
            if bars and values:
                total += store.upsert_features(features.rows(symbol, timeframe, bars[-1]["ts"], values))
    return total


def run_once() -> dict[str, Any]:
    started = _now()
    total = 0
    errors = []
    # Marks and funding are small and must land even when an equity provider
    # is slow; features use whatever bars already exist, then bars refresh.
    for name, fn in (
        ("instruments", ingest_instruments), ("marks", ingest_marks), ("funding", ingest_funding),
        ("macro", ingest_macro), ("features", ingest_features), ("bars", ingest_bars),
    ):
        try:
            total += fn()
        except Exception as exc:  # noqa: BLE001 — keep the other feeds alive
            errors.append(f"{name}: {exc}")
            log.warning("%s failed: %s", name, exc)
    status = "ok" if not errors else "partial"
    store.record_run(started, status, total, "; ".join(errors)[:800], _now())
    log.info("quant ingest %s rows=%s errors=%s", status, total, len(errors))
    return {"status": status, "rows": total, "errors": errors, "db": str(store.DB_PATH)}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--interval", type=int, default=300)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    while True:
        started = time.monotonic()
        try:
            run_once()
        except Exception:  # noqa: BLE001
            log.exception("quant ingest cycle failed")
        if args.once:
            return
        time.sleep(max(30, args.interval - (time.monotonic() - started)))


if __name__ == "__main__":
    main()
