"""24/7 market-data collector for the two paper books and the research loop.

It calls the same read-only market API the Terminal uses, then stores the
normalized answers in `data/market_data.db`. Nothing here writes to the ledger
or the desk; the engines read this store, they are not fed by it automatically.
"""

from __future__ import annotations

import argparse
import logging
import time
from urllib.parse import quote

import httpx

from app import market_data

log = logging.getLogger("market_data_collector")
BASE = "http://127.0.0.1:5830"
# The exact universe the Hyperliquid paper roster trades. xyz symbols are the
# venue's own stock/index/gold perps, so the collector stays useful even where
# Yahoo/Nasdaq/Stooq are unreachable.
SYMBOLS = ["BTC-USD", "ETH-USD", "SOL-USD", "xyz:SP500", "xyz:NVDA", "xyz:GOLD"]
OPTION_SYMBOLS = ["AAPL", "NVDA"]
EARNINGS_SYMBOLS = ["AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "META", "TSLA", "AVGO", "LLY", "JPM"]


def _get(path: str, base: str = BASE) -> object:
    response = httpx.get(base.rstrip("/") + path, timeout=25.0)
    response.raise_for_status()
    return response.json()


def collect_once(base: str = BASE) -> tuple[int, int]:
    market_data.init_db()
    jobs: list[tuple[str, str, str | None]] = [
        ("status", "/api/market/status?probe=1", None),
        ("quotes", "/api/market/quotes?symbols=" + quote(",".join(SYMBOLS), safe=","), None),
        ("news", "/api/market/news", None),
        ("crypto", "/api/market/crypto", None),
        ("crypto-global", "/api/market/crypto/global", None),
        ("macro", "/api/market/macro", None),
        ("funding", "/api/market/funding", None),
        ("heatmap", "/api/market/heatmap", None),
        ("screener", "/api/market/screener", None),
        ("sectors", "/api/market/sectors", None),
        ("recap", "/api/market/recap", None),
        ("calendar", "/api/market/calendar?symbols=" + quote(",".join(EARNINGS_SYMBOLS), safe=","), None),
        ("econ-calendar", "/api/market/econ-calendar", None),
    ]
    for symbol in SYMBOLS:
        jobs.append(("history", f"/api/market/history/{quote(symbol, safe='')}?range=1M", symbol))
    for symbol in OPTION_SYMBOLS:
        jobs.append(("options", f"/api/market/options/{quote(symbol, safe='')}", symbol))
        jobs.append(("insider", f"/api/market/insider/{quote(symbol, safe='')}", symbol))
        jobs.append(("short-volume", f"/api/market/short-volume/{quote(symbol, safe='')}", symbol))
    # Allocation reads the snapshots written above, so it must be last.
    jobs.append(("allocation", "/api/market/allocation", None))

    ok = 0
    errors: list[str] = []
    for kind, path, symbol in jobs:
        try:
            payload = _get(path, base)
            market_data.record(kind, payload, symbol)
            ok += 1
        except Exception as exc:  # noqa: BLE001 — one provider must not stop the loop
            errors.append(f"{kind}{'/' + symbol if symbol else ''}: {exc}")
    market_data.record_run(ok == len(jobs), "; ".join(errors))
    log.info("collected %s/%s snapshots", ok, len(jobs))
    if errors:
        log.warning("collector errors: %s", "; ".join(errors)[:800])
    return ok, len(jobs)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--interval", type=int, default=60)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--base-url", default=BASE, help="local app API the collector reads")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    while True:
        started = time.monotonic()
        try:
            collect_once(args.base_url)
        except Exception:  # noqa: BLE001 — the loop survives a broken collector
            log.exception("collector cycle failed")
        if args.once:
            return
        time.sleep(max(5, args.interval - (time.monotonic() - started)))


if __name__ == "__main__":
    main()
