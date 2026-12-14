"""Descriptive baseline/carry portfolio comparison before the sealed holdout.

    uv run --locked python -m scripts.compare_carry_portfolio --output data/carry-portfolio-comparison.json

Default window: 2026-10-01 through 2026-12-07 00:00 UTC, end exclusive. The
script refuses later ends because the repository's 26-week portfolio holdout is
sealed from that instant until 2027-06-07. This is therefore *not* independent
out-of-sample evidence: it is a transparent arithmetic overlay on a historical
window already adjacent to prior research. The live three-book Pi portfolio has
no cloud-visible equity tape, so the baseline is the frozen BTC/SP500 research
portfolio protocol, not the live desk's measured performance.

The blend is fixed at inception: 75% baseline plus 25% carry, representing one
equal-weight fourth sleeve beside three existing books. It is not a fitted or
selected allocation, and a favorable number would not validate or promote the
rejected carry engine.
"""

import argparse
from datetime import UTC
import json
from pathlib import Path

import httpx
import numpy as np
import pandas as pd

from scripts.hyperliquid_leverage import fetch_tape
from scripts.validate_hyperliquid_carry import read_tape_archive
from trading.hyperliquid_carry import (
    CarryValidationError,
    cash_reference_return,
    equity_with_entry,
    fetch_binance_spot_candles,
    fetch_hyperliquid_candles,
    fetch_hyperliquid_funding,
    load_cash_rates,
    period_returns,
    replay_carry,
    report_json,
    source_digest,
)
from trading.portfolio_replay import ASSETS, BAR, HOLDOUT_START, INITIAL_CASH, WARMUP, build_report

STRESS_SPOT_BPS = 25.0
STRESS_PERP_BPS = 24.5
PRIMARY_LEVERAGE = 2.0
CARRY_WEIGHT = 0.25


def ms(day: pd.Timestamp) -> int:
    return int(day.timestamp() * 1000)


def baseline_input(start: pd.Timestamp, end: pd.Timestamp, cache: Path) -> tuple[bytes, str]:
    cache.mkdir(parents=True, exist_ok=True)
    path = cache / f"portfolio-baseline-{start:%Y%m%d}-{end:%Y%m%d}.json"
    if path.exists():
        return path.read_bytes(), str(path)
    payload = {}
    with httpx.Client(timeout=30) as client:
        for asset in ASSETS:
            tape = fetch_tape(client, asset, ms(start) - WARMUP, ms(end))
            payload[asset] = [
                [int(ts), *bar.tolist(), *funding.tolist()]
                for ts, bar, funding in zip(tape.time, tape.ohlcv, tape.funding, strict=True)
            ]
    raw = json.dumps(payload, separators=(",", ":"), allow_nan=False).encode()
    path.write_bytes(raw)
    return raw, str(path)


def metric(series: pd.Series) -> dict:
    if len(series) < 2 or not np.isfinite(series).all() or (series <= 0).any():
        raise CarryValidationError("portfolio comparison series must be positive and finite")
    total = float(series.iloc[-1] / series.iloc[0] - 1)
    elapsed_years = (series.index[-1] - series.index[0]).total_seconds() / (365.2425 * 86_400)
    peaks = series.cummax()
    return {
        "total_net_return": total,
        "annualized_geometric_projection": float((1 + total) ** (1 / elapsed_years) - 1) if total > -1 else -1.0,
        "observed_year_fraction": elapsed_years,
        "max_drawdown": float((series / peaks - 1).min()),
        "weekly_returns": period_returns(series, "W"),
        "monthly_returns": period_returns(series, "ME"),
    }


def aligned_series(baseline_report: dict, carry_result, start: pd.Timestamp, end: pd.Timestamp) -> pd.DataFrame:
    bars = int((end - start).total_seconds() * 1000 // BAR)
    closes = pd.date_range(start + pd.Timedelta(milliseconds=BAR), periods=bars, freq=f"{BAR}ms")
    columns = {}
    for rule in ("trend", "passive"):
        case = next(row for row in baseline_report["cases"] if row["profile"] == "crypto_tilted" and row["rule"] == rule)
        nav = case["stress"].get("nav")
        if not nav:
            raise CarryValidationError(f"baseline {rule} replay did not record NAV")
        if len(nav) != bars:
            raise CarryValidationError(f"baseline {rule} NAV length {len(nav)} != {bars} bars")
        columns[f"baseline_{rule}"] = pd.Series([1.0, *(np.asarray(nav) / INITIAL_CASH)], index=[start, *closes])
    carry_equity = equity_with_entry(carry_result) / carry_result.committed_capital
    columns["carry"] = carry_equity
    combined = pd.concat(columns, axis=1, join="inner").dropna()
    if len(combined) != len(columns["baseline_trend"]):
        missing = columns["baseline_trend"].index.difference(combined.index)
        raise CarryValidationError(f"carry tape misses baseline marks, first {missing[0] if len(missing) else 'unknown'}")
    combined["blend"] = (1 - CARRY_WEIGHT) * combined.baseline_trend + CARRY_WEIGHT * combined.carry
    return combined


def compare(start: pd.Timestamp, end: pd.Timestamp, cache: Path, tape_input: Path | None = None) -> dict:
    raw, cache_path = baseline_input(start, end, cache)
    baseline_report = build_report(raw, ms(start), ms(end), synthetic=False, record_nav=True)
    if tape_input:
        spot, perp, funding = read_tape_archive(
            tape_input, symbol="BTCUSDT", coin="BTC", start=start, end=end, allow_subset=True,
        )
    else:
        spot = fetch_binance_spot_candles("BTCUSDT", start, end)
        perp = fetch_hyperliquid_candles("BTC", start, end)
        funding = fetch_hyperliquid_funding("BTC", start, end)
    carry_result = replay_carry(
        spot, perp, funding, leverage=PRIMARY_LEVERAGE,
        spot_fee_bps=STRESS_SPOT_BPS, perp_fee_bps=STRESS_PERP_BPS,
    )
    combined = aligned_series(baseline_report, carry_result, start, end)
    cash, cash_digest = load_cash_rates(start, end, cache=cache)
    cash_total = cash_reference_return(cash, start, end)
    metrics = {name: metric(combined[name]) for name in ("baseline_trend", "baseline_passive", "carry", "blend")}
    incremental = metrics["blend"]["total_net_return"] - metrics["baseline_trend"]["total_net_return"]
    return {
        "comparison": "baseline-research-portfolio-with-and-without-carry",
        "evidence_class": "descriptive_historical_overlay_not_independent_oos",
        "paper_only": True,
        "promotion": "refused_carry_gate_failed",
        "start_inclusive": str(start),
        "end_exclusive": str(end),
        "sealed_holdout_start": HOLDOUT_START,
        "baseline_protocol": "portfolio-replay-v1 crypto_tilted trend stress",
        "carry_protocol": "BTC Binance-spot/Hyperliquid-perp 2x stress",
        "allocation_fixed_at_inception": {"baseline": 1 - CARRY_WEIGHT, "carry": CARRY_WEIGHT},
        "allocation_rationale": "one equal fourth sleeve beside three existing books; not fitted or selected",
        "existing_carry_engine_note": "the carry hypothesis and paper book predate this work; the new contribution is validation, native replay and prospective machinery, not a second independent carry alpha",
        "metrics": metrics,
        "incremental_blend_minus_baseline": incremental,
        "incremental_formula": "0.25 * (carry total return - baseline total return)",
        "incremental_formula_check": 0.25 * (metrics["carry"]["total_net_return"] - metrics["baseline_trend"]["total_net_return"]),
        "cash_reference_return": cash_total,
        "cash_sha256": cash_digest,
        "baseline_input_sha256": baseline_report["input_sha256"],
        "baseline_input_cache": cache_path,
        "carry_source_digest": source_digest(spot, perp, funding),
        "carry_tape_archive_input": str(tape_input) if tape_input else None,
        "rows_aligned": len(combined),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", type=pd.Timestamp, default=pd.Timestamp("2026-10-01T00:00:00Z"))
    parser.add_argument("--end", type=pd.Timestamp, default=pd.Timestamp("2026-12-07T00:00:00Z"))
    parser.add_argument("--cache", type=Path, default=Path("data/hyperliquid-carry-cache"))
    parser.add_argument("--input", type=Path, default=None, help="pinned carry tape archive; a superset window is sliced exactly")
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args(argv)
    start, end = args.start, args.end
    if start.tzinfo is None:
        start = start.tz_localize(UTC)
    if end.tzinfo is None:
        end = end.tz_localize(UTC)
    sealed = pd.Timestamp(HOLDOUT_START, tz=UTC)
    if end > sealed:
        raise SystemExit(f"end must not cross the sealed portfolio holdout at {sealed}")
    if start >= end or start != start.floor("1D") or end != end.floor("1D"):
        raise SystemExit("expected ordered UTC midnight boundaries")
    report = compare(start, end, args.cache, tape_input=args.input)
    text = report_json(report)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text + "\n")
    print(text)


if __name__ == "__main__":
    main()
