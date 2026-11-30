"""Paper-only S&P 500 overlay; see docs/research/sp500-risk-overlay-protocol.md."""

import argparse
import hashlib
import json
from pathlib import Path
import time

import httpx
import numpy as np
import pandas as pd
import yfinance as yf

from scripts.hyperliquid_leverage import (
    BAR, CAPITAL, DAY, Tape, digest, fetch_tape, ms, replay, resize,
)

WINDOW = ("2007-01-01", "2026-01-01")
VENUE_WINDOW = ("2026-11-01", "2026-11-29")
SPY_START = "2006-01-01"
VENUE_SPY_START = "2025-01-01"
HISTORICAL_SESSIONS = "08a9a1dd4f0d5a389909aa8f54ecb1d1267e766b3c4c56bdbc176b0a05fb586f"
VENUE_SESSIONS = "6cb821a1137896721b17e6ba6d65a81ce16e3a636e2d1f6672fe21f8aa5c9f5c"
LOOKBACK = 200
OHLC = ["Open", "High", "Low", "Close"]
SCENARIOS = {"base": (5, 14), "stress": (15, 47)}


def history(symbol, start, end, columns):
    raw = yf.Ticker(symbol).history(start=start, end=end, auto_adjust=True)
    if raw.empty:
        raise ValueError(f"{symbol}: missing daily history")
    frame = raw[columns].copy()
    frame.index = frame.index.tz_localize(None).normalize()
    return validate_prices(frame, symbol, start, end)


def validate_prices(frame, symbol, start, end):
    values = frame.to_numpy()
    if (frame.empty or not frame.index.is_unique or not frame.index.is_monotonic_increasing
            or frame.index.min() < pd.Timestamp(start)
            or frame.index.max() >= pd.Timestamp(end)
            or not np.isfinite(values).all() or (values <= 0).any()):
        raise ValueError(f"{symbol}: invalid dated prices")
    if frame.columns.tolist() == OHLC:
        o, h, low, c = values.T
        # Yahoo adjusts Close separately, which can move a tied value by a few ulps.
        tolerance = 1 + 8 * np.finfo(float).eps
        if (low > np.minimum(o, c) * tolerance).any() or (h * tolerance < np.maximum(o, c)).any():
            raise ValueError(f"{symbol}: inconsistent OHLC")
    return frame


def price_rows(frame):
    return [frame.index.strftime("%Y-%m-%d").tolist(), frame.to_numpy().tolist()]


def frozen_prices(rows, symbol, start, end, columns):
    dates, values = rows
    values = np.asarray(values, dtype=float)
    if values.shape != (len(dates), len(columns)):
        raise ValueError(f"{symbol}: archive needs one complete price row per session")
    frame = pd.DataFrame(values, index=pd.to_datetime(dates, format="%Y-%m-%d"),
                         columns=columns)
    return validate_prices(frame, symbol, start, end)


def frozen_tape(rows):
    start, end = map(ms, VENUE_WINDOW)
    timestamps, prices, funding = (np.array(row) for row in rows)
    bars = (end - start) // BAR
    if (not np.array_equal(timestamps, np.arange(start, end, BAR))
            or prices.shape != (bars, 5) or funding.shape != (bars, 4)
            or not np.isfinite(prices).all() or not np.isfinite(funding).all()):
        raise ValueError("archive has invalid Hyperliquid prices, funding or timestamps")
    o, h, low, c, v = prices.T
    if ((low <= 0).any() or (v < 0).any() or (low > np.minimum(o, c)).any()
            or (h < np.maximum(o, c)).any()):
        raise ValueError("archive has inconsistent Hyperliquid OHLCV")
    return Tape(timestamps, prices, funding)


def session_digest(dates):
    return digest(dates.strftime("%Y-%m-%d").tolist())


def exposures(close, dates):
    """Signal at the last completed session strictly before a trade date."""
    last = close.index.searchsorted(dates, side="left") - 1
    if (last < LOOKBACK - 1).any() or (
        dates - close.index[last] > pd.Timedelta(days=7)
    ).any():
        raise ValueError("insufficient or stale SPY signal history")
    average = close.rolling(LOOKBACK).mean()
    return np.where(close.to_numpy()[last] >= average.to_numpy()[last], 1., .5)


def cash_replay(prices, target, rate):
    cash, units, fees = CAPITAL, 0., 0.
    marks = np.zeros((len(prices), 3))
    worst = np.zeros(len(prices))
    for i, (o, _, low, c) in enumerate(prices):
        opening = cash + units * o
        before = cash + units * c
        adverse = cash + units * low
        current = units * c
        if i == len(prices) - 1:
            notional, cost = 0., current * rate
        elif target is not None or i == 0:
            notional, cost = resize(before, current, target[i] if target is not None else 1., rate)
        else:
            notional, cost = current, 0.
        cash -= notional - current + cost
        units = notional / c
        fees += cost
        marks[i] = opening, before, before - cost
        worst[i] = min(adverse, before - cost)
    return marks, worst, fees


def ruin_frequency(returns, block, horizon):
    rng = np.random.default_rng(14)
    starts = rng.integers(len(returns), size=(2000, -(-horizon // block)))
    indices = (starts[:, :, None] + np.arange(block)) % len(returns)
    paths = np.cumprod(1 + returns[indices.reshape(2000, -1)[:, :horizon]], axis=1)
    peaks = np.maximum.accumulate(np.maximum(paths, 1), axis=1)
    return float((paths <= .5 * peaks).any(axis=1).mean())


def metrics(marks, worst, horizon, bars_per_day, open_marks=1):
    curve = np.r_[CAPITAL, marks.ravel()]
    peaks = np.maximum.accumulate(curve)
    daily = np.r_[CAPITAL, marks[bars_per_day - 1::bars_per_day, -1]]
    returns = np.divide(np.diff(daily), daily[:-1], out=np.zeros(len(daily) - 1),
                        where=daily[:-1] > 0)
    drawdown = float(max(1 - curve / peaks))
    return {
        "net": float(curve[-1] / CAPITAL - 1),
        "mark_drawdown": drawdown,
        "adverse_drawdown": None if worst is None else max(
            drawdown, float(max(1 - worst / peaks[open_marks::3]))
        ),
        "conditional_ruin_frequency": {str(b): ruin_frequency(returns, b, horizon) for b in (7, 14)},
    }


def historical(spy, index):
    test = spy.loc[spy.index >= WINDOW[0]]
    if session_digest(spy.index) != HISTORICAL_SESSIONS or not test.index.equals(index.index):
        raise ValueError("SPY or S&P 500 Total Return sessions do not match the frozen NYSE calendar")
    target = exposures(spy["Close"], test.index)
    years = (test.index[-1] - test.index[0]).days / 365.2425

    def summarize(marks, worst, fees):
        result = metrics(marks, worst, 252, 1)
        return result | {"cagr": (1 + result["net"]) ** (1 / years) - 1, "turnover_cost_usd": fees}

    equity = CAPITAL * index["Close"].to_numpy() / index["Close"].iloc[0]
    benchmark = summarize(np.repeat(equity[:, None], 3, axis=1), None, 0.)
    runs = {}
    for name, (bps, _) in SCENARIOS.items():
        overlay = summarize(*cash_replay(test.to_numpy(), target, bps / 10_000))
        passive = summarize(*cash_replay(test.to_numpy(), None, bps / 10_000))
        excess_pp = 100 * (overlay["cagr"] - benchmark["cagr"])
        runs[name] = {"overlay": overlay, "passive_spy": passive, "excess_cagr_pp": excess_pp}
    stress = runs["stress"]
    return {
        "window": WINDOW,
        "sessions": len(test),
        "half_exposure_sessions": int((target[:-1] == .5).sum()),
        "source_sha256": {"SPY": digest(price_rows(spy)), "^SP500TR": digest(price_rows(index))},
        "benchmark": benchmark,
        "runs": runs,
        "passes_stress_hurdle": stress["excess_cagr_pp"] >= 3 and (
            stress["overlay"]["adverse_drawdown"] <= stress["passive_spy"]["adverse_drawdown"]
        ),
    }


def venue(spy, tape):
    if session_digest(spy.index) != VENUE_SESSIONS:
        raise ValueError("SPY sessions do not match the frozen NYSE calendar")
    trade = tape.time % DAY == BAR
    dates = pd.to_datetime(tape.time[trade], unit="ms").normalize()
    signal = np.zeros(len(tape.time))
    signal[trade] = exposures(spy["Close"], dates)
    runs = {}
    for name, (_, bps) in SCENARIOS.items():
        runs[name] = {}
        for label, target in (("overlay", signal), ("passive_perp", np.ones(len(signal)))):
            sleeve = replay(tape, target, ms(VENUE_WINDOW[0]), CAPITAL, 1, bps / 10_000)
            runs[name][label] = metrics(sleeve.marks, sleeve.worst, 365, 6, open_marks=2) | {
                "turnover_cost_usd": sleeve.costs, "funding_usd": sleeve.funding,
                "wiped": sleeve.wiped,
            }
    return {
        "window": VENUE_WINDOW,
        "half_exposure_days": int((signal == .5).sum()),
        "source_sha256": {"SPY": digest(price_rows(spy)), "xyz:SP500": tape.digest()},
        "runs": runs,
    }


def input_rows(phase):
    if phase == "historical":
        spy = history("SPY", SPY_START, WINDOW[1], OHLC)
        index = history("^SP500TR", *WINDOW, ["Close"])
        return {"SPY": price_rows(spy), "^SP500TR": price_rows(index)}
    spy = history("SPY", VENUE_SPY_START, VENUE_WINDOW[1], OHLC)
    with httpx.Client(timeout=30, event_hooks={"request": [lambda _: time.sleep(2.5)]}) as client:
        tape = fetch_tape(client, "xyz:SP500", *map(ms, VENUE_WINDOW))
    return {"SPY": price_rows(spy), "xyz:SP500": [
        tape.time.tolist(), tape.ohlcv.tolist(), tape.funding.tolist(),
    ]}


def run(phase, rows):
    if phase == "historical":
        spy = frozen_prices(rows["SPY"], "SPY", SPY_START, WINDOW[1], OHLC)
        index = frozen_prices(rows["^SP500TR"], "^SP500TR", *WINDOW, ["Close"])
        result = historical(spy, index)
    else:
        spy = frozen_prices(rows["SPY"], "SPY", VENUE_SPY_START, VENUE_WINDOW[1], OHLC)
        result = venue(spy, frozen_tape(rows["xyz:SP500"]))
    result["code_sha256"] = {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest()
        for path in (Path(__file__), Path(__file__).with_name("hyperliquid_leverage.py"))
    }
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("historical", "venue"))
    archive = parser.add_mutually_exclusive_group()
    archive.add_argument("--save-input", type=Path, help="archive exact source rows to a new JSON file")
    archive.add_argument("--read-input", type=Path, help="replay archived JSON without network access")
    args = parser.parse_args()
    rows = json.loads(args.read_input.read_text()) if args.read_input else input_rows(args.phase)
    result = run(args.phase, rows)
    if args.save_input:
        with args.save_input.open("x", encoding="utf-8") as output:
            json.dump(rows, output, separators=(",", ":"), allow_nan=False)
    print(json.dumps(result, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
