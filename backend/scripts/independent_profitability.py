"""Research-only replay: python -m scripts.independent_profitability from backend/."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from zipfile import ZipFile

import httpx
import numpy as np
import pandas as pd

START = pd.Timestamp("2025-11-01", tz="UTC")
END = pd.Timestamp("2026-11-01", tz="UTC")
SYMBOLS = ("BTCUSDT", "ETHUSDT", "SOLUSDT")
ARCHIVE = "https://data.binance.vision/data"
TREASURY = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=DGS3MO&cosd=2025-10-25&coed=2026-10-31"
OHLCV = ["open", "high", "low", "close", "volume"]


def fetch(client, url, path):
    if not path.exists():
        response = client.get(url)
        response.raise_for_status()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(response.content)
    return path.read_bytes()


def archive_file(client, cache, folder, stem, date):
    filename = f"{stem}-{date}.zip"
    key = f"{folder}/{filename}"
    archive_path, checksum_path = cache / key, cache / (key + ".CHECKSUM")
    data = fetch(client, f"{ARCHIVE}/{key}", archive_path)
    checksum = fetch(client, f"{ARCHIVE}/{key}.CHECKSUM", checksum_path)
    digest = sha256(data).hexdigest()
    if checksum.split() != [digest.encode(), filename.encode()]:
        archive_path.unlink(missing_ok=True)
        checksum_path.unlink(missing_ok=True)
        raise ValueError(f"archive checksum mismatch: {key}")
    with ZipFile(BytesIO(data)) as zipped:
        frame = pd.read_csv(BytesIO(zipped.read(f"{stem}-{date}.csv")), header=None)
    return frame, (key, digest)


def monthly(pool, client, cache, folder, stem, start=START, end=END):
    frames, checksums = zip(*pool.map(
        partial(archive_file, client, cache, folder, stem),
        pd.date_range(start, end, freq="MS", inclusive="left").strftime("%Y-%m"),
    ), strict=True)
    return pd.concat(frames, ignore_index=True), dict(checksums)


def parse_bars(raw):
    rows = raw.loc[raw[0] != "open_time"].iloc[:, :6].astype({0: "int64"})
    rows.columns = ["timestamp", *OHLCV]
    t = rows.pop("timestamp")
    # Spot archives use microseconds; USD-M archives use milliseconds.
    ms = t.mask(t >= 10**14, t // 1000)
    bars = rows.astype(float).set_axis(pd.to_datetime(ms, unit="ms", utc=True)).sort_index()
    if not np.isfinite(bars).all().all() or (bars[OHLCV[:4]] <= 0).any().any() or (bars.volume < 0).any():
        raise ValueError("invalid OHLCV")
    if ((bars.low > bars[["open", "close"]].min(axis=1)) |
            (bars.high < bars[["open", "close"]].max(axis=1))).any():
        raise ValueError("inverted OHLC range")
    return bars


def read_bars(pool, client, cache, folder, stem, interval, start=START, end=END):
    raw, digests = monthly(pool, client, cache, folder, stem, start, end)
    bars = parse_bars(raw)
    grid = pd.date_range(start, end, freq=interval, inclusive="left")
    missing = grid.difference(bars.index)
    # The monthly archive omitted at least one mark-price day; check the daily archive.
    if 0 < len(missing.normalize().unique()) <= 3:
        for day in missing.normalize().unique():
            raw, (key, digest) = archive_file(
                client, cache, folder.replace("/monthly/", "/daily/"), stem, f"{day:%Y-%m-%d}",
            )
            digests[key] = digest
            patch = parse_bars(raw)
            bars = pd.concat([bars, patch[patch.index.isin(missing)]])
        bars = bars.sort_index()
    if not bars.index.equals(grid):
        raise ValueError(f"candle coverage does not match the evaluation grid: {folder}")
    return bars, digests


def align_funding(raw, start, end):
    instants = pd.DatetimeIndex(pd.to_datetime(raw["calc_time"].astype("int64"), unit="ms", utc=True))
    scheduled = instants.round("8h")
    order = scheduled.argsort()
    expected = pd.date_range(start, end, freq="8h", inclusive="left")
    rates = raw["last_funding_rate"].to_numpy(dtype=float)
    if (not scheduled[order].equals(expected)
            or (abs(instants - scheduled) > pd.Timedelta("1min")).any()
            or not (raw["funding_interval_hours"].astype(int) == 8).all()
            or not np.isfinite(rates).all()):
        raise ValueError("funding coverage does not match the supported eight-hour schedule")
    return pd.DataFrame({"instant": instants[order], "rate": rates[order]}, index=expected)


def carry_pnl(spot, perp, funding, *, spot_bps, perp_bps):
    # One base unit per leg, no rebalancing. Entry/exit are not eligible for funding.
    accrual = funding.reindex(spot.index, fill_value=0.0).copy()
    accrual.iloc[[0, -1]] = 0.0
    basis = (spot - perp).diff().fillna(0.0)
    cost = pd.Series(0.0, index=spot.index)
    cost.iloc[[0, -1]] = (spot.iloc[[0, -1]] * spot_bps + perp.iloc[[0, -1]] * perp_bps) / 10_000
    return pd.DataFrame({"funding": accrual, "basis": basis, "cost": cost, "net": accrual + basis - cost})


def cash_benchmark(client, cache, days):
    blob = fetch(client, TREASURY, cache / "DGS3MO.csv")
    rates = pd.read_csv(BytesIO(blob), index_col=0, parse_dates=True)["DGS3MO"].dropna()
    rates.index = rates.index.tz_localize("UTC")
    lagged = rates.reindex(days - pd.Timedelta(days=1), method="ffill", tolerance=pd.Timedelta(days=7))
    if not np.isfinite(lagged).all():
        raise ValueError("Treasury benchmark has missing rates")
    wealth = (1 + lagged.to_numpy() / 36_500).cumprod()
    return np.diff(wealth, prepend=1.0), sha256(blob).hexdigest()


def block_interval(daily, block):
    rng = np.random.default_rng(42)
    n = len(daily)
    starts = rng.integers(n, size=(5000, (n + block - 1) // block, 1))
    sample = ((starts + np.arange(block)) % n).reshape(5000, -1)[:, :n]
    return np.quantile(np.asarray(daily)[sample].sum(axis=1), [0.025, 0.975]).tolist()


def summarize_carry(spot, perp, funding, cash, spot_bps, perp_bps):
    pnl = carry_pnl(spot, perp, funding, spot_bps=spot_bps, perp_bps=perp_bps)
    # All returns are on the entry spot purchase plus a separate 1x perp collateral allocation.
    capital = spot.iloc[0] + perp.iloc[0]
    equity = np.r_[1.0, 1.0 + pnl.net.cumsum() / capital]
    prior = pnl.index - pd.Timedelta("1ns")
    event_day = pnl.index.where(pnl.index != pnl.index[-1], prior[-1]).floor("D")
    events = pnl[["funding", "cost"]].groupby(event_day).sum() / capital
    basis = pnl.basis.iloc[1:].groupby(prior[1:].floor("D")).sum() / capital
    gross = events.funding.add(basis, fill_value=0.0)
    daily_net = gross - events.cost
    gross_excess = gross - cash
    fixed_cost = events.cost.sum()
    return {
        **(pnl.sum() / capital).to_dict(),
        "excess_cash": daily_net.sum() - cash.sum(),
        "max_drawdown": (equity / np.maximum.accumulate(equity) - 1).min(),
        "quarterly_net": daily_net.resample("QS-NOV").sum().tolist(),
        "excess_ci_14d": (np.array(block_interval(gross_excess, 14)) - fixed_cost).tolist(),
        "excess_ci_28d": (np.array(block_interval(gross_excess, 28)) - fixed_cost).tolist(),
    }


def run_directional_controls(coarse, fine, funding, symbol):
    from trading.backtest.engine import BTConfig, Signal
    from trading.bots.scalp_bot import ScalpTrend
    from trading.bots.trend_bot import TrendMomentum
    from trading.features import build_features
    from trading.funding import attach_funding
    from trading.kernel import TIMEFRAME_NS, run_kernel_backtest

    tape = funding.set_index("instant").loc[lambda x: x.index > START]
    coarse = attach_funding(coarse, tape, TIMEFRAME_NS["4h"])
    coarse.attrs["instrument_type"] = "perp"
    frame = build_features(coarse)

    class FlatAtCutoff:
        def __init__(self, inner):
            self.inner = inner

        def signal(self, i, visible):
            if visible.index[i] >= END - pd.Timedelta("12h"):
                return Signal(side="flat", confidence=1.0)
            return self.inner.signal(i, visible)

    out = {}
    for bot in (ScalpTrend, TrendMomentum):
        for name, fee_pct, slippage_bps in (("base", 0.05, 2.0), ("stress", 0.075, 6.0)):
            cfg = BTConfig(
                fee_pct=fee_pct, slippage_bps=slippage_bps, flatten_on_kill=True,
                initial_equity=1000.0, risk_per_trade=0.02, killswitch_dd_pct=0.12, daily_loss_pct=0.05,
            )
            result = run_kernel_backtest(frame, FlatAtCutoff(bot()), cfg, "4h", symbol,
                                         exec_df=fine, exec_timeframe="1h")
            out[f"{bot.__name__}_{name}"] = {
                "net_realized": result.equity.iloc[-1] / cfg.initial_equity - 1.0,
                "closed_trades": len(result.trades),
                "reported_max_drawdown_pct": result.metrics["max_dd_pct"],
                "net_funding_on_capital": result.metrics["funding_pnl"] / cfg.initial_equity,
                "funding_issue": result.metrics["funding_issue"],
                "execution_stream": result.metrics["execution_stream"],
            }
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=Path("data/profitability-archive"))
    cache = parser.parse_args().cache
    output = {"start_inclusive": str(START), "end_exclusive": str(END), "results": {}}
    digests = {}
    with httpx.Client(timeout=30, follow_redirects=True, transport=httpx.HTTPTransport(retries=2)) as client:
        days = pd.date_range(START, END, freq="D", inclusive="left")
        cash, output["treasury_sha256"] = cash_benchmark(client, cache, days)
        output["cash_reference"] = cash.sum()
        with ThreadPoolExecutor(max_workers=6) as pool:
            def load(folder, stem):
                rows, hashes = monthly(pool, client, cache, folder, stem)
                digests.update(hashes)
                return rows

            def candles(folder, symbol, interval):
                bars, hashes = read_bars(pool, client, cache, folder, f"{symbol}-{interval}", interval)
                digests.update(hashes)
                return bars

            for symbol in SYMBOLS:
                prefix = "futures/um/monthly"
                raw = load(f"{prefix}/fundingRate/{symbol}", f"{symbol}-fundingRate")
                funding = align_funding(raw.loc[raw[0] != "calc_time"].set_axis(
                    ["calc_time", "funding_interval_hours", "last_funding_rate"], axis=1,
                ), START, END)
                spot = candles(f"spot/monthly/klines/{symbol}/4h", symbol, "4h")
                perp = candles(f"{prefix}/klines/{symbol}/4h", symbol, "4h")
                mark = candles(f"{prefix}/markPriceKlines/{symbol}/4h", symbol, "4h")
                funding["mark_price"] = mark.open.loc[funding.index]
                spot_prices = pd.concat([spot.open, pd.Series(spot.close.iloc[-1], index=[END])])
                perp_prices = pd.concat([perp.open, pd.Series(perp.close.iloc[-1], index=[END])])
                item = output["results"][symbol] = {
                    "funding_observations": len(funding),
                    "max_settlement_jitter_ms": (funding["instant"] - funding.index).abs().max()
                    / pd.Timedelta("1ms"),
                    "spot_buy_hold_gross": spot_prices.iloc[-1] / spot_prices.iloc[0] - 1,
                    "carry_base_14_9bps": summarize_carry(
                        spot_prices, perp_prices, funding.rate * funding.mark_price, cash, 14, 9,
                    ),
                    "carry_stress_25_20bps": summarize_carry(
                        spot_prices, perp_prices, funding.rate * funding.mark_price, cash, 25, 20,
                    ),
                }
                if symbol == "BTCUSDT":
                    fine = candles(f"{prefix}/klines/{symbol}/1h", symbol, "1h")
                    item["directional_controls"] = run_directional_controls(perp, fine, funding, symbol)
    output["binance_archive_sha256"] = sha256(json.dumps(digests, sort_keys=True).encode()).hexdigest()
    output["binance_archive_count"] = len(digests)
    print(json.dumps(output, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
