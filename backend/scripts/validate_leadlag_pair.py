"""Evaluate the fixed BTC/SOL two-market lead-lag specialization.

    uv run --locked python -m scripts.validate_leadlag_pair --output data/leadlag-pair-validation.json

The pair is fixed as BTC/SOL from phase-A-only forecast diagnostics of the
already declared three-asset model: those two targets had the highest in-sample
forecast correlations. The replay uses the same train/holdout split, risk caps,
hourly funding and stress costs as the three-asset validation. Because that
calendar holdout was already inspected for the three-asset candidate, this is a
nonconfirmatory specialization measurement, not fresh out-of-sample proof.
Paper research only.
"""

import argparse
import json
from datetime import UTC
from pathlib import Path

import pandas as pd

from scripts.validate_leadlag_engine import (
    BASE_FEE_BPS,
    MAX_ASSET_WEIGHT,
    MAX_GROSS_WEIGHT,
    MIN_HOLDOUT_BARS,
    RIDGE,
    STRESS_FEE_BPS,
    VOL_WINDOW,
    verdict,
)
from trading.leadlag_engine import (
    ASSETS,
    BAR_HOURS,
    LeadLagValidationError,
    aggregate_four_hour,
    fetch_hyperliquid_candles,
    fetch_hyperliquid_funding,
    fit_leadlag,
    fit_leadlag_pair,
    json_ready,
    load_cash_rates,
    passive_long_benchmark,
    predictive_metrics,
    replay_leadlag,
    slice_tapes,
    source_digest,
    summarize_leadlag,
)
from scripts.validate_leadlag_engine import simple_series_metrics

PAIR = ("BTC", "SOL")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", default="2026-05-21T00:00:00Z")
    parser.add_argument("--end", default=None, help="exclusive UTC 4h boundary; default last closed 4h boundary")
    parser.add_argument("--split", default="2026-10-01T00:00:00Z")
    parser.add_argument("--pair", default=",".join(PAIR), help="fixed traded pair; default BTC,SOL")
    parser.add_argument("--output", type=Path, default=None)
    parser.add_argument("--cache", type=Path, default=Path("data/leadlag-cache"))
    args = parser.parse_args(argv)

    pair = tuple(part.strip().upper() for part in args.pair.split(","))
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

    # The native replay consumes the fixed three-column tape layout. ETH is
    # present in the matrix but is neither a target nor a predictor in the
    # pair coefficients, and its target weight is exactly zero.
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
    pair_coefficients = fit_leadlag_pair(train.close, pair, ridge=RIDGE)
    three_coefficients = fit_leadlag(train.close, ridge=RIDGE)
    cash, cash_digest = load_cash_rates(start, end, cache=args.cache)

    evaluations = {}
    for label, fee_bps in (("stress", STRESS_FEE_BPS), ("base", BASE_FEE_BPS), ("zero_cost_diagnostic", 0.0)):
        results = {
            "full": replay_leadlag(tapes, pair_coefficients, vol_window=VOL_WINDOW, max_asset_weight=MAX_ASSET_WEIGHT, max_gross_weight=MAX_GROSS_WEIGHT, fee_bps=fee_bps),
            "phase_a": replay_leadlag(train, pair_coefficients, vol_window=VOL_WINDOW, max_asset_weight=MAX_ASSET_WEIGHT, max_gross_weight=MAX_GROSS_WEIGHT, fee_bps=fee_bps),
            "phase_b": replay_leadlag(holdout, pair_coefficients, vol_window=VOL_WINDOW, max_asset_weight=MAX_ASSET_WEIGHT, max_gross_weight=MAX_GROSS_WEIGHT, fee_bps=fee_bps),
        }
        evaluations[label] = {name: summarize_leadlag(result, cash_apr=cash) for name, result in results.items()}
    three_stress_holdout = replay_leadlag(
        holdout, three_coefficients, vol_window=VOL_WINDOW,
        max_asset_weight=MAX_ASSET_WEIGHT, max_gross_weight=MAX_GROSS_WEIGHT,
        fee_bps=STRESS_FEE_BPS,
    )

    primary = evaluations["stress"]
    evaluations["zero_cost_diagnostic"]["diagnostic_only"] = "not a candidate; separates signal economics from modeled frictions"
    primary["gate"] = verdict(primary["phase_b"], len(holdout.times))
    passive_holdout = passive_long_benchmark(holdout, gross_weight=MAX_GROSS_WEIGHT, fee_bps=STRESS_FEE_BPS)
    report = {
        "engine": "hyperliquid-cross-asset-leadlag-two-market-specialization",
        "paper_only": True,
        "confirmation_status": "nonconfirmatory: the same calendar holdout was already inspected for the three-asset candidate",
        "assets_in_tape_layout": list(ASSETS),
        "traded_pair": list(pair),
        "excluded_asset": [asset for asset in ASSETS if asset not in pair],
        "pair_selection_evidence": {
            "rule": (
                "BTC/SOL fixed because they were the two highest phase-A target forecast correlations in the already declared three-asset model"
                if pair == PAIR else
                "explicit --pair override; no evidence-selected pair is claimed"
            ),
            "phase_a_predictive": predictive_metrics(train.close, three_coefficients, vol_window=VOL_WINDOW),
        },
        "bar_hours": BAR_HOURS,
        "start_inclusive": str(start),
        "end_exclusive": str(end),
        "phase_split": str(split),
        "configuration": {
            "ridge": RIDGE,
            "vol_window_bars": VOL_WINDOW,
            "max_asset_weight": MAX_ASSET_WEIGHT,
            "max_gross_weight": MAX_GROSS_WEIGHT,
            "stress_fee_bps": STRESS_FEE_BPS,
            "base_fee_bps": BASE_FEE_BPS,
        },
        "coefficients": pair_coefficients,
        "evaluations": evaluations,
        "three_asset_stress_phase_b_context": summarize_leadlag(three_stress_holdout, cash_apr=cash),
        "passive_equal_gross_context": {"phase_b": simple_series_metrics(passive_holdout)},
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
