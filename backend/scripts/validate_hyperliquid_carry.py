"""Validate the fourth engine's BTC carry tape from public data.

    uv run --locked python -m scripts.validate_hyperliquid_carry --output data/hyperliquid-carry-validation.json

The primary declared configuration is 2x isolated perp margin at stress costs.
Leverage 1x/4x and base costs are sensitivity measurements, not candidates to
select from. Phase A is screening/context; phase B is the untouched holdout.
Paper only — this script never initializes, enters, exits, or routes anything.
"""

import argparse
import json
from datetime import UTC
from pathlib import Path

import pandas as pd

from trading.hyperliquid_carry import (
    CarryValidationError,
    evaluate_carry_tapes,
    fetch_binance_spot_candles,
    fetch_hyperliquid_candles,
    fetch_hyperliquid_funding,
    load_cash_rates,
    report_json,
    source_digest,
)

BASE_SPOT_BPS = 14.0
BASE_PERP_BPS = 9.5
STRESS_SPOT_BPS = 25.0
STRESS_PERP_BPS = 24.5
MIN_HOLDOUT_SETTLEMENTS = 1000

TAPE_FORMAT = "hyperliquid-carry-tape-v1"


def write_tape_archive(path: Path, *, symbol: str, coin: str, start: pd.Timestamp, end: pd.Timestamp,
                       spot: pd.DataFrame, perp: pd.DataFrame, funding: pd.Series) -> None:
    """Write the exact validated public tape so the study remains reproducible."""
    payload = {
        "format": TAPE_FORMAT,
        "symbol": symbol,
        "coin": coin,
        "start_inclusive": start.isoformat(),
        "end_exclusive": end.isoformat(),
        "spot": {"index": [x.isoformat() for x in spot.index], "rows": spot.to_dict(orient="records")},
        "perp": {"index": [x.isoformat() for x in perp.index], "rows": perp.to_dict(orient="records")},
        "funding": {"index": [x.isoformat() for x in funding.index], "values": funding.tolist()},
        "source_digest": source_digest(spot, perp, funding),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, allow_nan=False) + "\n")


def read_tape_archive(path: Path, *, symbol: str, coin: str, start: pd.Timestamp, end: pd.Timestamp,
                      allow_subset: bool = False):
    """Read a pinned tape archive, failing closed on any identity or digest mismatch."""
    payload = json.loads(path.read_text())
    if payload.get("format") != TAPE_FORMAT:
        raise CarryValidationError("carry tape archive has an unsupported format")
    expected_identity = {"symbol": symbol, "coin": coin}
    for key, value in expected_identity.items():
        if payload.get(key) != value:
            raise CarryValidationError(f"carry tape archive {key} does not match the requested validation")
    archive_start = pd.Timestamp(payload["start_inclusive"])
    archive_end = pd.Timestamp(payload["end_exclusive"])
    exact = archive_start == start and archive_end == end
    subset = allow_subset and archive_start <= start and end <= archive_end
    if not exact and not subset:
        raise CarryValidationError("carry tape archive does not cover exactly the requested validation")

    def frame(section: str) -> pd.DataFrame:
        raw = payload[section]
        index = pd.DatetimeIndex(pd.to_datetime(raw["index"], utc=True))
        inferred = pd.infer_freq(index)
        if inferred:
            index.freq = inferred
        out = pd.DataFrame(raw["rows"], index=index)
        return out.astype(float)

    spot = frame("spot")
    perp = frame("perp")
    funding_index = pd.DatetimeIndex(pd.to_datetime(payload["funding"]["index"], utc=True))
    inferred = pd.infer_freq(funding_index)
    if inferred:
        funding_index.freq = inferred
    funding = pd.Series(payload["funding"]["values"], index=funding_index, dtype=float)
    archive_index = pd.date_range(archive_start, archive_end, freq="1h", inclusive="left")
    if not spot.index.equals(archive_index) or not perp.index.equals(archive_index) or not funding.index.equals(archive_index):
        raise CarryValidationError("carry tape archive is not exactly its declared hourly grid")
    if payload.get("source_digest") != source_digest(spot, perp, funding):
        raise CarryValidationError("carry tape archive digest does not match its contents")
    if subset and not exact:
        last = end - pd.Timedelta(hours=1)
        spot = spot.loc[start:last]
        perp = perp.loc[start:last]
        funding = funding.loc[start:last]
    expected_index = pd.date_range(start, end, freq="1h", inclusive="left")
    if not spot.index.equals(expected_index) or not perp.index.equals(expected_index) or not funding.index.equals(expected_index):
        raise CarryValidationError("carry tape archive is not exactly the requested hourly grid")
    return spot, perp, funding



def verdict(phase_b: dict, settlements: int) -> dict:
    reasons = []
    if settlements < MIN_HOLDOUT_SETTLEMENTS:
        reasons.append(f"holdout settlement events {settlements} < {MIN_HOLDOUT_SETTLEMENTS}")
    if phase_b.get("liquidation_index", -1) >= 0:
        reasons.append("isolated-margin liquidation estimate breached in holdout")
    if (phase_b.get("total_net_return") or 0) <= 0:
        reasons.append("stress net return after costs is not positive")
    if (phase_b.get("excess_over_cash_reference") or 0) <= 0:
        reasons.append("stress net return does not beat the cash reference")
    ci = phase_b.get("sharpe_ci_lower")
    if ci is None or ci <= 0:
        reasons.append(f"bootstrap Sharpe CI lower {ci} <= 0")
    pos, total = phase_b.get("walk_forward_profitable"), phase_b.get("walk_forward_total")
    if not total or pos <= total / 2:
        reasons.append(f"walk-forward consistency {pos}/{total} windows profitable (majority required)")
    return {
        "verdict": "validated" if not reasons else "rejected",
        "reasons": reasons,
        "holdout_settlements": settlements,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--symbol", default="BTCUSDT")
    parser.add_argument("--coin", default="BTC")
    parser.add_argument("--start", default="2026-05-21T00:00:00Z")
    parser.add_argument("--end", default=None, help="exclusive UTC hour; default last closed hour")
    parser.add_argument("--split", default="2026-10-01T00:00:00Z")
    parser.add_argument("--output", type=Path, default=None)
    parser.add_argument("--cache", type=Path, default=Path("data/hyperliquid-carry-cache"))
    parser.add_argument("--input", type=Path, default=None, help="pinned tape archive from --archive-input")
    parser.add_argument("--archive-input", type=Path, default=None, help="write the exact fetched tape for later reproduction")
    args = parser.parse_args(argv)

    start = pd.Timestamp(args.start)
    if start.tzinfo is None:
        start = start.tz_localize(UTC)
    end = pd.Timestamp(args.end) if args.end else pd.Timestamp.now(UTC).floor("h")
    if end.tzinfo is None:
        end = end.tz_localize(UTC)
    split = pd.Timestamp(args.split)
    if split.tzinfo is None:
        split = split.tz_localize(UTC)
    for stamp, name in ((start, "start"), (end, "end"), (split, "split")):
        if stamp != stamp.floor("h"):
            raise SystemExit(f"{name} must be a whole UTC hour")
    if not start < split < end:
        raise SystemExit("expected start < split < end")

    if args.input and args.archive_input:
        raise SystemExit("--input and --archive-input cannot be combined")
    if args.input:
        spot, perp, funding = read_tape_archive(args.input, symbol=args.symbol, coin=args.coin, start=start, end=end)
    else:
        last_closed = pd.Timestamp.now(UTC).floor("h")
        if end > last_closed:
            raise SystemExit(f"end must not exceed the last closed UTC hour ({last_closed.isoformat()})")
        spot = fetch_binance_spot_candles(args.symbol, start, end)
        perp = fetch_hyperliquid_candles(args.coin, start, end)
        funding = fetch_hyperliquid_funding(args.coin, start, end)
        if args.archive_input:
            write_tape_archive(
                args.archive_input, symbol=args.symbol, coin=args.coin, start=start, end=end,
                spot=spot, perp=perp, funding=funding,
            )
    cash, cash_digest = load_cash_rates(start, end, cache=args.cache)

    evaluations = {}
    for leverage in (2, 1, 4):
        for label, spot_bps, perp_bps in (
            ("stress", STRESS_SPOT_BPS, STRESS_PERP_BPS),
            ("base", BASE_SPOT_BPS, BASE_PERP_BPS),
        ):
            evaluations[f"{leverage}x-{label}"] = evaluate_carry_tapes(
                spot, perp, funding, split=split, leverage=leverage,
                spot_fee_bps=spot_bps, perp_fee_bps=perp_bps, cash_apr=cash,
            )
    primary = evaluations["2x-stress"]
    split_index = (spot.index >= split).sum()
    primary["gate"] = verdict(primary["phase_b"], int(split_index))

    report = {
        "engine": "hyperliquid-carry-fourth",
        "paper_only": True,
        "symbol": args.symbol,
        "coin": args.coin,
        "start_inclusive": str(start),
        "end_exclusive": str(end),
        "phase_split": str(split),
        "primary": "2x-stress",
        "cost_model_bps": {
            "base": {"spot": BASE_SPOT_BPS, "perp": BASE_PERP_BPS},
            "stress": {"spot": STRESS_SPOT_BPS, "perp": STRESS_PERP_BPS},
        },
        "margin_model": "isolated short-perp margin; adverse hourly high; 5% maintenance estimate; no tiered venue schedule",
        "evaluations": evaluations,
        "tape_archive_input": str(args.input) if args.input else None,
        "tape_archive_written": str(args.archive_input) if args.archive_input else None,
        "cash_sha256": cash_digest,
        "source_digest": source_digest(spot, perp, funding),
        "rows": len(spot),
    }
    text = report_json(report)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text + "\n")
    print(text)
    return report


if __name__ == "__main__":
    try:
        main()
    except CarryValidationError as exc:
        raise SystemExit(f"tape invalid: {exc}") from exc
