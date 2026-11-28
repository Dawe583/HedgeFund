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
- funding income exactly as the kernel settles it (qty × mark × rate,
  receiving side positive);
- hedge noise = the measured perp/spot basis path, not an assumption;
- transition costs at production taker fee + slippage on BOTH legs.

Usage: uv run python scripts/carry_book_mining.py [--db PATH] [--regimes 9,21,42] [--thresholds 0.00003,0.00005]
"""

from __future__ import annotations

import argparse
import json
import sqlite3

import numpy as np
import pandas as pd

SYMBOLS = ("BTCUSDT", "SOLUSDT")
WINDOW_START = "2023-11-01"
WINDOW_END = "2025-11-01"
FEE_PCT = 0.045  # production taker fee, per leg
SLIP_PCT = 0.04  # production slippage at 2bp per side, per leg
LEG_COST = (FEE_PCT + SLIP_PCT) / 100  # one transition, one leg
SETTLEMENTS_PER_YEAR = 3 * 365
BARS_PER_YEAR = 6 * 365  # 4h


def load_symbol(conn: sqlite3.Connection, symbol: str) -> dict:
    fr = pd.read_sql(
        "select funding_time, rate, mark_price from funding_rates where symbol=?"
        " and funding_time >= ? and funding_time < ? order by funding_time",
        conn, params=(symbol, WINDOW_START, WINDOW_END), parse_dates=["funding_time"],
    )
    def closes(venue: str) -> pd.Series:
        df = pd.read_sql(
            "select open_time, close from candles where symbol=? and timeframe='4h' and venue=?"
            " and open_time >= ? and open_time < ? order by open_time",
            conn, params=(symbol, venue, WINDOW_START, WINDOW_END), parse_dates=["open_time"],
        )
        return df.set_index("open_time")["close"]
    perp, spot = closes("binance-usdm"), closes("binance")
    common = perp.index.intersection(spot.index)
    basis = (perp.loc[common] / spot.loc[common] - 1.0)
    return {"funding": fr, "perp": perp, "spot": spot, "basis": basis}


def run_book(rates: np.ndarray, regime_n: int, threshold: float) -> dict:
    """The causal hysteresis state machine over one settlement series.

    Position state in {-1 short-perp, 0 flat, +1 long-perp}. A short-perp
    position RECEIVES +rate per settlement per unit notional; a long-perp
    position receives -rate. The regime is the trailing mean of the last
    `regime_n` events, shifted one so the decision at settlement t uses
    only settlements strictly before t — causal by construction.
    """
    regime = pd.Series(rates).rolling(regime_n, min_periods=max(3, regime_n // 3)).mean().shift(1).to_numpy()
    pos = 0
    transitions = 0
    capture = []
    event_pos = []
    for i, rate in enumerate(rates):
        reg = regime[i] if not np.isnan(regime[i]) else 0.0
        newpos = pos
        if pos == 0:
            if reg > threshold:
                newpos = -1
            elif reg < -threshold:
                newpos = 1
        elif pos == -1 and reg < 0:
            newpos = 0
        elif pos == 1 and reg > 0:
            newpos = 0
        if newpos != pos:
            transitions += 1
            pos = newpos
        event_pos.append(pos)
        if pos != 0:
            capture.append(-pos * rate)
    cap = np.array(capture) if capture else np.zeros(0)
    n = len(rates)
    years = n / SETTLEMENTS_PER_YEAR
    gross = float(cap.sum() / years) if len(cap) else 0.0
    transition_cost = transitions * 2 * LEG_COST  # both legs per transition
    cost_ann = transition_cost / years
    active = float(np.mean([p != 0 for p in event_pos]))
    return {
        "transitions": transitions,
        "active_frac": round(active, 3),
        "gross_per_year": round(gross * 100, 2),
        "cost_per_year": round(cost_ann * 100, 2),
        "net_per_year": round((gross - cost_ann) * 100, 2),
        "capture_events": len(cap),
    }

def run_book_path(data: dict, regime_n: int, threshold: float, notional: float = 1.0) -> dict:
    """The full hedged-book PnL path on the 4h grid — the honest risk measurement.

    Timing exactness: every settlement lands on a 4h bar open (00/08/16 UTC
    are all grid points), and the book's transitions are settlement-driven,
    so the per-bar decomposition has no intrabar approximation anywhere:

    - funding cash at settlement bars: -pos * rate * notional — a short-perp
      position receives positive funding, the kernel's own accounting;
    - hedge noise every bar: pos * (perp_ret - spot_ret) * notional — the
      measured basis move the pair is exposed to, both venues' real closes;
    - transition costs at the settlement bar they happen: production taker
      fee + slippage on BOTH legs.

    Statistics run on per-bar increments with the ledger's own instrument
    (stationary block bootstrap), plus the noise-floor measurement: how far
    the received mean rate sits above the noise of a single event.
    """
    rates = data["funding"]["rate"].to_numpy()
    times = pd.DatetimeIndex(pd.to_datetime(data["funding"]["funding_time"], utc=True, format="mixed")).tz_localize(None)
    regime = pd.Series(rates).rolling(regime_n, min_periods=max(3, regime_n // 3)).mean().shift(1).to_numpy()

    # the causal hysteresis state machine, indexed by settlement
    pos_events = np.zeros(len(rates), dtype=int)
    transitions = 0
    pos = 0
    for i in range(len(rates)):
        reg = regime[i] if not np.isnan(regime[i]) else 0.0
        newpos = pos
        if pos == 0:
            if reg > threshold:
                newpos = -1
            elif reg < -threshold:
                newpos = 1
        elif pos == -1 and reg < 0:
            newpos = 0
        elif pos == 1 and reg > 0:
            newpos = 0
        if newpos != pos:
            transitions += 1
            pos = newpos
        pos_events[i] = pos

    # per-bar decomposition on the shared 4h grid of both venues. Position
    # state at bar t is the state after the most recent settlement at or
    # before t — the settlement open IS a bar open, so state changes apply
    # from the settlement bar's own increment onward, causal by construction.
    perp, spot = data["perp"], data["spot"]
    common = perp.index.intersection(spot.index).sort_values()
    if getattr(common, "tz", None) is not None:
        common = common.tz_localize(None)
    perp_ret = perp.loc[common].pct_change().fillna(0.0).to_numpy()
    spot_ret = spot.loc[common].pct_change().fillna(0.0).to_numpy()
    n_bars = len(common)
    increments = np.zeros(n_bars)
    pos_bars = np.zeros(n_bars, dtype=int)
    event_bar = np.array([int(np.searchsorted(common.values, np.datetime64(t))) for t in times])

    cursor = 0
    state = 0
    for b in range(n_bars):
        while cursor < len(times) and event_bar[cursor] == b:
            state = pos_events[cursor]
            cursor += 1
        pos_bars[b] = state

    # funding cash at settlement bars — credited to the position state that
    # ACCRUED it, i.e. the state before this settlement's transition: a book
    # that enters at the settlement instant was not there for the accrual
    # period, and pretending otherwise is one free settlement per transition.
    # Transition costs land at the same bar, production taker+slip both legs.
    prev_pos = 0
    for i in range(len(times)):
        b = event_bar[i]
        if b < n_bars:
            if prev_pos != 0:
                increments[b] += -prev_pos * rates[i] * notional
            if pos_events[i] != prev_pos:
                increments[b] -= 2 * LEG_COST * notional
        prev_pos = pos_events[i]
    # hedge noise on every bar the book is positioned
    increments += pos_bars * (perp_ret - spot_ret) * notional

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

    # noise floor: capture scales with the mean rate the uncrowded side
    # receives. If the structural positive mean is regime luck rather than
    # a transfer premium, the book's edge is the mean/noise ratio — small
    # ratios die in regime shifts regardless of what the bootstrap says.
    active = pos_events != 0
    received = -pos_events[active] * rates[active]
    mean_capture = float(received.mean()) if len(received) else 0.0
    noise_event = float(received.std()) if len(received) else 0.0

    return {
        "net_per_year": round(total / years / notional * 100, 2),
        "transitions": transitions,
        "sharpe_observed": round(obs, 2),
        "bootstrap_ci_lower": round(ci_lo, 2),
        "mean_capture_per_event_pct": round(mean_capture * 100, 5),
        "noise_per_event_pct": round(noise_event * 100, 5),
        "noise_floor_ratio": round(mean_capture / noise_event, 3) if noise_event else None,
        "total_pct_of_notional": round(total / notional * 100, 2),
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
    ap.add_argument("--db", default="/Users/dawe/Developer/HedgeFund/backend/data/research.db")
    ap.add_argument("--regimes", default="21")
    ap.add_argument("--thresholds", default="0.00003")
    args = ap.parse_args()
    regimes = [int(x) for x in args.regimes.split(",")]
    thresholds = [float(x) for x in args.thresholds.split(",")]

    conn = sqlite3.connect(f"file:{args.db}?mode=ro", uri=True)
    report = {"window": [WINDOW_START, WINDOW_END], "symbols": {}}
    for sym in SYMBOLS:
        data = load_symbol(conn, sym)
        rates = data["funding"]["rate"].to_numpy()
        cells = {}
        for reg_n in regimes:
            for thr in thresholds:
                key = f"regime{reg_n}-thr{int(thr * 1e6)}bp"
                cells[key] = run_book(rates, reg_n, thr)
                cells[key]["path"] = run_book_path(data, reg_n, thr)
        best = max(cells.items(), key=lambda kv: kv[1]["net_per_year"])
        power = power_pre_check(data["basis"], best[1]["net_per_year"])
        report["symbols"][sym] = {
            "settlements": len(rates),
            "cells": cells,
            "best_cell": best[0],
            "power_pre_check": power,
        }
    conn.close()
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
