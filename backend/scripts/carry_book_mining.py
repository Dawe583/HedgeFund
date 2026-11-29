#!/usr/bin/env python3
"""Pure-carry capacity measurement — the G-verdict's pre-declaration questions.

docs/research/g-verdict-2026-11-28.md §5 relocates the funding edge question
to pure carry capture and names the two questions any declaration must
answer first: directional neutralization and the power precondition. This
script answers both with read-only mining over the stored tapes — zero
sweep compute, zero ledger rows, and every number reproducible from
backend/data/research.db.

The book measured is the honest causal one:

- trailing N-event mean funding regime with a hysteresis band;
- FLAT until the regime commits, then short-perp/long-spot while positive
  (or the mirror while negative), exiting to flat when the regime crosses
  zero — never flipping directly, because a flip doubles transition cost
  for the same capture;
- funding income per unit of notional, credited to the already open leg;
- hedge noise = the measured perp/spot basis path, not an assumption;
- transition costs at production taker fee + slippage on BOTH legs.

Usage: uv run python -m scripts.carry_book_mining [--db PATH] [--regimes 9,21,42] [--thresholds 0.00003,0.00005]
"""

from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path

import numpy as np
import pandas as pd

from trading.carry import BARS_PER_YEAR, LEG_COST, SETTLEMENT_MODEL, CarryBookResult, run_carry_book

SYMBOLS = ("BTCUSDT", "SOLUSDT")
WINDOW_START = "2023-11-01"
WINDOW_END = "2025-11-01"


def load_symbol(conn: sqlite3.Connection, symbol: str) -> dict:
    fr = pd.read_sql(
        "select funding_time, rate from funding_rates where symbol=?"
        " and funding_time >= ? and funding_time < ? order by funding_time",
        conn, params=(symbol, WINDOW_START, WINDOW_END),
    )

    def candles(venue: str) -> pd.DataFrame:
        df = pd.read_sql(
            "select open_time, open, close from candles where symbol=? and timeframe='4h' and venue=?"
            " and open_time >= ? and open_time < ? order by open_time",
            conn, params=(symbol, venue, WINDOW_START, WINDOW_END),
            parse_dates={"open_time": {"utc": True, "format": "mixed"}},
        )
        return df.set_index("open_time")
    perp, spot = candles("binance-usdm"), candles("binance")
    common = perp.index.intersection(spot.index)
    basis = perp.loc[common, "close"] / spot.loc[common, "close"] - 1.0
    return {"funding": fr, "perp": perp, "spot": spot, "basis": basis}


def run_book_path(result: CarryBookResult) -> dict:
    """Measure the full hedged-book path on the shared settlement engine."""
    increments = result.increments
    n_bars = len(increments)
    years = n_bars / BARS_PER_YEAR
    total = float(increments.sum())
    # stationary block bootstrap over per-bar increments — the ledger's own
    # instrument (Politis-Romano, mean block 20) at the book's own cadence.
    rng = np.random.default_rng(42)
    block = 20
    n_boot = 1000
    sharpes = []
    ann = BARS_PER_YEAR
    for _ in range(n_boot):
        idx: list[int] = []
        while len(idx) < n_bars:
            start = int(rng.integers(0, max(1, n_bars - block)))
            idx.extend(range(start, min(start + block, n_bars)))
        sample = increments[np.array(idx[:n_bars])]
        std = sample.std()
        if std > 0:
            sharpes.append(float(sample.mean() / std * np.sqrt(ann)))
    sharpes_arr = np.array(sharpes)
    ci_lo = float(np.percentile(sharpes_arr, 2.5)) if len(sharpes_arr) else float("nan")
    obs = float(increments.mean() / increments.std() * np.sqrt(ann)) if increments.std() > 0 else float("nan")

    noise_event = float(result.funding_capture.std(ddof=0)) if len(result.funding_capture) else 0.0
    return {
        "net_per_year": round(total / years * 100, 2),
        "transitions": result.transitions,
        "sharpe_observed": round(obs, 2),
        "bootstrap_ci_lower": round(ci_lo, 2),
        "mean_capture_per_event_pct": round(result.mean_capture * 100, 5),
        "noise_per_event_pct": round(noise_event * 100, 5),
        "noise_floor_ratio": round(result.noise_floor_ratio, 3) if noise_event else None,
        "total_pct_of_notional": round(total * 100, 2),
    }


def power_pre_check(basis: pd.Series, net_carry_ann_pct: float) -> dict:
    """The second G-verdict question: can this reach the power line at all.

    The hedged book's noise is the basis path (measured, not assumed);
    returns are per-4h-bar because that is the finest tape both venues
    share. The minimum-detectable annualized edge at 80% power follows the
    same normal approximation the ledger's MDS uses, over the noise the
    hedge actually leaves behind — the question is whether the measured
    net carry clears it.
    """
    basis_ret = basis.diff().dropna()
    vol_ann = float(basis_ret.std() * np.sqrt(BARS_PER_YEAR))
    n_years = len(basis_ret) / BARS_PER_YEAR
    # z_alpha(0.05, one-sided) + z_power(0.8) over sqrt(independent periods):
    # settlement income arrives ~3x/day, noise is per-bar — conservative
    # count uses per-bar independence, the pessimistic direction.
    z = 1.645 + 0.842
    n_periods = len(basis_ret)
    mds_ann = float(z / np.sqrt(n_periods) * vol_ann * 100) if n_periods else float("nan")
    return {
        "hedge_noise_vol_ann_pct": round(vol_ann * 100, 2),
        "mds_ann_pct": round(mds_ann, 2),
        "net_carry_ann_pct": net_carry_ann_pct,
        "clears_power_line": bool(net_carry_ann_pct > mds_ann),
        "years": round(n_years, 2),
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=Path(__file__).resolve().parents[1] / "data" / "research.db")
    ap.add_argument("--regimes", default="21")
    ap.add_argument("--thresholds", default="0.00003")
    args = ap.parse_args()
    regimes = [int(x) for x in args.regimes.split(",")]
    thresholds = [float(x) for x in args.thresholds.split(",")]

    conn = sqlite3.connect(f"file:{args.db}?mode=ro", uri=True)
    report = {"window": [WINDOW_START, WINDOW_END], "settlement_model": SETTLEMENT_MODEL, "symbols": {}}
    for sym in SYMBOLS:
        data = load_symbol(conn, sym)
        cells = {}
        for reg_n in regimes:
            for thr in thresholds:
                key = f"regime{reg_n}-thr{int(thr * 1e6)}bp"
                result = run_carry_book(data["funding"], data["perp"], data["spot"],
                                        regime_n=reg_n, band=thr)
                years = len(result.times) / BARS_PER_YEAR
                gross = float(result.funding_capture.sum()) / years
                cost = result.transitions * 2 * LEG_COST / years
                cells[key] = {
                    "transitions": result.transitions,
                    "active_frac": round(len(result.funding_capture) / result.accrual_events, 3),
                    "gross_per_year": round(gross * 100, 2),
                    "cost_per_year": round(cost * 100, 2),
                    "net_per_year": round((gross - cost) * 100, 2),
                    "capture_events": len(result.funding_capture),
                    "path": run_book_path(result),
                }
        best = max(cells.items(), key=lambda kv: kv[1]["net_per_year"])
        power = power_pre_check(data["basis"], best[1]["net_per_year"])
        report["symbols"][sym] = {
            "settlements": result.accrual_events,
            "cells": cells,
            "best_cell": best[0],
            "power_pre_check": power,
        }
    conn.close()
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
