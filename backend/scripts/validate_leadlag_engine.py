"""Validate the distinct cross-asset lead-lag fourth engine from public data.

    uv run --locked python -m scripts.validate_leadlag_engine --output data/leadlag-validation.json

The primary configuration is fixed before reading the result: BTC/ETH/SOL
Hyperliquid perpetuals, 4h bars, phase-A-only ridge fit, 20-bar volatility
sizing, 25% asset cap, 60% gross cap, and 24.5 bps one-way stress cost. Phase
A is model fitting/in-sample context. Phase B is the untouched holdout with a
fresh equity start and no refit. Paper only.
"""

import argparse
import json
from datetime import UTC
from pathlib import Path

import pandas as pd

from trading.leadlag_engine import (
    ASSETS,
    BAR_HOURS,
    LeadLagValidationError,
    aggregate_four_hour,
    fetch_hyperliquid_candles,
    fetch_hyperliquid_funding,
    fit_leadlag,
    json_ready,
    load_cash_rates,
    passive_long_benchmark,
    predictive_metrics,
    replay_leadlag,
    slice_tapes,
    source_digest,
    summarize_leadlag,
)

BASE_FEE_BPS = 9.5
STRESS_FEE_BPS = 24.5
RIDGE = 1.0
VOL_WINDOW = 20
MAX_ASSET_WEIGHT = 0.25
MAX_GROSS_WEIGHT = 0.60
MIN_HOLDOUT_BARS = 300
MIN_ACTIVE_BARS = 100
MIN_POSITION_CHANGES = 20
MAX_DRAWDOWN_LIMIT = 0.10


def simple_series_metrics(series: pd.Series) -> dict:
    normalized = series / float(series.iloc[0])
    peaks = normalized.cummax()
    total = float(normalized.iloc[-1] - 1)
    elapsed = (series.index[-1] - series.index[0]).total_seconds() / (365.2425 * 86_400)
    return {
        "total_net_return": total,
        "annualized_geometric_projection": float((1 + total) ** (1 / elapsed) - 1) if total > -1 and elapsed > 0 else None,
        "max_drawdown": float((normalized / peaks - 1).min()),
    }


def verdict(phase_b: dict, bars: int) -> dict:
    reasons = []
    if bars < MIN_HOLDOUT_BARS:
        reasons.append(f"holdout bars {bars} < {MIN_HOLDOUT_BARS}")
    if phase_b.get("active_bars", 0) < MIN_ACTIVE_BARS:
        reasons.append(f"active bars {phase_b.get('active_bars')} < {MIN_ACTIVE_BARS}")
    if phase_b.get("position_changes", 0) < MIN_POSITION_CHANGES:
        reasons.append(f"position changes {phase_b.get('position_changes')} < {MIN_POSITION_CHANGES}")
    if (phase_b.get("total_net_return") or 0) <= 0:
        reasons.append("stress net return after funding and costs is not positive")
    if (phase_b.get("excess_over_cash_reference") or 0) <= 0:
        reasons.append("stress net return does not beat the cash reference")
    ci = phase_b.get("sharpe_ci_lower")
    if ci is None or ci <= 0:
        reasons.append(f"bootstrap Sharpe CI lower {ci} <= 0")
    pos, total = phase_b.get("walk_forward_profitable"), phase_b.get("walk_forward_total")
    if not total or pos <= total / 2:
        reasons.append(f"walk-forward consistency {pos}/{total} windows profitable (majority required)")
    if abs(phase_b.get("max_drawdown") or -1) >= MAX_DRAWDOWN_LIMIT:
        reasons.append(f"max drawdown {phase_b.get('max_drawdown')} breaches 10%")
    return {"verdict": "validated" if not reasons else "rejected", "reasons": reasons, "holdout_bars": bars}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", default="2026-05-21T00:00:00Z")
    parser.add_argument("--end", default=None, help="exclusive UTC 4h boundary; default last closed 4h boundary")
    parser.add_argument("--split", default="2026-10-01T00:00:00Z")
    parser.add_argument("--output", type=Path, default=None)
    parser.add_argument("--cache", type=Path, default=Path("data/leadlag-cache"))
    args = parser.parse_args(argv)

    start = pd.Timestamp(args.start)
    if start.tzinfo is None:
        start = start.tz_localize(UTC)
    end = pd.Timestamp(args.end) if args.end else pd.Timestamp.now(UTC).floor(f"{BAR_HOURS}h")
    if end.tzinfo is None:
        end = end.tz_localize(UTC)
    split = pd.Timestamp(args.split)
    if split.tzinfo is None:
        split = split.tz_localize(UTC)
    for stamp, name in ((start, "start"), (end, "end"), (split, "split")):
        if stamp != stamp.floor(f"{BAR_HOURS}h"):
            raise SystemExit(f"{name} must be a UTC {BAR_HOURS}h boundary")
    if not start < split < end:
        raise SystemExit("expected start < split < end")

    frames = {}
    funding = {}
    for asset in ASSETS:
        frames[asset] = fetch_hyperliquid_candles(asset, start, end)
        funding[asset] = fetch_hyperliquid_funding(asset, start, end)
    tapes = aggregate_four_hour(frames, funding)
    split_locations = tapes.times.get_indexer([split])
    if split_locations[0] < 0:
        raise SystemExit("split is not on the aggregate bar grid")
    split_bar = int(split_locations[0])
    train = slice_tapes(tapes, 0, split_bar)
    holdout = slice_tapes(tapes, split_bar, len(tapes.times))
    coefficients = fit_leadlag(train.close, ridge=RIDGE)
    cash, cash_digest = load_cash_rates(start, end, cache=args.cache)

    evaluations = {}
    for label, fee_bps in (("stress", STRESS_FEE_BPS), ("base", BASE_FEE_BPS), ("zero_cost_diagnostic", 0.0)):
        results = {
            "full": replay_leadlag(tapes, coefficients, vol_window=VOL_WINDOW, max_asset_weight=MAX_ASSET_WEIGHT, max_gross_weight=MAX_GROSS_WEIGHT, fee_bps=fee_bps),
            "phase_a": replay_leadlag(train, coefficients, vol_window=VOL_WINDOW, max_asset_weight=MAX_ASSET_WEIGHT, max_gross_weight=MAX_GROSS_WEIGHT, fee_bps=fee_bps),
            "phase_b": replay_leadlag(holdout, coefficients, vol_window=VOL_WINDOW, max_asset_weight=MAX_ASSET_WEIGHT, max_gross_weight=MAX_GROSS_WEIGHT, fee_bps=fee_bps),
        }
        evaluations[label] = {name: summarize_leadlag(result, cash_apr=cash) for name, result in results.items()}
        evaluations[label]["phase_b_predictive"] = predictive_metrics(holdout.close, coefficients, vol_window=VOL_WINDOW)
        evaluations[label]["phase_a_predictive"] = predictive_metrics(train.close, coefficients, vol_window=VOL_WINDOW)

    primary = evaluations["stress"]
    evaluations["zero_cost_diagnostic"]["diagnostic_only"] = "not a candidate; separates signal economics from modeled frictions"
    primary["gate"] = verdict(primary["phase_b"], len(holdout.times))
    passive_full = passive_long_benchmark(tapes, gross_weight=MAX_GROSS_WEIGHT, fee_bps=STRESS_FEE_BPS)
    passive_holdout = passive_long_benchmark(holdout, gross_weight=MAX_GROSS_WEIGHT, fee_bps=STRESS_FEE_BPS)
    report = {
        "engine": "hyperliquid-cross-asset-leadlag-fourth",
        "paper_only": True,
        "assets": list(ASSETS),
        "bar_hours": BAR_HOURS,
        "start_inclusive": str(start),
        "end_exclusive": str(end),
        "phase_split": str(split),
        "primary": "fixed-ridge-cross-asset-stress",
        "configuration": {
            "ridge": RIDGE,
            "vol_window_bars": VOL_WINDOW,
            "max_asset_weight": MAX_ASSET_WEIGHT,
            "max_gross_weight": MAX_GROSS_WEIGHT,
            "stress_fee_bps": STRESS_FEE_BPS,
            "base_fee_bps": BASE_FEE_BPS,
        },
        "feature_order": "per target asset row: intercept, first-other current return, first-other previous return, second-other current return, second-other previous return; asset columns BTC, ETH, SOL",
        "coefficients": coefficients,
        "evaluations": evaluations,
        "passive_equal_gross_context": {
            "full": simple_series_metrics(passive_full),
            "phase_b": simple_series_metrics(passive_holdout),
        },
        "cash_sha256": cash_digest,
        "source_digest": source_digest(*(list(frames.values()) + list(funding.values()))),
        "hourly_rows_per_asset": len(frames[ASSETS[0]]),
        "bars": len(tapes.times),
    }
    text = json.dumps(json_ready(report), indent=2, sort_keys=True)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text + "\n")
    print(text)
    return report


if __name__ == "__main__":
    try:
        main()
    except LeadLagValidationError as exc:
        raise SystemExit(f"tape invalid: {exc}") from exc
