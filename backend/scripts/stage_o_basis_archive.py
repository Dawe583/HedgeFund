"""Stage the O-family tape in a NEW scratch DB: Deribit dated-futures basis.

Downloads (all public, keyless):
- expired + live Deribit quarterly futures 1h candles from
  history.deribit.com, restricted to their tradable span and the window
  [start - 150d, end) so every roll target is available;
- BTC/ETH Deribit perpetual 1h candles and hourly funding-rate history
  from www.deribit.com (the live API serves the full history);
- Binance spot 4h klines from data.binance.vision (via the shared archive
  helpers, SHA-256 verified) — the spot leg of the cash-and-carry book;
- FRED DGS3MO as `cash_rates`, same table M/N use.

Tables: `fut_contracts` (instrument metadata), `fut_candles` (1h OHLCV per
instrument), `deribit_perp_candles`, `deribit_perp_funding`, `candles`
(Binance spot, same schema the other books read), `cash_rates`.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import sqlite3
import time

import httpx
import pandas as pd

from scripts.independent_profitability import END, read_bars

START = pd.Timestamp("2023-11-01", tz="UTC")
LOOKBACK = pd.Timedelta(days=150)  # stage contracts while they can be rolled
HISTORY = "https://history.deribit.com/api/v2/public"
LIVE = "https://www.deribit.com/api/v2/public"
ASSETS = ("BTC", "ETH")
CHUNK_DAYS = 45  # candles per request, 1h resolution
FUNDING_CHUNK_DAYS = 30


def _utc(ts_ms: int) -> pd.Timestamp:
    return pd.Timestamp(ts_ms, unit="ms", tz="UTC")


def _get(client: httpx.Client, host: str, path: str, manifest: dict, **params):
    url = f"{host}{path}"
    key = f"{path}?{json.dumps(params, sort_keys=True)}"
    for attempt in (0, 1, 2):
        resp = client.get(url, params=params)
        if resp.status_code == 429 or resp.status_code >= 500:
            time.sleep(2 * (attempt + 1))
            continue
        break
    body = resp.raise_for_status().content
    manifest[f"{host}{key}"] = sha256(body).hexdigest()
    payload = json.loads(body)
    if "result" not in payload:
        raise ValueError(f"Deribit error for {key}: {body[:200]!r}")
    return payload["result"]


def _quarterly(name: str, expiry_ts_ms: int) -> bool:
    exp = _utc(expiry_ts_ms)
    return exp.month in (3, 6, 9, 12) and exp.dayofweek == 4 and exp.day >= 25


def fetch_contracts(client, manifest):
    """All quarterly instruments per asset, expired (history) and live."""
    contracts = {}
    for cur in ASSETS:
        for host, expired in ((HISTORY, "true"), (LIVE, "false")):
            rows = _get(client, host, "/get_instruments", manifest,
                        currency=cur, kind="future", expired=expired)
            for row in rows:
                if row.get("kind") != "future":
                    continue
                name = row["instrument_name"]
                if not _quarterly(name, row["expiration_timestamp"]):
                    continue
                contracts[name] = {
                    "symbol": cur,
                    "instrument": name,
                    "creation_ts": int(row["creation_timestamp"]),
                    "expiry_ts": int(row["expiration_timestamp"]),
                }
    return contracts


def _candles(client, manifest, host, instrument, start_ms, end_ms, resolution="60"):
    """1h OHLCV for one instrument over [start_ms, end_ms), chunked."""
    frames = []
    t = start_ms
    step = CHUNK_DAYS * 24 * 3600 * 1000
    while t < end_ms:
        res = _get(client, host, "/get_tradingview_chart_data", manifest,
                   instrument_name=instrument, start_timestamp=t,
                   end_timestamp=min(t + step - 1, end_ms - 1), resolution=resolution)
        ticks = res.get("ticks", [])
        if ticks:
            df = pd.DataFrame({
                "open_time": pd.to_datetime(ticks, unit="ms", utc=True),
                "open": res["open"], "high": res["high"],
                "low": res["low"], "close": res["close"],
                "volume": res["volume"],
            })
            frames.append(df)
            last = int(ticks[-1])
            if last <= t:
                t += step
            else:
                t = last + 1
        else:
            t += step
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("db", type=Path)
    parser.add_argument("--cache", type=Path, default=Path("data/o-basis-archive"))
    parser.add_argument("--start", default=str(START))
    parser.add_argument("--end", default=str(END))
    args = parser.parse_args()
    if args.db.exists():
        parser.error("select a new scratch DB; this tool never changes an existing DB")
    start = pd.Timestamp(args.start)
    if start.tzinfo is None:
        start = start.tz_localize("UTC")
    end = pd.Timestamp(args.end)
    if end.tzinfo is None:
        end = end.tz_localize("UTC")
    candles_start = start - LOOKBACK

    manifest: dict = {}
    transport = httpx.HTTPTransport(retries=2)
    with httpx.Client(timeout=60, follow_redirects=True, transport=transport) as client:
        contracts = fetch_contracts(client, manifest)
        # live hosts also serve the live (non-expired) contracts' candles
        jobs = []
        for name, meta in contracts.items():
            expiry = _utc(meta["expiry_ts"])
            if expiry < start or _utc(meta["creation_ts"]) >= end:
                continue
            host = LIVE if expiry >= end else HISTORY
            cstart = max(candles_start, _utc(meta["creation_ts"]))
            jobs.append((name, {**meta, "_host": host, "_cstart": cstart}))
        # Deribit futures candles — per-job host
        fut_frames = []

        def candle_job(meta):
            return meta["instrument"], _candles(
                client, manifest, meta["_host"], meta["instrument"],
                int(meta["_cstart"].timestamp() * 1e3), int(end.timestamp() * 1e3))

        metas = [m for _, m in jobs]
        with ThreadPoolExecutor(max_workers=6) as pool:
            for name, df in pool.map(candle_job, metas):
                if df.empty:
                    raise ValueError(f"no 1h candles for {name}")
                fut_frames.append(df.assign(instrument=name))
        # perp candles (history host covers full span) + funding (live host)
        perp_frames, funding_frames = [], []
        for cur in ASSETS:
            inst = f"{cur}-PERPETUAL"
            df = _candles(client, manifest, HISTORY, inst,
                          int(candles_start.timestamp() * 1e3), int(end.timestamp() * 1e3))
            if df.empty:
                raise ValueError(f"no perp candles for {inst}")
            perp_frames.append(df.assign(symbol=cur, instrument=inst))
            t = int(start.timestamp() * 1e3)
            tend = int(end.timestamp() * 1e3)
            step = FUNDING_CHUNK_DAYS * 24 * 3600 * 1000
            rows = []
            while t < tend:
                res = _get(client, LIVE, "/get_funding_rate_history", manifest,
                           instrument_name=inst, start_timestamp=t,
                           end_timestamp=min(t + step - 1, tend - 1))
                rows.extend(res)
                t += step
            if not rows:
                raise ValueError(f"no funding history for {inst}")
            fr = pd.DataFrame(rows)
            funding_frames.append(pd.DataFrame({
                "symbol": cur,
                "funding_time": pd.to_datetime(fr["timestamp"], unit="ms", utc=True)
                .dt.strftime("%Y-%m-%d %H:%M:%S.%f"),
                "interest_8h": fr["interest_8h"].astype(float),
            }))
        # Binance spot 4h (same tape and venue the L/M/N books read)
        with ThreadPoolExecutor(max_workers=6) as pool:
            spot_frames = []
            for symbol in ("BTCUSDT", "ETHUSDT"):
                bars, hashes = read_bars(
                    pool, client, args.cache, f"spot/monthly/klines/{symbol}/4h",
                    f"{symbol}-4h", "4h", start, end)
                manifest.update({f"binance-vision:{k}": v for k, v in hashes.items()})
                spot_frames.append(bars.assign(
                    symbol=symbol, timeframe="4h", venue="binance",
                    instrument_type="spot",
                    open_time=bars.index.strftime("%Y-%m-%d %H:%M:%S.%f")))
        cash_url = ("https://fred.stlouisfed.org/graph/fredgraph.csv?id=DGS3MO"
                    f"&cosd={start - pd.Timedelta(days=10):%Y-%m-%d}&coed={end:%Y-%m-%d}")
        cash_blob = client.get(cash_url).raise_for_status().content
        manifest["fred:DGS3MO"] = sha256(cash_blob).hexdigest()
        cash = pd.read_csv(BytesIO(cash_blob), na_values=".")
        cash = cash.set_axis(["date", "apr"], axis=1).dropna()

    contract_rows = pd.DataFrame([
        {"symbol": m["symbol"], "instrument": m["instrument"],
         "creation_ts": _utc(m["creation_ts"]).isoformat(),
         "expiry_ts": _utc(m["expiry_ts"]).isoformat()}
        for m in metas
    ])
    with args.db.open("xb"):
        pass
    with sqlite3.connect(args.db) as db:
        contract_rows.to_sql("fut_contracts", db, index=False)
        pd.concat(fut_frames).assign(
            open_time=lambda f: f["open_time"].dt.strftime("%Y-%m-%d %H:%M:%S.%f")
        ).to_sql("fut_candles", db, index=False)
        pd.concat(perp_frames).assign(
            open_time=lambda f: f["open_time"].dt.strftime("%Y-%m-%d %H:%M:%S.%f")
        ).to_sql("deribit_perp_candles", db, index=False)
        pd.concat(funding_frames).to_sql("deribit_perp_funding", db, index=False)
        pd.concat(spot_frames).to_sql("candles", db, index=False)
        cash.to_sql("cash_rates", db, index=False)
    print(json.dumps({
        "contracts": len(contract_rows),
        "fut_1h_bars": int(sum(len(f) for f in fut_frames)),
        "perp_1h_bars": int(sum(len(f) for f in perp_frames)),
        "funding_rows": int(sum(len(f) for f in funding_frames)),
        "archive_files": len(manifest),
        "archive_sha256": sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest(),
        "start_inclusive": str(start),
        "end_exclusive": str(end),
    }))


if __name__ == "__main__":
    main()
