"""Stage archive data in a NEW scratch DB for the native L- and M-carry sweeps.

M also needs `cash_rates`: FRED DGS3MO (percent APR) from just before the
tape start, so every bar has a prior-day yield.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from pathlib import Path
import sqlite3

from io import BytesIO

import httpx
import pandas as pd

from scripts.independent_profitability import END, SYMBOLS, align_funding, monthly, read_bars


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("db", type=Path)
    parser.add_argument("--cache", type=Path, default=Path("data/profitability-archive"))
    args = parser.parse_args()
    if args.db.exists():
        parser.error("select a new scratch DB; this tool never changes an existing DB")

    start = pd.Timestamp("2023-11-01", tz="UTC")
    perp = "futures/um/monthly"
    manifest, candles, settlements = {}, [], []
    transport = httpx.HTTPTransport(retries=2)
    with httpx.Client(timeout=30, follow_redirects=True, transport=transport) as client:
        with ThreadPoolExecutor(max_workers=6) as pool:
            for symbol in SYMBOLS:
                stem = f"{symbol}-4h"
                tape, hashes = monthly(pool, client, args.cache, f"{perp}/fundingRate/{symbol}",
                                       f"{symbol}-fundingRate", start, END)
                manifest.update(hashes)
                funding = align_funding(tape.loc[tape[0] != "calc_time"].set_axis(
                    ["calc_time", "funding_interval_hours", "last_funding_rate"], axis=1,
                ), start, END)
                mark, hashes = read_bars(pool, client, args.cache, f"{perp}/markPriceKlines/{symbol}/4h",
                                         stem, "4h", start, END)
                manifest.update(hashes)
                settlements.append(pd.DataFrame({
                    "symbol": symbol, "venue": "binance-usdm", "rate": funding.rate,
                    "funding_time": funding.instant.dt.strftime("%Y-%m-%d %H:%M:%S.%f"),
                    "mark_price": mark.open.loc[funding.index],
                }))
                for venue, root, instrument in (("binance-usdm", perp, "perp"), ("binance", "spot/monthly", "spot")):
                    bars, hashes = read_bars(pool, client, args.cache, f"{root}/klines/{symbol}/4h",
                                             stem, "4h", start, END)
                    manifest.update(hashes)
                    candles.append(bars.assign(
                        symbol=symbol, timeframe="4h", venue=venue, instrument_type=instrument,
                        open_time=bars.index.strftime("%Y-%m-%d %H:%M:%S.%f"),
                    ))
        cash_url = ("https://fred.stlouisfed.org/graph/fredgraph.csv?id=DGS3MO"
                    f"&cosd={start - pd.Timedelta(days=10):%Y-%m-%d}&coed={END:%Y-%m-%d}")
        cash_blob = client.get(cash_url).raise_for_status().content
        cash = pd.read_csv(BytesIO(cash_blob), na_values=".")
        cash = cash.set_axis(["date", "apr"], axis=1).dropna()
    with args.db.open("xb"):
        pass
    with sqlite3.connect(args.db) as db:
        pd.concat(candles).to_sql("candles", db, index=False)
        pd.concat(settlements).to_sql("funding_rates", db, index=False)
        cash.to_sql("cash_rates", db, index=False)
    print(json.dumps({
        "archive_files": len(manifest),
        "archive_sha256": sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest(),
        "start_inclusive": str(start),
        "end_exclusive": str(END),
        "cash_rates_sha256": sha256(cash_blob).hexdigest(),
    }))


if __name__ == "__main__":
    main()
