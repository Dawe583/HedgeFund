"""Paper-only funding-spread screen; see docs/research/hyperliquid-funding-spread-protocol.md."""

from datetime import UTC, datetime
import hashlib
import json
import time

import httpx
import numpy as np

from trading.desk.hyperliquid import INFO_URL, closed_candles

HOUR = 3_600_000
BAR = 4 * HOUR
DAY = 24 * HOUR
WEEK = 7 * DAY
START = int(datetime(2026, 11, 1, tzinfo=UTC).timestamp() * 1000)
END = START + 4 * WEEK
CAPITAL = 10_000.
PAIRS = (("xyz:NVDA", "io:NVDA"), ("xyz:AAPL", "io:AAPL"), ("xyz:SMH", "para:SMH"),
         ("xyz:GOLD", "PAXG"), ("BTC", "@142"))


class CoverageError(ValueError):
    pass


def fetch_perp_rates(client, symbol, start, end):
    rates = {}
    for left in range(start, end, 480 * HOUR):
        right = min(end, left + 480 * HOUR)
        for delay in (15, 30, 60, None):
            time.sleep(2.5)
            response = client.post(INFO_URL, json={
                "type": "fundingHistory", "coin": symbol, "startTime": left, "endTime": right - 1,
            })
            if response.status_code != 429 or delay is None:
                break
            time.sleep(delay)
        response.raise_for_status()
        for row in response.json():
            ts = int(row["time"])
            hour = ts // HOUR * HOUR
            rate = float(row["fundingRate"])
            if (row["coin"] != symbol or not left <= ts < right or ts - hour >= 60_000 or
                    hour in rates or not np.isfinite(rate)):
                raise CoverageError(f"{symbol}: invalid funding timestamp or rate at {ts}")
            rates[hour] = rate
    for h in range(start, end, HOUR):
        if h not in rates:
            raise CoverageError(f"{symbol}: missing funding at {datetime.fromtimestamp(h / 1000, UTC)}")
    return np.array([rates[h] for h in range(start, end, HOUR)])


def load(client, symbol):
    try:
        rows = closed_candles(symbol, "4h", START, END)
    except ValueError as error:
        raise CoverageError(str(error)) from error
    timestamps = [int(row["open_time"].timestamp() * 1000) for row in rows]
    if timestamps != list(range(START, END, BAR)):
        raise CoverageError(f"{symbol}: {len(timestamps)} of {(END - START) // BAR} expected 4h bars")
    prices = np.array([[row[key] for key in ("open", "high", "low", "close", "volume")] for row in rows])
    o, hi, lo, close, volume = prices.T
    if np.any((lo <= 0) | (hi < np.maximum(o, close)) | (lo > np.minimum(o, close)) | (volume < 0)):
        raise CoverageError(f"{symbol}: invalid prices")
    if symbol == "@142":
        rates = np.zeros((END - START + WEEK + BAR) // HOUR)
    else:
        rates = fetch_perp_rates(client, symbol, START - WEEK - BAR, END)
    return prices, rates


def costs(symbols, stress):
    return np.array([((27 if stress else 12) if s == "@142" else
                      (24.5 if stress else 9.5) if ":" not in s else
                      (47 if stress else 14)) / 10_000 for s in symbols])


def orientation(rates, week_open, hurdle, spot):
    first = week_open * BAR // HOUR
    spread = float((rates[0, first:first + WEEK // HOUR] - rates[1, first:first + WEEK // HOUR]).sum())
    if spread > hurdle:
        return 1
    if spread < -hurdle and not spot:
        return -1
    return 0


def ruin_frequency(daily_returns, days):
    rng = np.random.default_rng(14)
    start = rng.integers(len(daily_returns), size=(2000, -(-365 // days), 1))
    indices = (start + np.arange(days)) % len(daily_returns)
    equity = np.cumprod(1 + daily_returns[indices.reshape(2000, -1)[:, :365]], axis=1)
    peaks = np.maximum.accumulate(np.maximum(equity, 1), axis=1)
    return float(np.mean(np.any(equity <= .5 * peaks, axis=1)))


def replay(prices, rates, fees, leverage, *, spot=False, directions=None):
    balance = CAPITAL
    peak = CAPITAL
    drawdown = adverse_drawdown = fees_paid = funding_pnl = basis_pnl = 0.
    liquidation_adjustment = 0.
    active = wiped_legs = 0
    week_returns = []
    daily_equity = [CAPITAL]
    bar_count = WEEK // BAR
    weeks, remainder = divmod(prices.shape[1], bar_count)
    valid = (0, 1) if spot else (-1, 0, 1)
    if not weeks or remainder or (directions is not None and
                                  (len(directions) != weeks or any(d not in valid for d in directions))):
        raise ValueError("expected one valid direction per complete week")
    funding_offset = (WEEK + BAR) // HOUR
    maintenance = np.array([.05, 0. if spot else .05])
    for week_open in range(0, prices.shape[1], bar_count):
        direction = 1 if directions is None else directions[week_open // bar_count]
        week_start = balance
        if not direction or wiped_legs:
            week_returns.append(0.)
            daily_equity.extend([balance] * 7)
            continue
        active += 1
        entry = prices[:, week_open, 0]
        notional = leverage * balance / 2 / (1 + leverage * fees.max())
        units = np.array([-direction, direction]) * notional / entry
        fees_paid += float(notional * fees.sum())
        cash = balance / 2 - notional * fees
        for i in range(week_open, week_open + bar_count):
            o, hi, lo, close, volume = prices[:, i].T
            last = i == week_open + bar_count - 1
            if (i == week_open or last) and np.any(volume <= 0):
                raise CoverageError("not both legs traded on an entry or exit bar")
            opening = float((cash + units * (o - entry)).sum())
            peak = max(peak, opening)
            drawdown = max(drawdown, 1 - opening / peak)
            k = funding_offset + i * (BAR // HOUR)
            signed = -units[:, None] * rates[:, k:k + BAR // HOUR]
            if i == week_open:
                signed[:, 0] = 0
            transfers = signed * np.where(signed < 0, hi[:, None], lo[:, None])
            adverse_price = np.where(units < 0, hi, lo)
            debits = np.minimum(0, transfers).sum(axis=1)
            most_adverse = cash + units * (adverse_price - entry) + debits
            breached = ((maintenance > 0) &
                        (most_adverse <= maintenance * abs(units * adverse_price)))
            if np.any(breached):
                wiped_legs = int(breached.sum())
                exit_basis = units * (adverse_price - entry)
                exit_fees = abs(units * adverse_price) * fees
                surviving = np.maximum(0, most_adverse - exit_fees)
                closing = float(np.where(breached, 0., surviving).sum())
                paid = float(np.where(breached, 0., exit_fees).sum())
                fees_paid += paid
                liquidation_adjustment += closing - float(most_adverse.sum()) + paid
                funding_pnl += float(debits.sum())
                basis_pnl += float(exit_basis.sum())
                worst = closing
            else:
                delta = transfers.sum(axis=1)
                cash += delta
                funding_pnl += float(delta.sum())
                basis = units * (close - entry)
                closing = float((cash + basis).sum())
                if last:
                    exit_fees = float((abs(units * close) * fees).sum())
                    fees_paid += exit_fees
                    basis_pnl += float(basis.sum())
                    closing -= exit_fees
                worst = float(most_adverse.sum())
            adverse_drawdown = max(adverse_drawdown, 1 - worst / peak)
            peak = max(peak, closing)
            drawdown = max(drawdown, 1 - closing / peak)
            if i % (DAY // BAR) == DAY // BAR - 1:
                daily_equity.append(closing)
            if wiped_legs:
                days_left = (week_open + bar_count - 1) // (DAY // BAR) - i // (DAY // BAR)
                if i % (DAY // BAR) != DAY // BAR - 1:
                    daily_equity.append(closing)
                daily_equity.extend([closing] * days_left)
                break
        balance = closing
        week_returns.append(balance / week_start - 1)
    equity = np.array(daily_equity)
    daily = np.divide(np.diff(equity), equity[:-1], out=np.zeros(len(equity) - 1), where=equity[:-1] > 0)
    return {
        f"net_{weeks * 7}_days": balance / CAPITAL - 1,
        "weekly_returns": week_returns,
        "active_weeks": active,
        "fees_and_slippage_usd": fees_paid,
        "funding_usd": funding_pnl,
        "basis_usd": basis_pnl,
        "liquidation_adjustment_usd": liquidation_adjustment,
        "max_drawdown": drawdown,
        "adverse_drawdown": max(drawdown, adverse_drawdown),
        "wiped_legs": wiped_legs,
        "conditional_ruin_frequency": {str(n): ruin_frequency(daily, n) for n in (7, 14)},
    }


def main():
    report = {}
    with httpx.Client(timeout=30) as client:
        for symbols in PAIRS:
            key = " / ".join(symbols)
            try:
                loaded = [load(client, symbol) for symbol in symbols]
                prices, rates = (np.array(items) for items in zip(*loaded, strict=True))
                signature = hashlib.sha256(prices.astype("<f8").tobytes() + rates.astype("<f8").tobytes())
                spot = symbols[1] == "@142"
                base = costs(symbols, False)
                adaptive = [orientation(rates, i, 2 * base.sum(), spot)
                            for i in range(0, prices.shape[1], WEEK // BAR)]
                report[key] = {"source_sha256": signature.hexdigest(), "runs": {
                    f"{rule}-{leverage}x": {
                        scenario: replay(prices, rates, costs(symbols, scenario == "stress"),
                                         leverage, spot=spot, directions=directions)
                        for scenario in ("base", "stress")
                    }
                    for rule, directions in (("fixed", None), ("funding", adaptive))
                    for leverage in ((1,) if spot else (1, 2))
                }}
            except CoverageError as error:
                report[key] = {"excluded": str(error)}
    print(json.dumps({"window_utc": ["2026-11-01", "2026-11-29"], "pairs": report}, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
