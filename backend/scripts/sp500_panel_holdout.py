"""Run the frozen, paper-only prospective S&P 500 panel test."""

import argparse
from datetime import UTC, datetime
import json
from pathlib import Path
import time

import httpx
import numpy as np
import pandas as pd
import yfinance as yf

from scripts.hyperliquid_feature_panel import (
    asof_features, build_panel, decode_reference, decode_tape, download_vix, reference_releases,
)
from scripts.hyperliquid_leverage import BAR, CAPITAL, digest, fetch_tape, ms, replay, ruin_frequency

START, END = "2026-12-07", "2027-06-07"
VENUE_START, REFERENCE_START = "2026-11-29", "2026-11-26"
XNYS_SHA256 = "8a53eb5669eb54f317a1f6010884f1a362e31d5ec9980821e1e486cc05a7244b"
TRIALS = ("funding", "volatility", "cross_market")
SCENARIOS = {"base": 14, "stress": 47}
HURDLE = .03


def download_inputs():
    cash = {}
    for name, symbol in (("sp500", "^GSPC"), ("benchmark", "^SP500TR")):
        close = yf.Ticker(symbol).history(start=REFERENCE_START, end=END, auto_adjust=False)["Close"]
        cash[name] = [close.index.strftime("%Y-%m-%d").tolist(), close.tolist()]
    vix = download_vix(REFERENCE_START, END)
    vix = vix.loc[vix.index.strftime("%Y-%m-%d").isin(cash["sp500"][0])]
    cash["vix"] = [vix.index.strftime("%Y-%m-%d").tolist(), vix.tolist()]
    with httpx.Client(timeout=30, event_hooks={"request": [lambda _: time.sleep(2.5)]}) as client:
        tape = fetch_tape(client, "xyz:SP500", ms(VENUE_START), ms(END))
    return cash | {"venue": [tape.time.tolist(), tape.ohlcv.tolist(), tape.funding.tolist()]}


def exposures(panel):
    required = panel[["venue_funding_24h_bps", "venue_realized_vol_24h_pct",
                      "sp500_return_5_sessions_pct", "vix_close"]]
    if not np.isfinite(required.to_numpy()).all():
        raise ValueError("required feature missing at one or more decisions")
    return {
        "baseline": np.ones(len(panel)),
        "funding": np.where(required["venue_funding_24h_bps"].round(12) > 3, .5, 1.),
        "volatility": np.where(required["venue_realized_vol_24h_pct"].round(12) > 1, .5, 1.),
        "cross_market": np.where((required["sp500_return_5_sessions_pct"] < 0)
                                 & (required["vix_close"] >= 20), .5, 1.),
    }


def changes(wealth):
    after, before = wealth[1:], wealth[:-1]
    return np.divide(after - before, before, out=np.zeros_like(after), where=before > 0)


def cagr(weekly):
    with np.errstate(divide="ignore"):
        return np.expm1(np.log1p(weekly).mean(axis=-1) * (365.2425 / 7))


def compare(weekly, benchmark):
    """Paired weekly samples; lower bounds corrected across the frozen candidates."""
    rng = np.random.default_rng(20261207)
    n = len(benchmark)
    results = {name: {} for name in TRIALS}
    for block in (2, 4):
        starts = rng.integers(n, size=(20_000, -(-n // block)))
        indices = ((starts[..., None] + np.arange(block)) % n).reshape(20_000, -1)[:, :n]
        index_cagr = cagr(benchmark[indices])
        for name in TRIALS:
            delta = cagr(weekly[name][indices]) - index_cagr
            results[name][str(block)] = float(np.quantile(delta, .05 / len(TRIALS)))
    return results


def score(book):
    curve = np.r_[CAPITAL, book.marks.ravel()]
    peaks = np.maximum.accumulate(curve)
    marked = float(np.max(1 - curve / peaks))
    adverse = float(max(marked, np.max(1 - book.worst / peaks[2::3])))
    daily = changes(np.r_[CAPITAL, book.marks[5::6, -1]])
    weekly = changes(np.r_[CAPITAL, book.marks[41::42, -1]])
    return weekly, {
        "net": float(book.marks[-1, -1] / CAPITAL - 1),
        "annualized": float(cagr(weekly)),
        "mark_drawdown": marked,
        "adverse_drawdown": adverse,
        "wiped": book.wiped,
        "funding_usd": book.funding,
        "turnover_cost_usd": book.costs,
        "conditional_ruin_frequency": {str(n): ruin_frequency(daily, n) for n in (7, 14)},
    }


def evaluate(inputs):
    tape = decode_tape(inputs["venue"], VENUE_START, END)
    sp500, vix, benchmark = [decode_reference(inputs[key], XNYS_SHA256, key)
                             for key in ("sp500", "vix", "benchmark")]
    start, end = pd.Timestamp(START, tz="UTC"), pd.Timestamp(END, tz="UTC")
    decisions = pd.date_range(start + pd.Timedelta(hours=4), end, freq="D", inclusive="left")
    candidate_exposures = exposures(build_panel(decisions, tape, sp500, vix))
    endpoints = pd.date_range(start, end, freq="7D")
    benchmark_marks = asof_features(
        endpoints, reference_releases(benchmark, "close"), pd.Timedelta(days=5),
    )["close"].to_numpy()
    if not np.isfinite(benchmark_marks).all():
        raise ValueError("missing total-return benchmark at one or more endpoints")
    benchmark_weekly = changes(benchmark_marks)
    benchmark_annual = float(cagr(benchmark_weekly))
    decisions_ms = decisions.as_unit("ms").asi8
    results = {}
    for scenario, rate in SCENARIOS.items():
        weekly, metrics = {}, {}
        for name, sizing in candidate_exposures.items():
            signal = np.zeros(len(tape.time))
            signal[np.searchsorted(tape.time, decisions_ms)] = sizing
            book = replay(tape, signal, ms(START), CAPITAL, 1, rate / 10_000)
            weekly[name], metrics[name] = score(book)
            metrics[name]["annualized_excess_vs_index"] = metrics[name]["annualized"] - benchmark_annual
            metrics[name]["reduced_exposure_days"] = int(np.count_nonzero(sizing < 1))
        if scenario == "stress":
            bounds = compare(weekly, benchmark_weekly)
            for name in TRIALS:
                run = metrics[name]
                run["annualized_excess_lower_bounds"] = bounds[name]
                run["cleared_gate"] = (min(bounds[name].values()) > HURDLE
                                       and run["annualized"] > metrics["baseline"]["annualized"]
                                       and not run["wiped"] and run["adverse_drawdown"] < .25)
        results[scenario] = metrics
    return {
        "window": [START, END],
        "source_sha256": {key: digest(inputs[key]) for key in ("venue", "sp500", "vix", "benchmark")},
        "benchmark": {"net": float(benchmark_marks[-1] / benchmark_marks[0] - 1),
                      "annualized": benchmark_annual},
        "scenarios": results,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    archive = parser.add_mutually_exclusive_group()
    archive.add_argument("--save-input", type=Path)
    archive.add_argument("--read-input", type=Path)
    args = parser.parse_args()
    if datetime.now(UTC).date().isoformat() < END:
        parser.exit(2, f"Holdout is sealed until {END} 00:00 UTC; no data read.\n")
    inputs = json.loads(args.read_input.read_text()) if args.read_input else download_inputs()
    output = evaluate(inputs)
    if args.save_input:
        with args.save_input.open("x") as stream:
            json.dump(inputs, stream, allow_nan=False, separators=(",", ":"))
    print(json.dumps(output, allow_nan=False, indent=2))


if __name__ == "__main__":
    main()
