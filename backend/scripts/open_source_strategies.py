"""Chronological evaluation of open-source GitHub trading strategies; paper/research only."""

import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd
import yfinance as yf

from scripts.hyperliquid_leverage import CAPITAL, digest
from scripts.multi_asset_replay import (
    ASSETS, BENCHMARK, COSTS, HURDLE, MAX_ADVERSE, WINDOWS,
    lagged_reference, lower_bounds, replay, select, summarize,
)
from scripts.sp500_risk_overlay import OHLC, frozen_prices, history, price_rows

REFERENCES = ("^IRX",)
RULES = (
    "pysystemtrade_ewmac",
    "keller_vaa",
    "quantjourney_vol_trend",
    "tsmom_moskowitz",
    "qc_ibs_trend",
)
VAA_OFFENSIVE = (0, 1, 2, 3, 5)  # SPY, QQQ, IWM, XLF, GLD
VAA_DEFENSIVE = (6, 4)           # TLT, XLU
IBS_ELIGIBLE = (0, 1, 2, 5)      # SPY, QQQ, IWM, GLD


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


def _ewmac_weights(close, rebalance):
    """Carver pysystemtrade multi-speed EWMAC(16/64, 64/256) with inverse-vol sizing."""
    df = pd.DataFrame(close)
    price_vol = df.diff().ewm(span=25, min_periods=25).std().replace(0., np.nan)
    f16 = ((df.ewm(span=16, min_periods=16).mean() - df.ewm(span=64, min_periods=64).mean())
           / price_vol * 4.10).clip(-20., 20.)
    f64 = ((df.ewm(span=64, min_periods=64).mean() - df.ewm(span=256, min_periods=200).mean())
           / price_vol * 1.87).clip(-20., 20.)
    forecast = (0.5 * (f16 + f64) * 1.08).clip(0., 20.).shift(1)
    ann_vol = (df.pct_change(fill_method=None).ewm(span=25, min_periods=25).std()
               * np.sqrt(252)).replace(0., np.nan).shift(1)
    out = np.full_like(close, np.nan)
    for i in rebalance:
        f, v = forecast.iloc[i].to_numpy(), ann_vol.iloc[i].to_numpy()
        if np.isnan(f).any() or np.isnan(v).any():
            continue
        raw = (f / 10.) * (0.15 / len(ASSETS)) / v
        gross = raw.sum()
        out[i] = raw / gross if gross > 1. else raw
    return out


def _vaa_weights(close, rebalance):
    """Keller & Keuning (2017) Vigilant Asset Allocation 13612W breadth momentum."""
    df = pd.DataFrame(close)
    score = (
        12 * df.pct_change(21, fill_method=None)
        + 4 * df.pct_change(63, fill_method=None)
        + 2 * df.pct_change(126, fill_method=None)
        + 1 * df.pct_change(252, fill_method=None)
    ).shift(1)
    out = np.full_like(close, np.nan)
    for i in rebalance:
        s = score.iloc[i].to_numpy()
        if np.isnan(s).any():
            continue
        w = np.zeros(len(ASSETS))
        if (s[list(VAA_OFFENSIVE)] > 0).all():
            best = max(VAA_OFFENSIVE, key=lambda idx: s[idx])
            w[best] = 1.
        else:
            best = max(VAA_DEFENSIVE, key=lambda idx: s[idx])
            if s[best] > 0:
                w[best] = 1.
        out[i] = w
    return out


def _vol_trend_weights(close, rebalance):
    """QuantJourney / Moreira-Muir SMA(50/200) trend basket scaled to 15% target vol."""
    df = pd.DataFrame(close)
    active = (df.rolling(50).mean() > df.rolling(200).mean()).shift(1)
    rets = df.pct_change(fill_method=None)
    out = np.full_like(close, np.nan)
    for i in rebalance:
        if i < 201:
            continue
        a = active.iloc[i].to_numpy(dtype=bool)
        w = np.zeros(len(ASSETS))
        n = int(a.sum())
        if n > 0:
            base = np.where(a, min(1. / n, 0.34), 0.)
            window = rets.iloc[i - 63:i].to_numpy()
            port_vol = float(np.std(window @ base, ddof=1) * np.sqrt(252))
            scale = min(0.15 / port_vol, 1.25) if port_vol > 0 else 0.
            w = base * scale
            if w.sum() > 1.25:
                w *= 1.25 / w.sum()
        out[i] = w
    return out


def _tsmom_weights(close, rebalance):
    """Moskowitz, Ooi & Pedersen (2012) long-only 12m volatility-scaled TSMOM."""
    df = pd.DataFrame(close)
    mom = df.pct_change(252, fill_method=None).shift(1)
    ann_vol = (df.pct_change(fill_method=None).ewm(span=60, min_periods=60).std()
               * np.sqrt(252)).replace(0., np.nan).shift(1)
    out = np.full_like(close, np.nan)
    for i in rebalance:
        m, v = mom.iloc[i].to_numpy(), ann_vol.iloc[i].to_numpy()
        if np.isnan(m).any() or np.isnan(v).any():
            continue
        raw = np.where(m > 0, (0.15 / len(ASSETS)) / v, 0.)
        gross = raw.sum()
        out[i] = raw / gross if gross > 1. else raw
    return out


def _ibs_trend_weights(prices):
    """QuantConnect LEAN IBS mean reversion gated by Close > SMA(200), daily."""
    high, low, close = prices[:, 1], prices[:, 2], prices[:, 3]
    span = high - low
    ibs = np.where(span > 0, (close - low) / np.where(span > 0, span, 1.), 0.5)
    sma200 = pd.DataFrame(close).rolling(200).mean().to_numpy()
    out = np.full_like(close, np.nan)
    held = np.zeros(len(ASSETS), dtype=bool)
    for i in range(201, len(close)):
        prev_c, prev_sma, prev_ibs = close[i - 1], sma200[i - 1], ibs[i - 1]
        if np.isnan(prev_sma).any():
            continue
        for idx in IBS_ELIGIBLE:
            if not held[idx]:
                if prev_c[idx] > prev_sma[idx] and prev_ibs[idx] < 0.25:
                    held[idx] = True
            elif prev_ibs[idx] > 0.75 or prev_c[idx] <= prev_sma[idx]:
                held[idx] = False
        w = np.zeros(len(ASSETS))
        for idx in IBS_ELIGIBLE:
            if held[idx]:
                w[idx] = 1. / len(IBS_ELIGIBLE)
        out[i] = w
    return out


def weights(prices, sessions, rule):
    close = prices[:, 3]
    months = sessions.to_period("M")
    rebalance = np.flatnonzero(~months.duplicated())
    if rule == "passive_spy":
        out = np.full_like(close, np.nan)
        out[rebalance] = 0.
        out[rebalance, 0] = 1.
        return out
    if rule == "equal_weight":
        out = np.full_like(close, np.nan)
        out[rebalance] = 1. / len(ASSETS)
        return out
    if rule == "pysystemtrade_ewmac":
        return _ewmac_weights(close, rebalance)
    if rule == "keller_vaa":
        return _vaa_weights(close, rebalance)
    if rule == "quantjourney_vol_trend":
        return _vol_trend_weights(close, rebalance)
    if rule == "tsmom_moskowitz":
        return _tsmom_weights(close, rebalance)
    if rule == "qc_ibs_trend":
        return _ibs_trend_weights(prices)
    raise ValueError(f"unknown strategy rule: {rule}")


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
        books = (*RULES, "passive_spy", "equal_weight")
    else:
        books = (selected, "passive_spy", "equal_weight")
    for name in books:
        targets = weights(prices, bench.index, name)[book]
        if np.isnan(targets[0]).any():
            raise ValueError(f"{name}: insufficient warm-up for the first trading session")
        if name == "passive_spy":
            targets[1:] = np.nan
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
