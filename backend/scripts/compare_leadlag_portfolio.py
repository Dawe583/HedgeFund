"""Descriptive with/without lead-lag portfolio overlay on pre-seal data."""

import argparse
from datetime import UTC
import json
from pathlib import Path

import httpx
import numpy as np
import pandas as pd

from scripts.hyperliquid_leverage import fetch_tape
from trading.leadlag_engine import (
    ASSETS,
    BAR_HOURS,
    aggregate_four_hour,
    cash_reference_return,
    fetch_hyperliquid_candles,
    fetch_hyperliquid_funding,
    fit_leadlag,
    json_ready,
    load_cash_rates,
    period_returns,
    replay_leadlag,
    slice_tapes,
    source_digest,
)
from trading.portfolio_replay import (
    BAR,
    COSTS,
    DEPLOYED,
    HOLDOUT_START,
    PROTOCOL,
    WARMUP,
    fingerprint,
    read_tape,
    replay,
    targets,
)

RIDGE = 1.0
VOL_WINDOW = 20
MAX_ASSET_WEIGHT = 0.25
MAX_GROSS_WEIGHT = 0.60
LEADLAG_WEIGHT = 0.25
SEALED_START = pd.Timestamp(HOLDOUT_START, tz=UTC)


def utc_timestamp(text: str) -> pd.Timestamp:
    stamp = pd.Timestamp(text)
    if stamp.tzinfo is None:
        stamp = stamp.tz_localize(UTC)
    return stamp.tz_convert(UTC)


def metrics(index: pd.DatetimeIndex, nav: np.ndarray) -> dict:
    start = index[0] - pd.Timedelta(hours=BAR_HOURS)
    wealth = pd.Series(np.r_[1.0, nav], index=pd.DatetimeIndex([start]).append(index))
    days = len(nav) * BAR_HOURS / 24
    total = float(nav[-1] - 1.0)
    projection = float((1.0 + total) ** (365.0 / days) - 1.0) if total > -1 else -1.0
    peaks = wealth.cummax()
    return {
        "net_return": total,
        "annualized_projection": projection,
        "max_drawdown": float((wealth / peaks - 1.0).min()),
        "weekly_returns": period_returns(wealth, "W-SUN"),
        "monthly_returns": period_returns(wealth, "ME"),
    }


def portfolio_nav(client: httpx.Client, start: pd.Timestamp, end: pd.Timestamp) -> tuple[np.ndarray, str]:
    start_ms = int(start.timestamp() * 1000)
    end_ms = int(end.timestamp() * 1000)
    payload = {}
    for asset in ("BTC", "xyz:SP500"):
        tape = fetch_tape(client, asset, start_ms - WARMUP, end_ms)
        payload[asset] = [
            [int(ts), *bar.tolist(), *rates.tolist()]
            for ts, bar, rates in zip(tape.time, tape.ohlcv, tape.funding, strict=True)
        ]
    raw = json.dumps(payload, separators=(",", ":"), allow_nan=False).encode()
    full = read_tape(raw, start_ms, end_ms)
    trend = targets(full)
    first = WARMUP // BAR
    result = replay(
        full[first:],
        trend[first:],
        DEPLOYED * np.array([0.5, 0.5]),
        COSTS["stress"],
        record_nav=True,
    )
    return np.asarray(result["nav"], dtype=float), fingerprint(raw)


def evaluate(fit_start: pd.Timestamp, split: pd.Timestamp, end: pd.Timestamp) -> dict:
    if end > SEALED_START:
        raise ValueError(f"comparison must stop before the sealed holdout at {SEALED_START.isoformat()}")
    for stamp, name in ((fit_start, "fit start"), (split, "split"), (end, "end")):
        if stamp != stamp.floor(f"{BAR_HOURS}h"):
            raise ValueError(f"{name} must be a UTC {BAR_HOURS}h boundary")
    if not fit_start < split < end:
        raise ValueError("fit start, split and end must be ordered")

    frames = {}
    funding = {}
    for asset in ASSETS:
        frames[asset] = fetch_hyperliquid_candles(asset, fit_start, end)
        funding[asset] = fetch_hyperliquid_funding(asset, fit_start, end)
    tapes = aggregate_four_hour(frames, funding)
    split_locations = tapes.times.get_indexer([split])
    if split_locations[0] < 0:
        raise ValueError("split is not on the aggregate bar grid")
    split_bar = int(split_locations[0])
    train = slice_tapes(tapes, 0, split_bar)
    candidate_window = slice_tapes(tapes, split_bar, len(tapes.times))
    coefficients = fit_leadlag(train.close, ridge=RIDGE)
    candidate = replay_leadlag(
        candidate_window,
        coefficients,
        vol_window=VOL_WINDOW,
        max_asset_weight=MAX_ASSET_WEIGHT,
        max_gross_weight=MAX_GROSS_WEIGHT,
        fee_bps=24.5,
    )

    with httpx.Client(timeout=30) as client:
        baseline_nav, portfolio_digest = portfolio_nav(client, split, end)
    leadlag_nav = candidate.equity.to_numpy(dtype=float)
    if len(baseline_nav) != len(leadlag_nav):
        raise ValueError("lead-lag and portfolio replay grids do not align")
    blended_nav = (1.0 - LEADLAG_WEIGHT) * baseline_nav + LEADLAG_WEIGHT * leadlag_nav
    index = pd.DatetimeIndex(candidate_window.times) + pd.Timedelta(hours=BAR_HOURS)

    cash, cash_digest = load_cash_rates(split, end, cache=Path("data/leadlag-cache"))
    cash_total = cash_reference_return(cash, split, end)
    return {
        "comparison_label": "descriptive fixed arithmetic overlay, not live portfolio performance",
        "portfolio_protocol": PROTOCOL,
        "window": {
            "start": split.isoformat(),
            "end_exclusive": end.isoformat(),
            "bars": len(index),
            "days": len(index) / 6,
        },
        "leadlag_fit_window": {
            "start": fit_start.isoformat(),
            "end_exclusive": split.isoformat(),
            "bars": len(train.times),
        },
        "leadlag_weight": LEADLAG_WEIGHT,
        "baseline_weight": 1.0 - LEADLAG_WEIGHT,
        "cash_total_return": cash_total,
        "cash_sha256": cash_digest,
        "leadlag_source_digest": source_digest(*(list(frames.values()) + list(funding.values()))),
        "portfolio_input_sha256": portfolio_digest,
        "series": {
            "without_leadlag_baseline": metrics(index, baseline_nav),
            "leadlag_alone": metrics(index, leadlag_nav),
            "with_leadlag_blend": metrics(index, blended_nav),
        },
        "notes": [
            "Baseline is the pre-existing crypto_tilted 50/50 BTC/xyz:SP500 trend replay under stress costs.",
            "The blend reweights normalized sleeves arithmetically and does not model shared margin, cash drag, or rebalancing interactions.",
            "This is a descriptive proxy because live Pi paper equity curves are not cloud-visible; it is not independent out-of-sample portfolio proof.",
        ],
    }


def main(argv=None) -> dict:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fit-start", default="2026-05-21T00:00:00Z")
    parser.add_argument("--split", default="2026-10-01T00:00:00Z")
    parser.add_argument("--end", default="2026-12-07T00:00:00Z")
    parser.add_argument("--output", type=Path, default=Path("data/leadlag-portfolio-comparison.json"))
    args = parser.parse_args(argv)
    result = evaluate(utc_timestamp(args.fit_start), utc_timestamp(args.split), utc_timestamp(args.end))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(json_ready(result), indent=2, allow_nan=False) + "\n")
    print(json.dumps(json_ready(result), indent=2, allow_nan=False))
    return result


if __name__ == "__main__":
    main()
