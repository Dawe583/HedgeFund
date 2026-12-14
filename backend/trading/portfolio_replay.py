"""Shared-cash, long-only 4h perpetual research replay."""

from datetime import UTC, datetime
import hashlib
import json

import numpy as np

ASSETS = ("BTC", "xyz:SP500")
HOUR = 3_600_000
BAR = 4 * HOUR
DAY = 24 * HOUR
WARMUP = 28 * DAY
INITIAL_CASH = 10_000.0
GROSS_LIMIT = 1.0
DEPLOYED = 0.90
PROFILES = {"balanced": 0.25, "crypto_tilted": 0.50}
COSTS = {"base": (9.5, 14), "stress": (24.5, 47)}
PROTOCOL = "portfolio-replay-v1"
PROSPECTIVE_PROTOCOL = "portfolio-replay-prospective-v1"
HOLDOUT_START = "2026-12-07"
HOLDOUT_END = "2027-06-07"
WEEK = 7 * DAY
HOLDOUT_WEEKS = 26
STRESS_DRAWDOWN_LIMIT = .25
BLOCK_SIZES = (2, 4)
BOOTSTRAP_DRAWS = 20_000
BOOTSTRAP_SEED = 20261207


def fingerprint(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _date(ts: int) -> datetime:
    return datetime.fromtimestamp(ts / 1000, tz=UTC)


def holdout_bounds() -> tuple[int, int]:
    return tuple(int(datetime.fromisoformat(day).replace(tzinfo=UTC).timestamp() * 1000)
                 for day in (HOLDOUT_START, HOLDOUT_END))


def holdout_closed() -> bool:
    return datetime.now(UTC) >= _date(holdout_bounds()[1])


def pending_report() -> dict:
    return {
        "protocol": PROSPECTIVE_PROTOCOL, "source": "prospective", "evidence": "pending",
        "window_start": HOLDOUT_START, "window_end": HOLDOUT_END,
        "weeks": HOLDOUT_WEEKS, "stress_drawdown_limit": STRESS_DRAWDOWN_LIMIT,
    }


def read_tape(raw: bytes, start: int, end: int) -> np.ndarray:
    """Each row is [4h UTC open ms, O, H, L, C, volume, four hourly rates]."""
    if start % DAY or end % DAY or start >= end:
        raise ValueError("replay boundaries must be ordered UTC midnights")
    payload = json.loads(raw)
    if not isinstance(payload, dict) or set(payload) != set(ASSETS):
        raise ValueError("cache must contain exactly BTC and xyz:SP500")
    grid = np.arange(start - WARMUP, end, BAR)
    tapes = []
    for asset in ASSETS:
        rows = np.asarray(payload[asset], dtype=float)
        if rows.ndim != 2 or rows.shape[1] != 10 or not np.isfinite(rows).all():
            raise ValueError(f"{asset}: expected ten finite numbers per bar")
        ts = rows[:, 0]
        if np.any(np.diff(ts) <= 0) or np.any(ts % BAR):
            raise ValueError(f"{asset}: timestamps must be unique, ordered 4h opens")
        rows = rows[(ts >= grid[0]) & (ts < end)]
        if not np.array_equal(rows[:, 0], grid):
            raise ValueError(f"{asset}: incomplete candle or funding grid")
        o, hi, lo, close, volume = rows[:, 1:6].T
        if np.any((lo <= 0) | (lo > np.minimum(o, close))
                  | (hi < np.maximum(o, close)) | (volume < 0)):
            raise ValueError(f"{asset}: invalid OHLCV")
        tapes.append(rows)
    return np.stack(tapes, axis=1)


def targets(tape: np.ndarray) -> np.ndarray:
    """At 04:00 UTC, compare 7/28-day averages through yesterday's close."""
    signals = np.zeros(tape.shape[:2], dtype=bool)
    closes = tape[5::6, :, 4]
    for day in range(28, len(closes)):
        signals[6 * day + 1] = (
            closes[day - 7:day].mean(axis=0) > closes[day - 28:day].mean(axis=0)
        )
    return signals


def _target_notional(equity, current, weights, fee_rate):
    # Target fractions use post-fee NAV, not separate pre-fee sleeve balances.
    low, high = 0.0, equity
    for _ in range(48):
        mid = (low + high) / 2
        if mid + np.dot(abs(weights * mid - current), fee_rate) > equity:
            high = mid
        else:
            low = mid
    return weights * low


def replay(tape, signals, weights, bps, *, weekly_nav: list[float] | None = None, record_nav: bool = False) -> dict:
    cash = peak = INITIAL_CASH
    units = np.zeros(len(ASSETS))
    fees = funding = turnover = drawdown = peak_gross = crypto_sum = 0.0
    fee_rate = np.array(bps) / 10_000
    nav = [] if record_nav else None

    def mark(prices):
        nonlocal peak, drawdown, peak_gross
        notionals = units * prices
        gross = notionals.sum()
        equity = cash + gross
        if not np.isfinite(equity) or cash < 0 or equity <= 0 or gross > equity * GROSS_LIMIT:
            raise ValueError("funding or costs breached the shared cash / 1× gross ceiling")
        peak = max(peak, equity)
        drawdown = max(drawdown, 1 - equity / peak)
        peak_gross = max(peak_gross, gross / equity)
        return equity

    for i, bar in enumerate(tape):
        ts = int(bar[0, 0])
        opened, closed = bar[:, 1], bar[:, 4]
        current = units * opened
        delta = -np.dot(current, bar[:, 6])
        cash += delta
        funding += delta
        equity = mark(opened)
        if ts % DAY == BAR:
            target = _target_notional(equity, current, weights * signals[i], fee_rate)
            traded = abs(target - current)
            if np.any((traded > 0) & (bar[:, 5] <= 0)):
                raise ValueError("rebalance has no reported volume")
            cost = np.dot(traded, fee_rate)
            cash -= (target - current).sum() + cost
            units = target / opened
            turnover += traded.sum()
            fees += cost
            mark(opened)
        # The 4h open proxies the three unavailable intra-bar settlement marks.
        for hourly_rate in bar[:, 7:10].T:
            delta = -np.dot(units * opened, hourly_rate)
            cash += delta
            funding += delta
            mark(opened)
        equity = mark(closed)
        crypto_sum += units[0] * closed[0] / equity
        if i == len(tape) - 1:
            liquidation = units * closed
            if np.any((liquidation > 0) & (bar[:, 5] <= 0)):
                raise ValueError("terminal liquidation has no reported volume")
            cost = np.dot(liquidation, fee_rate)
            cash += liquidation.sum() - cost
            turnover += liquidation.sum()
            fees += cost
            units.fill(0)
            equity = mark(closed)
        if nav is not None:
            nav.append(float(equity))
        if weekly_nav is not None and (i + 1) % (WEEK // BAR) == 0:
            weekly_nav.append(float(equity))
    result = {
        "net_return": cash / INITIAL_CASH - 1, "max_drawdown": drawdown,
        "peak_gross": peak_gross, "avg_crypto_exposure": crypto_sum / len(tape),
        "turnover": turnover / INITIAL_CASH,
        "fees_slippage": fees, "funding": funding,
    }
    if nav is not None:
        result["nav"] = nav
    return result


def _evaluate(raw: bytes, start: int, end: int, *, weekly: bool = False, record_nav: bool = False) -> tuple[dict, dict]:
    tape = read_tape(raw, start, end)
    trend = targets(tape)
    first = WARMUP // BAR
    tape = tape[first:]
    cases = []
    returns = {}
    for profile, crypto in PROFILES.items():
        weights = DEPLOYED * np.array([crypto, 1 - crypto])
        for rule, signals in (("trend", trend[first:]), ("passive", np.ones(tape.shape[:2]))):
            nav = [INITIAL_CASH] if weekly and profile == "crypto_tilted" else None
            cases.append({
                "profile": profile, "rule": rule, "crypto_target": crypto * DEPLOYED,
                **{cost: replay(tape, signals, weights, bps, weekly_nav=nav if cost == "stress" else None, record_nav=record_nav)
                   for cost, bps in COSTS.items()},
            })
            if nav is not None:
                wealth = np.asarray(nav)
                returns[rule] = (wealth[1:] / wealth[:-1] - 1).tolist()
    flat = replay(tape, np.zeros(tape.shape[:2]), np.zeros(len(ASSETS)), COSTS["base"])
    cases.append({"profile": "cash", "rule": "cash", "crypto_target": 0, "base": flat, "stress": flat})
    return {
        "window_start": _date(start).date().isoformat(), "window_end": _date(end).date().isoformat(),
        "input_sha256": fingerprint(raw), "bars": len(tape), "gross_ceiling": GROSS_LIMIT,
        "initial_cash": INITIAL_CASH, "deployed_target": DEPLOYED,
        "cases": cases,
    }, returns


def build_report(raw: bytes, start: int, end: int, *, synthetic: bool, record_nav: bool = False) -> dict:
    report, _ = _evaluate(raw, start, end, record_nav=record_nav)
    return {
        **report, "protocol": PROTOCOL, "source": "synthetic" if synthetic else "cached",
        "evidence": "insufficient_data",
    }


def paired_lower_bounds(trend, passive) -> tuple[float, float]:
    trend, passive = np.array(trend), np.array(passive)
    n = HOLDOUT_WEEKS
    if trend.shape != (n,) or passive.shape != (n,):
        raise ValueError("paired returns must cover all 26 weeks")
    rng = np.random.default_rng(BOOTSTRAP_SEED)
    bounds = []
    for block in BLOCK_SIZES:
        starts = rng.integers(n, size=(BOOTSTRAP_DRAWS, -(-n // block)))
        indices = ((starts[..., None] + np.arange(block)) % n).reshape(BOOTSTRAP_DRAWS, -1)[:, :n]
        excess = np.prod(1 + trend[indices], axis=1) - np.prod(1 + passive[indices], axis=1)
        bounds.append(float(np.quantile(excess, .05)))
    return bounds[0], bounds[1]


def build_holdout_report(raw: bytes) -> dict:
    if not holdout_closed():
        raise ValueError(f"Holdout is sealed until {HOLDOUT_END} 00:00 UTC")
    report, returns = _evaluate(raw, *holdout_bounds(), weekly=True)
    cases = {(case["profile"], case["rule"]): case["stress"] for case in report["cases"]}
    trend = cases["crypto_tilted", "trend"]
    passive = cases["crypto_tilted", "passive"]
    lower_2, lower_4 = paired_lower_bounds(returns["trend"], returns["passive"])
    excess = trend["net_return"] - passive["net_return"]
    return {
        **report, **pending_report(), "evidence": "completed",
        "comparison": {
            "weekly_stress_trend": returns["trend"], "weekly_stress_passive": returns["passive"],
            "stress_excess_return": excess,
            "stress_passive_tilt_effect": passive["net_return"] - cases["balanced", "passive"]["net_return"],
            "stress_lower_bound_2w": lower_2, "stress_lower_bound_4w": lower_4,
            "meets_research_hurdle": bool(
                min(excess, lower_2, lower_4) > 0 and trend["max_drawdown"] < STRESS_DRAWDOWN_LIMIT
            ),
        },
    }


def fixture() -> tuple[bytes, int, int]:
    base = int(datetime(2025, 1, 1, tzinfo=UTC).timestamp() * 1000)
    payload = {asset: [] for asset in ASSETS}
    for j, asset in enumerate(ASSETS):
        def price(i):
            day = i / 6
            slopes = (0.008, -0.012, 0.017) if j == 0 else (0.002, -0.003, 0.004)
            return (100 if j == 0 else 300) * np.exp(
                slopes[0] * min(day, 43)
                + slopes[1] * min(max(0, day - 43), 24)
                + slopes[2] * max(0, day - 67)
            )

        for i in range(100 * 6):
            o, c = float(price(i)), float(price(i + 1))
            rate = (0.000025 if j == 0 else -0.00001) * (1 if i % 18 < 12 else -1)
            payload[asset].append([
                base + i * BAR, o, max(o, c) * 1.001, min(o, c) * 0.999, c, 1000,
                rate, rate, rate, rate,
            ])
    return json.dumps(payload, separators=(",", ":")).encode(), base + WARMUP, base + 100 * DAY
