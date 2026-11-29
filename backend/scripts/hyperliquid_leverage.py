"""Read-only Hyperliquid research replay; see docs/research/hyperliquid-leverage-protocol.md."""

import argparse
from dataclasses import dataclass
from datetime import UTC, datetime
import hashlib
import json
from pathlib import Path
import time

import httpx
import numpy as np

INFO_URL = "https://api.hyperliquid.xyz/info"
HOUR = 3_600_000
BAR = 4 * HOUR
DAY = 24 * HOUR
PRIMARY = {"xyz:SP500": 1 / 6, "xyz:XYZ100": 1 / 6, "xyz:NVDA": 1 / 6,
           "xyz:TSLA": 1 / 6, "xyz:GOLD": 1 / 3}
RULES = ("trend", "breakout", "reversion")
LEVERAGE = (1, 2, 3, 5)
WINDOWS = {"development": ("2026-05-01", "2026-08-01"),
           "holdout": ("2026-08-01", "2026-11-01")}
WARMUP_START = "2026-04-01"
REGISTERED_SELECTION_SHA256 = "7b2486741adefcf37d33b9676300a68f86831815810f97d10a8d3d184e99235b"
MAINTENANCE = .05
MAX_DRAWDOWN = .25
RUIN_DRAWDOWN = .50
CAPITAL = 10_000


def ms(date):
    return int(datetime.fromisoformat(date).replace(tzinfo=UTC).timestamp() * 1000)


def digest(data):
    encoded = json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    return hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True)
class Tape:
    time: np.ndarray
    ohlcv: np.ndarray
    funding: np.ndarray

    def digest(self, end=None):
        stop = None if end is None else self.time.searchsorted(end)
        return digest([self.time[:stop].tolist(), self.ohlcv[:stop].tolist(), self.funding[:stop].tolist()])


def fetch_tape(client, symbol, start, end):
    def rows(body):
        for delay in (15, 30, 60, None):
            response = client.post(INFO_URL, json=body)
            if response.status_code != 429 or delay is None:
                break
            retry_after = response.headers.get("Retry-After", "")
            time.sleep(max(delay, int(retry_after)) if retry_after.isdecimal() else delay)
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, list):
            raise ValueError(f"{symbol}: expected a list from {body['type']}")
        return payload

    candles = {}
    for row in rows({"type": "candleSnapshot", "req": {
        "coin": symbol, "interval": "4h", "startTime": start, "endTime": end - 1,
    }}):
        t = int(row["t"])
        if (row["s"] != symbol or row["i"] != "4h" or t in candles or
                not start <= t < end or t % BAR or int(row["T"]) != t + BAR - 1):
            raise ValueError(f"{symbol}: invalid candle identity, grid or duplicate at {t}")
        o, h, low, c, v = (float(row[k]) for k in ("o", "h", "l", "c", "v"))
        if not all(np.isfinite([o, h, low, c, v])) or not 0 < low <= min(o, c) <= max(o, c) <= h or v < 0:
            raise ValueError(f"{symbol}: invalid OHLCV at {t}")
        candles[t] = (o, h, low, c, v)

    funding = {}
    # Request fewer than the endpoint's observed 500 rows per page.
    for a in range(start, end, 480 * HOUR):
        b = min(a + 480 * HOUR, end)
        for row in rows({"type": "fundingHistory", "coin": symbol, "startTime": a, "endTime": b - 1}):
            t = int(row["time"])
            hour = t // HOUR * HOUR
            rate = float(row["fundingRate"])
            if (row["coin"] != symbol or hour in funding or not a <= t < b
                    or t - hour >= 60_000 or not np.isfinite(rate)):
                raise ValueError(f"{symbol}: invalid funding identity, grid or duplicate at {t}")
            funding[hour] = rate

    ts = range(start, end, BAR)
    hours = range(start, end, HOUR)
    for label, expected, values in (("candle", ts, candles), ("funding", hours, funding)):
        for t in expected:
            if t not in values:
                date = datetime.fromtimestamp(t / 1000, UTC).isoformat()
                raise ValueError(f"{symbol}: missing {label} at {date}")
    return Tape(np.array(ts), np.array([candles[t] for t in ts]),
                np.array([funding[t] for t in hours]).reshape(-1, 4))


def targets(tape, rule):
    """Signals at 04:00 UTC use only closes up through the prior UTC day."""
    close = tape.ohlcv[5::6, 3]
    out = np.zeros(len(tape.time))
    state = 0
    for day in range(28, len(close)):
        past = close[:day]
        last = past[-1]
        if rule == "long":
            state = 1
        elif rule == "trend":
            state = np.sign(past[-7:].mean() - past[-28:].mean())
        elif rule == "breakout":
            channel = past[-21:-1]
            if last > channel.max():
                state = 1
            elif last < channel.min():
                state = -1
            elif state * (last - past[-10:].mean()) <= 0:
                state = 0
        elif rule == "reversion":
            prior = past[-11:-1]
            difference = last - prior.mean()
            threshold = 1.5 * prior.std()
            if difference < -threshold:
                state = 1
            elif difference > threshold:
                state = -1
            elif state * difference >= 0:
                state = 0
        else:
            raise ValueError(f"unsupported rule: {rule}")
        out[day * 6 + 1] = state
    return out


def resize(equity, current, exposure, rate):
    """Target signed notional after paying turnover cost."""
    side = np.sign(exposure * equity - current)
    target = exposure * (equity + side * rate * current) / (1 + exposure * side * rate)
    return target, abs(target - current) * rate


@dataclass
class Sleeve:
    marks: np.ndarray
    worst: np.ndarray
    costs: float = 0.
    funding: float = 0.
    wiped: bool = False


def replay(tape, signal, start, capital, leverage, rate):
    first = int(tape.time.searchsorted(start))
    result = Sleeve(np.zeros((len(tape.time) - first, 3)), np.zeros(len(tape.time) - first))
    cash, units = capital, 0.
    # Cash includes settled fees/transfers and the signed principal of trades.
    for i in range(first, len(tape.time)):
        j = i - first
        o, hi, lo, close, volume = tape.ohlcv[i]
        current = units * o
        before = cash + current
        at_open = -current * tape.funding[i, 0]
        cash += at_open
        result.funding += at_open
        opening = before + at_open
        if current and min(before, opening) <= MAINTENANCE * abs(current):
            result.wiped = True
            break
        if tape.time[i] % DAY == BAR:
            target, cost = resize(opening, current, leverage * signal[i], rate)
            if cost and volume <= 0:
                raise ValueError(f"rebalance has no indicated trades at {tape.time[i]}")
            cash -= target - current + cost
            units = target / o
            opening -= cost
            result.costs += cost
        rate_units = -units * tape.funding[i, 1:]
        intraday = rate_units * np.where(rate_units < 0, hi, lo)
        adverse = lo if units >= 0 else hi
        worst = min(before, opening, cash + units * adverse + np.minimum(intraday, 0).sum())
        # Use equity and maintenance at the same price, not independent extremes.
        if units and min(opening - MAINTENANCE * abs(units * o),
                         cash + units * adverse + np.minimum(intraday, 0).sum()
                         - MAINTENANCE * abs(units * adverse)) <= 0:
            result.wiped = True
            result.marks[j, :2] = (before, opening)
            break
        cash += intraday.sum()
        result.funding += float(intraday.sum())
        closing = cash + units * close
        if i == len(tape.time) - 1:
            cost = abs(units * close) * rate
            if cost and volume <= 0:
                raise ValueError(f"terminal exit has no indicated trades at {tape.time[i]}")
            result.costs += cost
            closing -= cost
        result.worst[j] = min(worst, closing)
        result.marks[j] = (before, opening, closing)
    return result


def ruin_frequency(daily_returns, block_days):
    """Conditional frequency of a 50% peak drawdown, not a probability forecast."""
    rng = np.random.default_rng(14)
    blocks = rng.integers(len(daily_returns), size=(2000, -(-365 // block_days)))
    indices = (blocks[:, :, None] + np.arange(block_days)) % len(daily_returns)
    equity = np.cumprod(1 + daily_returns[indices.reshape(2000, -1)[:, :365]], axis=1)
    peaks = np.maximum.accumulate(np.maximum(equity, 1), axis=1)
    return float(np.mean(np.any(equity <= (1 - RUIN_DRAWDOWN) * peaks, axis=1)))


def summarize(ts, sleeves):
    total = sum(s.marks for s in sleeves)
    worst = sum(s.worst for s in sleeves)
    curve = np.r_[CAPITAL, total.ravel()]
    peaks = np.maximum.accumulate(curve)
    peak_at_open = peaks[2::3]
    marks_drawdown = float(max(1 - curve / peaks))
    adverse_drawdown = float(max(marks_drawdown, max(1 - worst / peak_at_open)))
    days = total[5::6, -1]
    month_ends = [i for i, t in enumerate(ts) if (t + BAR) % DAY == 0
                  and datetime.fromtimestamp((t + BAR) / 1000, UTC).day == 1]
    months = total[month_ends, -1]
    month_values = np.r_[CAPITAL, months]

    def returns(values):
        return np.divide(np.diff(values), values[:-1], out=np.zeros(len(values) - 1), where=values[:-1] > 0)

    daily = returns(np.r_[CAPITAL, days])
    monthly = returns(month_values)
    return {
        "monthly_returns": dict(zip(
            [datetime.fromtimestamp(ts[i] / 1000, UTC).strftime("%Y-%m") for i in month_ends],
            monthly.tolist(), strict=True)),
        "mean_month": float(monthly.mean()),
        "geometric_month": float((months[-1] / CAPITAL) ** (1 / len(months)) - 1),
        "net": float(months[-1] / CAPITAL - 1),
        "mark_drawdown": marks_drawdown,
        "adverse_drawdown": adverse_drawdown,
        "wiped_sleeves": sum(s.wiped for s in sleeves),
        "observed_portfolio_ruin": adverse_drawdown >= RUIN_DRAWDOWN,
        "conditional_ruin_frequency": {str(n): ruin_frequency(daily, n) for n in (7, 14)},
        "turnover_cost_usd": float(sum(s.costs for s in sleeves)),
        "funding_usd": float(sum(s.funding for s in sleeves)),
    }


def evaluate(tapes, weights, start):
    ts = next(iter(tapes.values())).time
    ts = ts[ts >= start]
    variants = [(rule, lev) for rule in RULES for lev in LEVERAGE] + [("long", 1)]
    signals = {(symbol, rule): targets(tapes[symbol], rule)
               for symbol in weights for rule in (*RULES, "long")}
    results = {}
    for rule, lev in variants:
        results[f"{rule}-{lev}x"] = {}
        for scenario, dex_fee, slippage in (("base", 9, 5), ("stress", 27, 20)):
            runs = [
                replay(tapes[symbol], signals[symbol, rule], start, CAPITAL * weight, lev,
                       ((4.5 if symbol == "BTC" else dex_fee) + slippage) / 10_000)
                for symbol, weight in weights.items()
            ]
            results[f"{rule}-{lev}x"][scenario] = summarize(ts, runs)
    cash = summarize(ts, [Sleeve(np.full((len(ts), 3), CAPITAL), np.full(len(ts), CAPITAL))])
    return results | {"cash": {"base": cash, "stress": cash}}


def select(results):
    eligible = [(metrics["stress"]["geometric_month"], -lev, f"{rule}-{lev}x")
                for rule in RULES for lev in LEVERAGE
                if (metrics := results[f"{rule}-{lev}x"])["stress"]["adverse_drawdown"] <= MAX_DRAWDOWN
                and not metrics["stress"]["wiped_sleeves"]]
    return max(eligible)[2] if eligible else None


def verify_lock(lock, code):
    keys = ("window", "selected", "source_sha256")
    if (not lock or lock.get("phase") != "development" or lock.get("code_sha256") != code
            or not all(key in lock for key in keys)
            or digest({key: lock[key] for key in keys}) != REGISTERED_SELECTION_SHA256):
        raise ValueError("holdout requires the registered development selection and tape")


def verify_overlap(tapes, lock, cutoff):
    for symbol, tape in tapes.items():
        if tape.digest(cutoff) != lock["source_sha256"].get(symbol):
            raise ValueError(f"{symbol}: holdout warm-up does not match the locked development tape")


def run(phase, lock=None):
    start, end = map(ms, WINDOWS[phase])
    warmup = ms(WARMUP_START)
    code = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    if phase == "holdout":
        verify_lock(lock, code)
    # A full funding page weighs up to 44 of the venue's 1200/min IP budget.
    def pace(_request):
        time.sleep(2.5)

    with httpx.Client(timeout=httpx.Timeout(30, connect=10), event_hooks={"request": [pace]}) as client:
        tapes = {symbol: fetch_tape(client, symbol, warmup, end) for symbol in (*PRIMARY, "BTC")}
    if phase == "holdout":
        verify_overlap(tapes, lock, start)
    primary = evaluate(tapes, PRIMARY, start)
    return {
        "phase": phase,
        "window": list(WINDOWS[phase]),
        "code_sha256": code,
        "selected": lock["selected"] if lock else select(primary),
        "development_lock_sha256": digest(lock) if lock else None,
        "source_sha256": {symbol: tape.digest() for symbol, tape in tapes.items()},
        "primary": primary,
        "btc_secondary": evaluate(tapes, {"BTC": 1.}, start),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=WINDOWS)
    parser.add_argument("--development-lock", type=Path, help="JSON stdout from the development run")
    args = parser.parse_args()
    if (args.phase == "holdout") != bool(args.development_lock):
        parser.error("provide --development-lock only for holdout")
    lock = json.loads(args.development_lock.read_text()) if args.development_lock else None
    print(json.dumps(run(args.phase, lock), indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
