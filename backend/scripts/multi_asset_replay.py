"""Two-stage historical ETF research replay; no orders or venue connection."""

import argparse
import hashlib
from io import StringIO
import json
from pathlib import Path

import httpx
import numpy as np
import pandas as pd
import yfinance as yf

from scripts.hyperliquid_feature_panel import VIX_URL
from scripts.hyperliquid_leverage import CAPITAL, digest
from scripts.sp500_risk_overlay import OHLC, frozen_prices, history, price_rows, ruin_frequency

ASSETS = ("SPY", "QQQ", "IWM", "XLF", "XLU", "GLD", "TLT")
BENCHMARK = "^SP500TR"
REFERENCES = ("VIX", "BAA10Y", "^TNX", "^IRX")
WINDOWS = {
    "develop": ("2005-12-01", "2007-01-01", "2019-01-01",
                "d2644a6bae9ffcb2627bce1f588eced09cae55bce88de87f6664f2b800de56e5"),
    "test": ("2017-10-01", "2019-01-01", "2026-11-01",
             "4bf4a4b70faed65f5ed1b47004a7b60125da3b241bf07de880ee5ef53f915a52"),
}
RULES = {
    "momentum_126": (126, False, 1.),
    "momentum_252": (252, False, 1.),
    "macro_126": (126, True, 1.),
    "macro_126_levered": (126, True, 1.25),
}
COSTS = {"base": (.0005, .025), "stress": (.0015, .045)}
HURDLE, MAX_ADVERSE = .03, .30


def download(warmup, end):
    rows = {s: price_rows(history(s, warmup, end, OHLC if s in ASSETS else ["Close"]))
            for s in (*ASSETS, BENCHMARK)}
    for s in ("^TNX", "^IRX"):
        close = yf.Ticker(s).history(start=warmup, end=end, auto_adjust=False)["Close"]
        close.index = close.index.tz_localize(None)
        rows[s] = [close.index.strftime("%Y-%m-%d").tolist(), close.tolist()]
    with httpx.Client(follow_redirects=True, timeout=30) as client:
        cboe = client.get(VIX_URL).raise_for_status()
        fred = client.get("https://fred.stlouisfed.org/graph/fredgraph.csv", params={
            "id": "BAA10Y", "cosd": warmup, "coed": str(pd.Timestamp(end).date() - pd.Timedelta(days=1)),
        }).raise_for_status()
    for name, raw, date, column, fmt in (
        ("VIX", cboe.text, "DATE", "CLOSE", "%m/%d/%Y"),
        ("BAA10Y", fred.text, "observation_date", "BAA10Y", "%Y-%m-%d"),
    ):
        data = pd.read_csv(StringIO(raw))
        dates = pd.to_datetime(data[date], format=fmt)
        keep = (dates >= warmup) & (dates < end) & data[column].notna()
        rows[name] = [dates[keep].dt.strftime("%Y-%m-%d").tolist(), data.loc[keep, column].tolist()]
    return rows


def lagged_reference(rows, sessions, start, end, name):
    dates, values = rows
    dates = pd.to_datetime(dates, format="%Y-%m-%d")
    values = np.asarray(values, dtype=float)
    if (not len(dates) or not dates.is_unique or not dates.is_monotonic_increasing
            or dates.hasnans or dates[0] < pd.Timestamp(start) or dates[-1] >= pd.Timestamp(end)
            or values.shape != (len(dates),) or not np.isfinite(values).all()
            or (name == "VIX" and (values <= 0).any())):
        raise ValueError(f"{name}: invalid reference rows")
    # Keep separate source calendars and age the underlying observation, not the filled row.
    sampled = pd.DataFrame({"value": values, "source_date": dates}, index=dates)
    lag = sampled.reindex(sessions, method="ffill").shift(2)
    age = sessions - lag["source_date"]
    return lag["value"].where(age <= pd.Timedelta(days=7))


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
    features = pd.DataFrame({s: lagged_reference(rows[s], sessions, warmup, end, s)
                             for s in REFERENCES})
    features["yield_change"] = features["^TNX"].diff(63)
    book = sessions >= start
    if features.loc[book].isna().any().any():
        raise ValueError("missing or stale lagged macro reference")
    return benchmark, prices, features, book


def weights(prices, features, rule):
    values = np.full_like(prices, np.nan)
    months = features.index.to_period("M")
    rebalance = np.flatnonzero(~months.duplicated())
    if rule == "passive_spy":
        values[rebalance] = 0.
        values[rebalance, 0] = 1.
    elif rule == "equal_weight":
        values[rebalance] = 1 / len(ASSETS)
    else:
        lookback, macro, gross = RULES[rule]
        returns = pd.DataFrame(prices).pct_change(lookback, fill_method=None).shift()
        risk_off = (features["VIX"] >= 25) | (features["yield_change"] >= .5) | (features["BAA10Y"] >= 3)
        for i in rebalance[rebalance > lookback]:
            levels = returns.iloc[i].to_numpy()
            leaders = np.argsort(-levels, kind="stable")[:3]
            values[i] = 0.
            values[i, leaders[levels[leaders] > 0]] = gross / (6 if macro and risk_off.iloc[i] else 3)
    return values


def resize(equity, held, target_weights, fee):
    # Post-fee equity solves a monotone equation even when buying and selling together.
    left, right = 0., equity
    for _ in range(44):
        mid = (left + right) / 2
        if mid + fee * np.abs(mid * target_weights - held).sum() > equity:
            right = mid
        else:
            left = mid
    target = left * target_weights
    return target, fee * np.abs(target - held).sum()


def replay(prices, targets, sessions, bills, fee, spread):
    cash, units = CAPITAL, np.zeros(len(ASSETS))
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
        target = np.zeros(len(ASSETS)) if i == len(prices) - 1 else targets[i]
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


def summarize(curve, years):
    wealth = np.r_[CAPITAL, curve]
    prev = wealth[:-1]
    returns = np.divide(np.diff(wealth), prev, out=np.zeros_like(curve), where=prev > 0)
    return {
        "net": float(curve[-1] / CAPITAL - 1),
        "cagr": float((curve[-1] / CAPITAL) ** (1 / years) - 1),
        "conditional_50pct_drawdown_frequency": {str(b): ruin_frequency(returns, b, 252) for b in (20, 60)},
    }


def lower_bounds(curve, benchmark, sessions, years):
    monthly = np.r_[~sessions.to_period("M").duplicated(keep="last")]
    pair = np.column_stack((curve[monthly], benchmark[monthly])) / CAPITAL
    prev = np.vstack(([1., 1.], pair[:-1]))
    growth = np.divide(pair, prev, out=np.ones_like(pair), where=prev > 0)
    rng = np.random.default_rng(142)
    count = len(growth)
    bounds = {}
    for block in (3, 6):
        starts = rng.integers(count, size=(20_000, -(-count // block)))
        indices = (starts[:, :, None] + np.arange(block)) % count
        sampled = growth[indices.reshape(len(starts), -1)[:, :count]]
        cagr = sampled.prod(axis=1) ** (1 / years) - 1
        bounds[str(block)] = float(np.quantile(cagr[:, 0] - cagr[:, 1], .05))
    return bounds


def evaluate(rows, window, selected=None, development_eligible=True):
    bench, prices, macro, book = inputs(rows, window)
    sessions = bench.index[book]
    years = (sessions[-1] - sessions[0]).days / 365.2425
    benchmark = CAPITAL * (bench.loc[book] / bench.loc[book].iloc[0]).to_numpy()
    result = {"window": list(window[1:3]), "sessions": len(sessions), "years": years,
              "source_sha256": {s: digest(r) for s, r in rows.items()},
              "benchmark": summarize(benchmark, years) | {
                  "marked_drawdown": float((1 - benchmark / np.maximum.accumulate(benchmark)).max()),
              }}
    books = RULES if selected is None else (selected, "passive_spy", "equal_weight")
    result["books"] = {}
    for name in books:
        targets = weights(prices[:, 3], macro, name)[book]
        if np.isnan(targets[0]).any():
            raise ValueError(f"{name}: insufficient warm-up for the first trading session")
        if name == "passive_spy":
            targets[1:] = np.nan
        result["books"][name] = {}
        for scenario, (fee, spread) in COSTS.items():
            curve, risk = replay(prices[book], targets, sessions, macro["^IRX"].to_numpy()[book], fee, spread)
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


def select(result):
    stress = {name: book["stress"] for name, book in result["books"].items()}
    eligible = [n for n, b in stress.items() if not b["wiped"] and b["adverse_drawdown"] < MAX_ADVERSE]
    if eligible:
        return max(eligible, key=lambda n: stress[n]["cagr"]), True
    return min(stress, key=lambda n: stress[n]["adverse_drawdown"]), False


def code_digest():
    return digest({name: hashlib.sha256(Path(__file__).with_name(name).read_bytes()).hexdigest()
                   for name in (Path(__file__).name, "sp500_risk_overlay.py", "hyperliquid_leverage.py")})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=WINDOWS)
    parser.add_argument("--lock", type=Path, required=True, help="development selection and fingerprints")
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
        lock = {"winner": winner, "development_eligible": eligible, "code_sha256": code,
                "development_sha256": digest(result["source_sha256"])}
        if args.lock.exists():
            if json.loads(args.lock.read_text()) != lock:
                parser.error("existing development selection differs")
        else:
            with args.lock.open("x") as output:
                json.dump(lock, output, sort_keys=True)
    else:
        result = evaluate(rows, window, lock["winner"], lock["development_eligible"])
    if args.save_input:
        with args.save_input.open("x") as output:
            json.dump(rows, output, sort_keys=True, allow_nan=False)
    print(json.dumps(result | {"selection": lock}, indent=2, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
