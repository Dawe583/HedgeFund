"""Chronological evaluation of SPY turn-of-month and SPY/QQQ uptrend dip-buying; paper/research only."""

import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd
import yfinance as yf

from scripts.hyperliquid_leverage import CAPITAL, digest
from scripts.multi_asset_replay import (
    BENCHMARK, COSTS, HURDLE, MAX_ADVERSE, WINDOWS,
    lagged_reference, lower_bounds, resize, select, summarize,
)
from scripts.sp500_risk_overlay import OHLC, frozen_prices, history, price_rows

ASSETS = ("SPY", "QQQ")
REFERENCES = ("^IRX",)
RULES = (
    "spy_tom_cash",
    "spy_tom_overlay",
    "spy_qqq_rsi2_dip",
    "spy_qqq_dip_overlay",
)


def download(warmup, end):
    rows = {s: price_rows(history(s, warmup, end, OHLC if s in ASSETS else ["Close"]))
            for s in (*ASSETS, BENCHMARK)}
    close = yf.Ticker("^IRX").history(start=warmup, end=end, auto_adjust=False)["Close"]
    close.index = close.index.tz_localize(None)
    rows["^IRX"] = [close.index.strftime("%Y-%m-%d").tolist(), close.tolist()]
    return rows


def inputs(rows, window):
    warmup, start, end, calendar_hash = window
    if set(rows) != {*ASSETS, BENCHMARK, *REFERENCES}:
        raise ValueError("archive source roster does not match protocol")
    benchmark = frozen_prices(rows[BENCHMARK], BENCHMARK, warmup, end, ["Close"])["Close"]
    sessions = benchmark.index
    if digest(sessions.strftime("%Y-%m-%d").tolist()) != calendar_hash:
        raise ValueError("benchmark calendar does not match frozen NYSE sessions")
    funds = [frozen_prices(rows[s], s, warmup, end, OHLC) for s in ASSETS]
    if any(not s.index.equals(sessions) for s in funds):
        raise ValueError("fund calendar does not match frozen NYSE sessions")
    prices = np.stack([s.to_numpy() for s in funds], axis=-1)
    bills = lagged_reference(rows["^IRX"], sessions, warmup, end, "^IRX")
    book = sessions >= start
    if bills.loc[book].isna().any():
        raise ValueError("missing or stale lagged Treasury bill reference")
    return benchmark, prices, bills, book


def _wilder_rsi(close_df, period=2):
    delta = close_df.diff()
    gain = delta.clip(lower=0.)
    loss = (-delta).clip(lower=0.)
    avg_gain = gain.ewm(alpha=1. / period, min_periods=period, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1. / period, min_periods=period, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0., np.nan)
    rsi = 100. - 100. / (1. + rs)
    return rsi.where(avg_loss > 0, np.where(avg_gain > 0, 100., 50.))


def _tom_hold_mask(sessions):
    """Hold from close of day -2 through close of day +3 (captures [-1, +1, +2, +3] sessions)."""
    months = sessions.to_period("M")
    n = len(sessions)
    # Position within month from start (1-based) and from end (1 = last session of month).
    day_in_month = np.zeros(n, dtype=int)
    days_left = np.zeros(n, dtype=int)
    pos = 0
    for i in range(n):
        pos = 1 if i == 0 or months[i] != months[i - 1] else pos + 1
        day_in_month[i] = pos
    rem = 0
    for i in range(n - 1, -1, -1):
        rem = 1 if i == n - 1 or months[i] != months[i + 1] else rem + 1
        days_left[i] = rem
    # Target held after close of session i: enter at close of day -2 (days_left == 2),
    # stay long on day -1 (days_left == 1) and days +1, +2, exit at close of day +3.
    return (days_left <= 2) | (day_in_month <= 2)


def _dip_state(close):
    """Strictly causal Connors RSI(2) < 10 entry in Close > SMA(200) uptrend, exit on Close > SMA(5)."""
    df = pd.DataFrame(close)
    sma200 = df.rolling(200).mean().to_numpy()
    sma5 = df.rolling(5).mean().to_numpy()
    rsi2 = _wilder_rsi(df, period=2).to_numpy()
    state = np.full((len(close), len(ASSETS)), np.nan)
    held = np.zeros(len(ASSETS), dtype=bool)
    for i in range(201, len(close)):
        pc, p200, p5, prsi = close[i - 1], sma200[i - 1], sma5[i - 1], rsi2[i - 1]
        if np.isnan(p200).any() or np.isnan(p5).any() or np.isnan(prsi).any():
            continue
        for idx in range(len(ASSETS)):
            if not held[idx]:
                if pc[idx] > p200[idx] and prsi[idx] < 10.:
                    held[idx] = True
            elif pc[idx] > p5[idx] or pc[idx] <= p200[idx]:
                held[idx] = False
        state[i] = held.astype(float)
    return state, sma200


def weights(prices, sessions, rule):
    close = prices[:, 3]
    out = np.full_like(close, np.nan)
    if rule == "passive_spy":
        out[0] = [1., 0.]
        return out
    if rule == "spy_tom_cash":
        hold = _tom_hold_mask(sessions)
        out[:, 0] = hold.astype(float)
        out[:, 1] = 0.
        return out
    if rule == "spy_tom_overlay":
        hold = _tom_hold_mask(sessions)
        out[:, 0] = np.where(hold, 1.25, 1.0)
        out[:, 1] = 0.
        return out
    if rule == "spy_qqq_rsi2_dip":
        state, _ = _dip_state(close)
        return 0.5 * state
    if rule == "spy_qqq_dip_overlay":
        state, sma200 = _dip_state(close)
        for i in range(201, len(close)):
            if np.isnan(state[i]).any() or np.isnan(sma200[i - 1, 0]):
                continue
            spy_core = 1.0 if close[i - 1, 0] > sma200[i - 1, 0] else 0.5
            out[i] = [spy_core, 0.25 * state[i, 1]]
        return out
    raise ValueError(f"unknown strategy rule: {rule}")


def replay(prices, targets, sessions, bills, fee, spread):
    n_assets = prices.shape[2]
    cash, units = CAPITAL, np.zeros(n_assets)
    curve = np.zeros(len(sessions))
    fees = financing = peak_drawdown = adverse_drawdown = 0.
    peak, wiped = CAPITAL, False
    gaps = np.diff(sessions.to_numpy(dtype="datetime64[D]")).astype(int)
    for i, (opening, _, low, close) in enumerate(prices):
        if i and cash < 0:
            interest = -cash * (max(bills[i - 1], 0.) / 100 + spread) * gaps[i - 1] / 365
            cash -= interest
            financing += interest
        open_nav = cash + units @ opening
        peak = max(peak, open_nav)
        trough_assets, held = units @ low, units * close
        adverse = cash + trough_assets
        if cash < 0 and adverse <= .25 * trough_assets:
            wiped = True
            peak_drawdown = adverse_drawdown = 1.
            break
        closing = cash + held.sum()
        peak_drawdown = max(peak_drawdown, 1 - min(open_nav, closing) / peak)
        adverse_drawdown = max(adverse_drawdown, 1 - adverse / peak)
        peak = max(peak, closing)
        target = np.zeros(n_assets) if i == len(prices) - 1 else targets[i]
        if not np.isnan(target).all():
            notional, paid = resize(closing, held, target, fee)
            cash = closing - notional.sum() - paid
            units = notional / close
            fees += paid
            closing -= paid
        curve[i] = closing
        peak_drawdown = max(peak_drawdown, 1 - closing / peak)
    return curve, {
        "fees_usd": float(fees), "financing_usd": float(financing), "wiped": wiped,
        "marked_drawdown": float(peak_drawdown),
        "adverse_drawdown": float(max(adverse_drawdown, peak_drawdown)),
    }


def evaluate(rows, window, selected=None, development_eligible=True, disclose_all=False):
    bench, prices, bills, book = inputs(rows, window)
    sessions = bench.index[book]
    years = (sessions[-1] - sessions[0]).days / 365.2425
    benchmark = CAPITAL * (bench.loc[book] / bench.loc[book].iloc[0]).to_numpy()
    result = {
        "window": list(window[1:3]),
        "sessions": len(sessions),
        "years": years,
        "source_sha256": {s: digest(r) for s, r in rows.items()},
        "benchmark": summarize(benchmark, years) | {
            "marked_drawdown": float((1 - benchmark / np.maximum.accumulate(benchmark)).max()),
        },
        "books": {},
    }
    if selected is None:
        books = RULES
    elif disclose_all:
        books = (*RULES, "passive_spy")
    else:
        books = (selected, "passive_spy")
    for name in books:
        targets = weights(prices, bench.index, name)[book]
        if name == "passive_spy":
            targets = np.full((len(sessions), len(ASSETS)), np.nan)
            targets[0] = [1., 0.]
        if np.isnan(targets[0]).any():
            raise ValueError(f"{name}: insufficient warm-up for the first trading session")
        result["books"][name] = {}
        for scenario, (fee, spread) in COSTS.items():
            curve, risk = replay(prices[book], targets, sessions, bills.to_numpy()[book], fee, spread)
            stats = summarize(curve, years) | risk
            stats["excess_cagr"] = stats["cagr"] - result["benchmark"]["cagr"]
            if name == selected and scenario == "stress":
                stats["lower_95pct_excess_cagr"] = lower_bounds(curve, benchmark, sessions, years)
                result["cleared_historical_screen"] = bool(
                    development_eligible and not risk["wiped"] and risk["adverse_drawdown"] < MAX_ADVERSE
                    and min(stats["lower_95pct_excess_cagr"].values()) > HURDLE
                )
            result["books"][name][scenario] = stats
    return result


def code_digest():
    return digest({
        name: hashlib.sha256(Path(__file__).with_name(name).read_bytes()).hexdigest()
        for name in (Path(__file__).name, "multi_asset_replay.py", "sp500_risk_overlay.py", "hyperliquid_leverage.py")
    })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=WINDOWS)
    parser.add_argument("--lock", type=Path, required=True, help="development selection and fingerprints")
    parser.add_argument("--disclose-all", action="store_true",
                        help="on test phase, also report non-selected rules for diagnostic disclosure only")
    archive = parser.add_mutually_exclusive_group(required=True)
    archive.add_argument("--save-input", type=Path)
    archive.add_argument("--read-input", type=Path)
    args = parser.parse_args()
    code = code_digest()
    lock = None
    if args.phase == "test":
        lock = json.loads(args.lock.read_text())
        if (lock["code_sha256"] != code or lock["winner"] not in RULES
                or type(lock["development_eligible"]) is not bool):
            parser.error("invalid development lock or code changed since selection")
    warmup, _, end, _ = window = WINDOWS[args.phase]
    if args.save_input and args.save_input.exists():
        parser.error("input archive already exists")
    rows = json.loads(args.read_input.read_text()) if args.read_input else download(warmup, end)
    if lock is None:
        result = evaluate(rows, window)
        winner, eligible = select(result)
        lock = {
            "winner": winner,
            "development_eligible": eligible,
            "code_sha256": code,
            "development_sha256": digest(result["source_sha256"]),
        }
        if args.lock.exists():
            if json.loads(args.lock.read_text()) != lock:
                parser.error("existing development selection differs")
        else:
            with args.lock.open("x") as output:
                json.dump(lock, output, sort_keys=True)
    else:
        result = evaluate(rows, window, lock["winner"], lock["development_eligible"],
                          disclose_all=args.disclose_all)
    if args.save_input:
        with args.save_input.open("x") as output:
            json.dump(rows, output, sort_keys=True, allow_nan=False)
    print(json.dumps(result | {"selection": lock}, indent=2, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
