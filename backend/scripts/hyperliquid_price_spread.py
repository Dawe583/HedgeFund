"""Paper-only price-spread screen; see docs/research/hyperliquid-price-spread-protocol.md."""

from datetime import UTC, datetime
import json
import time

import httpx
import numpy as np

from scripts.hyperliquid_funding_spread import BAR, DAY, HOUR, WEEK, CoverageError, costs, replay
from scripts.hyperliquid_leverage import fetch_tape, ms

START = ms("2026-01-06T16:00:00")
END = START + 12 * WEEK
OBSERVATION_LAG = 2 * BAR
LOOKBACK = 10
WARMUP = START - OBSERVATION_LAG - LOOKBACK * DAY
PAIRS = (("xyz:NVDA", "xyz:XYZ100"), ("xyz:TSLA", "xyz:XYZ100"), ("xyz:GOLD", "xyz:SILVER"))


def price_directions(prices, first):
    traded = (prices[:, :, 4] > 0).all(axis=0)
    spreads = np.log(prices[0, :, 3]) - np.log(prices[1, :, 3])
    directions = []
    stride = DAY // BAR
    for entry in range(first, prices.shape[1], WEEK // BAR):
        observed = entry - OBSERVATION_LAG // BAR
        reference = slice(observed - LOOKBACK * stride, observed, stride)
        history = spreads[reference][traded[reference]]
        direction = 0
        if traded[observed] and len(history) >= 8:
            threshold = 1.5 * history.std()
            difference = spreads[observed] - history.mean()
            if threshold > 0 and abs(difference) > threshold:
                direction = -int(np.sign(difference))
        directions.append(direction)
    return directions


def main():
    tapes, errors, results = {}, {}, {}

    def pace(_request):
        time.sleep(2.5)

    with httpx.Client(timeout=httpx.Timeout(30, connect=10), event_hooks={"request": [pace]}) as client:
        for symbol in dict.fromkeys(s for pair in PAIRS for s in pair):
            try:
                tapes[symbol] = fetch_tape(client, symbol, WARMUP, END)
            except ValueError as error:
                errors[symbol] = str(error)

    first = (START - WARMUP) // BAR
    funding_start = (START - WEEK - BAR - WARMUP) // HOUR
    for symbols in PAIRS:
        name = " / ".join(symbols)
        if missing := [errors[s] for s in symbols if s in errors]:
            results[name] = {"excluded": missing}
            continue
        prices = np.array([tapes[s].ohlcv for s in symbols])
        rates = np.array([tapes[s].funding.ravel()[funding_start:] for s in symbols])
        directions = price_directions(prices, first)
        try:
            results[name] = {
                "directions": directions,
                "runs": {scenario: replay(prices[:, first:], rates, costs(symbols, scenario == "stress"),
                                           1, directions=directions)
                         for scenario in ("base", "stress")},
            }
        except CoverageError as error:
            results[name] = {"excluded": [str(error)]}

    print(json.dumps({
        "window_utc": [datetime.fromtimestamp(t / 1000, UTC).isoformat() for t in (START, END)],
        "source_sha256": {symbol: tape.digest() for symbol, tape in tapes.items()},
        "pairs": results,
    }, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
