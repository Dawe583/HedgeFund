"""Selective funding carry measured against the cash hurdle — the M family.

Declared in the 2026-12-02 amendment of docs/research/program-2026-11-26.md,
which is binding. Long spot / short perp only: the mirror needs a spot borrow
and no measured borrow tape exists.

Unlike the L book (`trading.carry`), the measured series is the excess over
cash on all capital the pair reserves: `K = 1 + 1/L` per unit notional (spot
fully paid, perp margin `1/L`). Idle capital earns the prior-day 3-month
T-bill yield, so a flat book scores exactly zero excess. The perp's drift
since the last rebalance is tracked; the pair is reset (and charged) when it
reaches half the initial margin, and any 4h high that would breach
maintenance margin is recorded as a liquidation.

Causality: the forecast and its dispersion at settlement i use settlements
before i only; funding is credited to the weight that accrued it; the cash
yield is the latest print on or before the previous UTC day.
"""

from __future__ import annotations

import json
import math
import sqlite3
import time
from dataclasses import dataclass

import numpy as np
import pandas as pd

from trading.carry import (
    ACCRUAL_FLOOR,
    BAR_INTERVAL,
    BARS_PER_YEAR,
    CERTIFIABLE_FUNDING_START,
    LEG_COST,
    CarryTapeError,
    _aligned_tapes,
    _spread_return,
    _utc_index,
)

SETTLEMENT_MODEL = "selective-carry-excess-cash-v1"
MAINTENANCE_MARGIN = 0.004
WEIGHT_STEP = 0.25
SETTLEMENT_YEAR_FRACTION = 8 / (24 * 365)
BAR_YEAR_FRACTION = 4 / (24 * 365)
SETTLEMENTS_PER_YEAR = 3 * 365
CASH_TOLERANCE = pd.Timedelta(days=7)


@dataclass
class SelectiveCarryResult:
    times: pd.DatetimeIndex
    weights: np.ndarray  # perp-short weight per bar, 0..1
    excess: np.ndarray  # per-bar excess over cash, units of committed capital
    on_capital: np.ndarray  # per-bar return on committed capital, cash included
    cash: np.ndarray  # per-bar cash return
    settlement_bars: pd.DatetimeIndex
    transitions: int
    turnover: float
    rebalances: int
    liquidation: pd.Timestamp | None


def target_weight(z: float, held: bool) -> float:
    """Quantized z-score sizing: full size at one dispersion of edge."""
    if not math.isfinite(z) or z <= 0:
        return 0.0
    w = math.floor(min(z, 1.0) / WEIGHT_STEP) * WEIGHT_STEP
    return max(w, WEIGHT_STEP) if held else w


def cash_per_bar(cash_apr: pd.Series, times: pd.DatetimeIndex) -> np.ndarray:
    """Prior-UTC-day T-bill yield (percent APR) for each bar, as a bar return."""
    if cash_apr.empty:
        raise CarryTapeError("no cash-yield tape — stage cash_rates first")
    apr = pd.to_numeric(cash_apr, errors="coerce").dropna().sort_index()
    apr.index = _utc_index(apr.index).normalize()
    apr = apr[~apr.index.duplicated(keep="last")]
    days = times.normalize() - pd.Timedelta(days=1)
    lagged = apr.reindex(days.unique(), method="ffill", tolerance=CASH_TOLERANCE)
    values = lagged.reindex(days).to_numpy(dtype=float)
    if not np.isfinite(values).all():
        raise CarryTapeError("cash-yield tape does not cover every bar within 7 days")
    return values / 100 * BAR_YEAR_FRACTION


def run_selective_book(
    funding: pd.DataFrame,
    perp: pd.DataFrame,
    spot: pd.DataFrame,
    cash_apr: pd.Series,
    *,
    hl: int | None,
    horizon: int | None,
    leverage: float,
) -> SelectiveCarryResult:
    """`hl` None is the always-on control (weight 1 from the first settlement)."""
    if not 1 <= leverage <= 8:
        raise ValueError("leverage must lie in [1, 8] — the crypto_high_risk ceiling")
    times, opens, closes, settlement_bars, rates = _aligned_tapes(funding, perp, spot)
    perp = perp.set_axis(_utc_index(perp.index)).sort_index()
    if "high" not in perp:
        raise CarryTapeError("perp candles need highs for the margin check")
    highs = pd.to_numeric(perp.loc[times, "high"], errors="coerce").to_numpy(dtype=float)
    if not np.isfinite(highs).all() or (highs < np.maximum(opens[:, 0], closes[:, 0])).any():
        raise CarryTapeError("perp highs must be finite and bound the bar")
    cash = cash_per_bar(cash_apr, times)
    capital = 1 + 1 / leverage
    hurdle = cash[times.get_indexer(settlement_bars)] * capital * (SETTLEMENT_YEAR_FRACTION / BAR_YEAR_FRACTION)

    if hl is None:
        z = np.full(len(rates), np.inf)
    else:
        past = pd.Series(rates).ewm(halflife=hl, min_periods=hl)
        forecast = past.mean().shift(1).to_numpy()
        spread = np.maximum(past.std().shift(1).to_numpy(), 1e-6)
        z = (forecast - hurdle - 4 * LEG_COST / horizon) / spread

    settle_idx = times.get_indexer(settlement_bars)
    weights = np.zeros(len(times))
    pnl = np.zeros(len(times))
    w, ref, transitions, turnover, rebalances, liquidation = 0.0, None, 0, 0.0, 0, None
    next_settle = 0
    for k in range(len(times)):
        if next_settle < len(settle_idx) and settle_idx[next_settle] == k:
            i = next_settle
            next_settle += 1
            new = 1.0 if hl is None else target_weight(float(z[i]), held=w > 0)
            pnl[k] += w * rates[i]  # the weight that accrued the settlement
            if k:
                pnl[k] -= w * _spread_return(closes[k - 1:k], opens[k:k + 1])[0]
            if w and new and ref is not None:
                drift = opens[k, 0] / ref - 1
                if abs(drift) >= 1 / (2 * leverage):
                    pnl[k] -= 2 * LEG_COST * new * abs(drift)
                    ref = opens[k, 0]
                    rebalances += 1
            if new != w:
                pnl[k] -= 2 * LEG_COST * abs(new - w)
                transitions += 1
                turnover += abs(new - w)
            ref = None if not new else (opens[k, 0] if not w else ref)
            w = new
            pnl[k] -= w * _spread_return(opens[k:k + 1], closes[k:k + 1])[0]
        elif k and w:
            pnl[k] -= w * _spread_return(closes[k - 1:k], closes[k:k + 1])[0]
        weights[k] = w
        if w and liquidation is None:
            move = highs[k] / ref - 1
            if move >= 1 / leverage - MAINTENANCE_MARGIN * highs[k] / ref:
                liquidation = times[k]

    on_capital = (pnl + (1 - weights) * capital * cash) / capital
    return SelectiveCarryResult(
        times=times,
        weights=weights,
        excess=on_capital - cash,
        on_capital=on_capital,
        cash=cash,
        settlement_bars=settlement_bars,
        transitions=transitions,
        turnover=round(turnover, 4),
        rebalances=rebalances,
        liquidation=liquidation,
    )


def _load_tapes(research_db: str, symbol: str):
    conn = sqlite3.connect(f"file:{research_db.removeprefix('sqlite:///')}?mode=ro", uri=True)
    try:
        start = CERTIFIABLE_FUNDING_START.date().isoformat()
        fr = pd.read_sql(
            "select * from funding_rates where symbol=? and funding_time >= ? order by funding_time",
            conn, params=(symbol.upper(), start),
        )
        if fr.empty:
            raise CarryTapeError(f"no funding events for {symbol} — run ingest first")

        def candles(venue: str, cols: str) -> pd.DataFrame:
            df = pd.read_sql(
                f"select open_time, {cols} from candles where symbol=? and timeframe='4h'"
                " and venue=? and open_time >= ? order by open_time",
                conn, params=(symbol.upper(), venue, start),
            )
            if df.empty:
                raise CarryTapeError(f"no 4h candles for {symbol} on {venue} — run ingest first")
            return df.drop(columns="open_time").set_axis(_utc_index(df["open_time"]))

        try:
            cash = pd.read_sql("select date, apr from cash_rates order by date", conn)
        except pd.errors.DatabaseError as exc:
            raise CarryTapeError("no cash_rates table — stage the cash-yield tape first") from exc
        return (fr, candles("binance-usdm", "open, high, close"), candles("binance", "open, close"),
                cash.set_index("date")["apr"])
    finally:
        conn.close()


def evaluate_selective_candidate(conn, candidate, *, phase: str, research_db: str, seed: int, symbol: str) -> dict:
    """One M cell on one phase: the L accrual gate on the excess-over-cash curve,
    plus rejection on any recorded liquidation (amendment 2026-12-02)."""
    from trading.search import OOS_SPLIT, apply_ledger_power, ledger_append, out_of_sample
    from trading.validation import bootstrap_sharpe_ci, walk_forward_analysis

    if phase not in ("A", "B"):
        raise ValueError(f"phase must be A or B, got {phase!r}")
    started = time.monotonic()
    params = candidate.params
    row = {
        "ts": pd.Timestamp.now(tz="UTC").isoformat(),
        "family": candidate.family,
        "candidate": candidate.name,
        "symbol": symbol.upper(),
        "timeframe": candidate.timeframe,
        "params_json": json.dumps({**params, "settlement_model": SETTLEMENT_MODEL}, sort_keys=True),
        "phase": phase,
        "rails": "n/a — accrual book; margin is checked by the book itself",
        "seed": seed,
        "venue": "binance-usdm+binance-spot",
    }
    try:
        fr, perp, spot, cash = _load_tapes(research_db, symbol)
        if phase == "A":
            last_bar = OOS_SPLIT - pd.Timedelta(BAR_INTERVAL)
            perp, spot = perp.loc[perp.index < OOS_SPLIT], spot.loc[spot.index < OOS_SPLIT]
            if any(not {CERTIFIABLE_FUNDING_START, last_bar}.issubset(leg.index) for leg in (perp, spot)):
                raise CarryTapeError("paired candles must span the declared phase A window")
        result = run_selective_book(fr, perp, spot, cash, hl=params.get("hl"),
                                    horizon=params.get("horizon"), leverage=float(params["leverage"]))
        frame = pd.DataFrame({
            "excess": result.excess,
            "on_capital": result.on_capital,
            "cash": result.cash,
            "weight": result.weights,
            "settled": result.times.isin(result.settlement_bars),
        }, index=result.times)
        sliced = frame if phase == "A" else out_of_sample(frame)
        if sliced.empty:
            raise CarryTapeError(f"no bars in phase {phase} for {symbol}")
    except CarryTapeError as exc:
        row.update(verdict="untestable", reasons_json=json.dumps([str(exc)]),
                   elapsed_s=round(time.monotonic() - started, 2))
        return {"id": ledger_append(conn, row), **row}

    excess = sliced["excess"].to_numpy()
    equity = pd.Series(1.0 + np.cumsum(excess), index=sliced.index)
    bs = bootstrap_sharpe_ci(equity, seed=seed, bars_per_year=BARS_PER_YEAR, initial_capital=1.0)
    wf = walk_forward_analysis(equity, [], n_windows=5, bars_per_year=BARS_PER_YEAR, initial_capital=1.0)
    events = int(sliced["settled"].sum())

    reasons: list[str] = []
    ci_lo = bs.get("ci_lower")
    if "error" in bs:
        reasons.append(f"bootstrap inconclusive: {bs['error']}")
    elif ci_lo is not None and ci_lo <= 0:
        reasons.append(f"excess-over-cash bootstrap Sharpe CI lower {ci_lo} <= 0")
    wf_pos = wf.get("profitable_windows", 0)
    wf_total = wf.get("n_windows", 0) or len(wf.get("windows", []))
    if "error" in wf:
        reasons.append(f"walk-forward inconclusive: {wf['error']}")
    elif wf_total and wf_pos <= wf_total / 2:
        reasons.append(f"walk-forward {wf_pos}/{wf_total} windows beat cash (majority required)")
    if events < ACCRUAL_FLOOR:
        reasons.append(f"settlement events {events} < accrual floor {ACCRUAL_FLOOR}")
    liquidated = result.liquidation is not None and result.liquidation >= sliced.index[0]
    if liquidated:
        reasons.append(f"perp liquidation at {result.liquidation.isoformat()}")
    verdict = "validated" if not reasons else "rejected"
    if "error" in bs or "error" in wf:
        verdict = "untestable"
        reasons.insert(0, "statistics inconclusive — an empty verdict, not evidence")

    years = len(sliced) / BARS_PER_YEAR
    weight = sliced["weight"]
    transitions = int((weight.diff().fillna(weight) != 0).sum())
    diagnostics = {
        "on_capital_pct_yr": round(float(sliced["on_capital"].sum() / years * 100), 3),
        "cash_pct_yr": round(float(sliced["cash"].sum() / years * 100), 3),
        "excess_pct_yr": round(float(excess.sum() / years * 100), 3),
        "active_frac": round(float((weight > 0).mean()), 3),
        "mean_weight": round(float(weight.mean()), 3),
        "transitions": transitions,
        "rebalances_full_run": result.rebalances,
        "accrual_events": events,
        "leverage": params["leverage"],
    }
    peak = equity.cummax()
    gains, losses = excess[excess > 0].sum(), -excess[excess < 0].sum()
    row.update({
        "verdict": verdict,
        "trades_n": transitions,
        "permutation_p": None,
        "sharpe_ci_lo": ci_lo,
        "sharpe_ci_hi": bs.get("ci_upper"),
        "wf_positive": wf_pos,
        "wf_total": wf_total,
        "sharpe": bs.get("observed_sharpe"),
        "profit_factor": float(gains / losses) if losses > 0 else None,
        "max_dd_pct": round(float(((equity - peak) / peak).min() * 100), 3),
        "data_start": str(sliced.index[0]),
        "data_end": str(sliced.index[-1]),
        "data_rows": len(sliced),
        "reasons_json": json.dumps(reasons + [
            "excess over prior-day DGS3MO on committed capital 1 + 1/L; permutation/MC NULL — accrual book",
            f"diagnostics: {json.dumps(diagnostics, sort_keys=True)}",
        ]),
        "elapsed_s": round(time.monotonic() - started, 2),
        "wf_windows_json": json.dumps(wf.get("windows", [])),
    })
    apply_ledger_power(conn, row, bs)
    return {"id": ledger_append(conn, row), **row}
