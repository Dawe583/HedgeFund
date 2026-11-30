"""Chronological, paper-only replay of US equity factor ETF exposures."""

import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd

from scripts.hyperliquid_leverage import CAPITAL, digest
from scripts.multi_asset_replay import BENCHMARK, HURDLE, MAX_ADVERSE, lower_bounds, select
from scripts.sp500_risk_overlay import OHLC, cash_replay, frozen_prices, history, metrics, price_rows

FACTORS = ("VLUE", "MTUM", "USMV", "QUAL")
WINDOWS = {
    "develop": ("2014-01-01", "2019-01-01",
                "7d932a1e45637404e2460107ab0f09b33d74d8a28360533bdb9fdaa96416d995"),
    "test": ("2019-01-01", "2026-11-01",
             "e580bdfbc0cd7f0e69c390520710547917842fe629441331e2913049fac7cdd8"),
}
COSTS = {"base": .0005, "stress": .0015}


def roster(winner):
    return (*FACTORS, "SPY", BENCHMARK) if winner is None else (winner, "SPY", BENCHMARK)


def fixed_cost_curve(close, dates, fee):
    # Every bootstrap path has the same month count, so the round-trip cost is paid once.
    month, unique = pd.factorize(dates.to_period("M"))
    return CAPITAL * (close / close[0]) * ((1 - fee) / (1 + fee)) ** ((month + 1) / len(unique))


def evaluate(rows, window, winner=None, development_eligible=True):
    start, end, calendar = window
    if set(rows) != set(roster(winner)):
        raise ValueError("input roster does not match development or locked test")
    close = frozen_prices(rows[BENCHMARK], BENCHMARK, start, end, ["Close"])["Close"]
    dates = close.index
    if digest(dates.strftime("%Y-%m-%d").tolist()) != calendar:
        raise ValueError("benchmark calendar does not match frozen NYSE sessions")
    years = (dates[-1] - dates[0]).days / 365.2425
    benchmark = CAPITAL * (close / close.iloc[0]).to_numpy()
    index_metrics = metrics(np.repeat(benchmark[:, None], 3, axis=1), None, 252, 1)
    index_metrics["cagr"] = float((benchmark[-1] / CAPITAL) ** (1 / years) - 1)
    result = {
        "window": [start, end], "sessions": len(dates), "benchmark": index_metrics,
        "source_sha256": {s: digest(r) for s, r in rows.items()}, "books": {},
    }
    for symbol in roster(winner)[:-1]:
        prices = frozen_prices(rows[symbol], symbol, start, end, OHLC)
        if not prices.index.equals(dates):
            raise ValueError(f"{symbol}: missing or unexpected NYSE session")
        result["books"][symbol] = {}
        for name, fee in COSTS.items():
            marks, lows, paid = cash_replay(prices.to_numpy(), None, fee)
            stats = metrics(marks, lows, 252, 1)
            cagr = (1 + stats["net"]) ** (1 / years) - 1
            stats.update(cagr=cagr, excess_cagr=cagr - index_metrics["cagr"],
                         turnover_cost_usd=float(paid), financing_usd=0.,
                         wiped=bool((lows <= 0).any()))
            result["books"][symbol][name] = stats
            if symbol == winner and name == "stress":
                curve = fixed_cost_curve(prices["Close"].to_numpy(), dates, fee)
                bounds = lower_bounds(curve, benchmark, dates, years)
                stats["lower_95pct_excess_cagr"] = bounds
                result["cleared_historical_screen"] = (
                    development_eligible and not stats["wiped"]
                    and stats["adverse_drawdown"] < MAX_ADVERSE and min(bounds.values()) > HURDLE
                )
    return result


def code_digest():
    dependencies = (
        Path(__file__).name, "sp500_risk_overlay.py", "hyperliquid_leverage.py", "multi_asset_replay.py",
    )
    return digest({name: hashlib.sha256(Path(__file__).with_name(name).read_bytes()).hexdigest()
                   for name in dependencies})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=WINDOWS)
    parser.add_argument("--lock", required=True, type=Path)
    archive = parser.add_mutually_exclusive_group(required=True)
    archive.add_argument("--save-input", type=Path)
    archive.add_argument("--read-input", type=Path)
    args = parser.parse_args()
    code = code_digest()
    lock = winner = None
    if args.phase == "test":
        lock = json.loads(args.lock.read_text())
        if (lock.get("code_sha256") != code or lock.get("winner") not in FACTORS
                or type(lock.get("development_eligible")) is not bool):
            parser.error("invalid development lock or code changed since selection")
        winner = lock["winner"]
    if args.save_input and args.save_input.exists():
        parser.error("input archive already exists")
    start, end, _ = window = WINDOWS[args.phase]
    rows = json.loads(args.read_input.read_text()) if args.read_input else {
        s: price_rows(history(s, start, end, ["Close"] if s == BENCHMARK else OHLC))
        for s in roster(winner)
    }
    result = evaluate(rows, window, winner, lock["development_eligible"] if lock else True)
    if lock is None:
        best, eligible = select({"books": {s: result["books"][s] for s in FACTORS}})
        lock = {"winner": best, "development_eligible": eligible, "code_sha256": code,
                "development_sha256": digest(result["source_sha256"])}
        if args.lock.exists() and json.loads(args.lock.read_text()) != lock:
            parser.error("existing development selection differs")
    if args.save_input:
        with args.save_input.open("x") as output:
            json.dump(rows, output, sort_keys=True, allow_nan=False)
    if args.phase == "develop" and not args.lock.exists():
        with args.lock.open("x") as output:
            json.dump(lock, output, sort_keys=True)
    print(json.dumps(result | {"selection": lock}, indent=2, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
