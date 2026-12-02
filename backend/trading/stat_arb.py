"""Cointegration stat-arb pairs on Binance USD-M perps — the N family.

Declared in the 2026-12-02 (second) amendment of
docs/research/program-2026-11-26.md, which is binding.

Both legs are USD-M perpetuals: no spot borrow is assumed anywhere, and
the measured funding of each leg lands in the book (the long leg pays,
the short leg receives). The spread is Engle-Granger — a causal trailing
OLS of log Y on log X — gated by an ADF p-value on the window's residuals,
an Ornstein-Uhlenbeck half-life from the lagged-spread regression, and a
Johansen trace recomputed every 6 bars and recorded as a diagnostic — the
trace test has little power at these window sizes, so the entry gate is the
ADF p-value plus the OU half-life bounds. Signals are evaluated at bar
close and fill at the next bar's open.

Causality: everything indexed at t uses only closes at or before t; the
funding credit belongs to the position that held the settlement; a hedge
rebalance uses the signal bar's estimate against the live price ratio; the
cash yield is the prior UTC day's DGS3MO. The measured series is the
excess over cash on committed capital K = (1 + h)/L, so a flat book scores
exactly zero — the same convention as the M family.
"""

from __future__ import annotations

import json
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
    _utc_index,
)
from trading.selective_carry import MAINTENANCE_MARGIN, cash_per_bar

SETTLEMENT_MODEL = "perp-pair-4h-open-fills-v1"
SETTLEMENT_INTERVAL = "8h"
SETTLEMENT_JITTER = pd.Timedelta(seconds=1)
ADF_MAXLAG = 1
ADF_ENTER_P = 0.10
ADF_EXIT_P = 0.15
JOHANSEN_CADENCE = 6  # bars — a daily second opinion, carried forward
JOHANSEN_K_AR_DIFF = 1
HEDGE_DRIFT_BAND = 0.25  # rebalance the X leg when live beta*Px/Py drifts 25%
MIN_ENTRIES = 8  # a phase with fewer entries is thin evidence, declared


@dataclass
class PairPanel:
    """Causal cointegration state for one (Y, X) pair at one lookback."""

    z: np.ndarray
    beta: np.ndarray
    adf_p: np.ndarray
    half_life: np.ndarray
    johansen_pass: np.ndarray  # bool, carried forward between recomputes


@dataclass
class PairsBookResult:
    times: pd.DatetimeIndex
    positions: np.ndarray  # p in {-1,0,+1} per bar
    hedge: np.ndarray  # held h (X notional per unit Y) per bar, nan when flat
    excess: np.ndarray
    on_capital: np.ndarray
    cash: np.ndarray
    capital: np.ndarray
    settlement_bars: pd.DatetimeIndex
    transitions: int
    entries: int
    turnover: float
    rebalances: int
    liquidation: pd.Timestamp | None


def cointegration_panel(
    log_y: np.ndarray,
    log_x: np.ndarray,
    *,
    lookback: int,
    johansen_cadence: int = JOHANSEN_CADENCE,
    compute_adf: bool = True,
) -> PairPanel:
    """Rolling Engle-Granger state. Bar t uses closes [t-W+1, t] only."""
    from statsmodels.tsa.stattools import adfuller
    from statsmodels.tsa.vector_ar.vecm import coint_johansen

    ly, lx = np.asarray(log_y, dtype=float), np.asarray(log_x, dtype=float)
    n = len(ly)
    if ly.shape != lx.shape or n < lookback + 2:
        raise CarryTapeError("paired log prices must match and exceed the lookback")
    if not (np.isfinite(ly).all() and np.isfinite(lx).all()):
        raise CarryTapeError("paired log prices must be finite")

    c_ly = np.r_[0.0, np.cumsum(ly)]
    c_lx = np.r_[0.0, np.cumsum(lx)]
    c_lxy = np.r_[0.0, np.cumsum(lx * ly)]
    c_lxx = np.r_[0.0, np.cumsum(lx * lx)]
    c_lyy = np.r_[0.0, np.cumsum(ly * ly)]
    w = lookback
    idx = np.arange(w - 1, n)
    sx = c_lx[w:] - c_lx[:-w]
    sy = c_ly[w:] - c_ly[:-w]
    sxx = c_lxx[w:] - c_lxx[:-w]
    sxy = c_lxy[w:] - c_lxy[:-w]
    syy = c_lyy[w:] - c_lyy[:-w]
    sxx_c = sxx - sx * sx / w
    sxy_c = sxy - sx * sy / w
    syy_c = syy - sy * sy / w
    beta_w = np.full(len(idx), np.nan)
    valid = sxx_c > 0
    beta_w[valid] = sxy_c[valid] / sxx_c[valid]
    alpha_w = (sy - beta_w * sx) / w
    rss = np.maximum(syy_c - beta_w * sxy_c, 0.0)
    resid_sd = np.sqrt(rss / w)

    beta = np.full(n, np.nan)
    alpha = np.full(n, np.nan)
    z = np.full(n, np.nan)
    beta[idx], alpha[idx] = beta_w, alpha_w
    spread_now = ly[idx] - alpha_w - beta_w * lx[idx]
    ok = resid_sd > 0
    z[idx[ok]] = spread_now[ok] / resid_sd[ok]

    adf_p = np.full(n, np.nan)
    half_life = np.full(n, np.nan)
    joh = np.zeros(n, dtype=bool)
    last_joh = False
    for pos, t in enumerate(idx):
        wy = ly[t - w + 1:t + 1]
        wx = lx[t - w + 1:t + 1]
        if not valid[pos]:
            continue
        resid = wy - alpha_w[pos] - beta_w[pos] * wx
        d = np.diff(resid)
        lag = resid[:-1]
        lag_c = lag - lag.mean()
        denom = float(lag_c @ lag_c)
        if denom > 0:
            b = float((d - d.mean()) @ lag_c) / denom
            half_life[t] = -np.log(2.0) / b if b < 0 else np.inf
        if compute_adf:
            try:
                adf_p[t] = float(adfuller(resid, maxlag=ADF_MAXLAG, regression="c", autolag=None)[1])
            except (ValueError, np.linalg.LinAlgError):
                adf_p[t] = np.nan
        if pos % johansen_cadence == 0:
            try:
                res = coint_johansen(np.column_stack([wy, wx]), det_order=0, k_ar_diff=JOHANSEN_K_AR_DIFF)
                last_joh = bool(res.lr1[0] > res.cvt[0, 1])  # reject r = 0 at 5%
            except (ValueError, np.linalg.LinAlgError):
                last_joh = False
        joh[t] = last_joh
    return PairPanel(z=z, beta=beta, adf_p=adf_p, half_life=half_life, johansen_pass=joh)


def _aligned_pair(funding_y, funding_x, leg_y, leg_x):
    """Shared 4h grid of two perp tapes plus their 8h funding events."""
    legs = []
    for leg in (leg_y, leg_x):
        leg = leg.set_axis(_utc_index(leg.index)).sort_index()
        if leg.index.hasnans or not leg.index.is_unique:
            raise CarryTapeError("perp candle timestamps must be valid unique UTC times")
        if not {"open", "high", "low", "close"}.issubset(leg.columns):
            raise CarryTapeError("perp candles must include opens, highs, lows, closes")
        legs.append(leg)
    common = legs[0].index.intersection(legs[1].index)
    if common.empty:
        raise CarryTapeError("no shared 4h bars between the two perp tapes")
    start, end = max(legs[0].index[0], legs[1].index[0]), min(legs[0].index[-1], legs[1].index[-1])
    expected = pd.date_range(start.ceil(BAR_INTERVAL), end, freq=BAR_INTERVAL)
    if not common.equals(expected):
        raise CarryTapeError("paired perp candles must cover a continuous UTC 4h grid")
    cols = ["open", "high", "low", "close"]
    arrs = [
        leg.loc[common, cols].apply(pd.to_numeric, errors="coerce").to_numpy(dtype=float)
        for leg in legs
    ]
    if any(not np.isfinite(a).all() or (a <= 0).any() for a in arrs):
        raise CarryTapeError("perp OHLC must be finite and positive")
    opens = np.column_stack([a[:, 0] for a in arrs])
    highs = np.column_stack([a[:, 1] for a in arrs])
    lows = np.column_stack([a[:, 2] for a in arrs])
    closes = np.column_stack([a[:, 3] for a in arrs])

    settle_bars = common[common == common.floor(SETTLEMENT_INTERVAL)]
    if settle_bars.empty:
        raise CarryTapeError("no scheduled 8h settlement bars on the shared grid")
    rates = []
    for fr in (funding_y, funding_x):
        raw = _utc_index(fr["funding_time"])
        aligned = raw.round(SETTLEMENT_INTERVAL)
        in_window = (aligned >= start) & (aligned <= end)
        if raw.hasnans or (abs(raw[in_window] - aligned[in_window]) > SETTLEMENT_JITTER).any():
            raise CarryTapeError("off-schedule funding timestamp")
        if not aligned[in_window].equals(settle_bars):
            raise CarryTapeError("funding must cover each scheduled 8h settlement exactly once and in order")
        r = pd.to_numeric(fr.loc[in_window, "rate"], errors="coerce").to_numpy(dtype=float)
        if not np.isfinite(r).all():
            raise CarryTapeError("funding rates must be finite")
        rates.append(r)
    return common, opens, highs, lows, closes, settle_bars, rates[0], rates[1]


def run_pairs_book(
    funding_y: pd.DataFrame,
    funding_x: pd.DataFrame,
    leg_y: pd.DataFrame,
    leg_x: pd.DataFrame,
    cash_apr: pd.Series,
    *,
    lookback: int,
    entry_z: float,
    exit_z: float,
    stop_z: float,
    hl_min: float,
    hl_max: float,
    leverage: float,
    gated: bool = True,
) -> PairsBookResult:
    """The causal pairs book. p=+1 is long the spread: long Y, short h·X."""
    if not 1 <= leverage <= 8:
        raise ValueError("leverage must lie in [1, 8] — the crypto_high_risk ceiling")
    if not (0 < exit_z < entry_z < stop_z):
        raise ValueError("need 0 < exit_z < entry_z < stop_z")
    if not 0 < hl_min < hl_max:
        raise ValueError("need 0 < hl_min < hl_max")
    times, opens, highs, lows, closes, settlement_bars, rates_y, rates_x = _aligned_pair(
        funding_y, funding_x, leg_y, leg_x)
    cash = cash_per_bar(cash_apr, times)
    panel = cointegration_panel(np.log(closes[:, 0]), np.log(closes[:, 1]), lookback=lookback)

    n = len(times)
    settle_idx = times.get_indexer(settlement_bars)
    is_settle = np.zeros(n, dtype=bool)
    is_settle[settle_idx] = True
    settle_pos = {bar: i for i, bar in enumerate(settle_idx)}

    pnl = np.zeros(n)
    positions = np.zeros(n)
    hedge_arr = np.full(n, np.nan)
    capital = np.full(n, np.nan)
    p, h = 0, np.nan
    ref_y = ref_x = np.nan  # per-leg margin anchors (entry/rebalance open)
    transitions = entries = rebalances = 0
    turnover = 0.0
    liquidation = None

    def gate_ok(t: int) -> bool:
        if not gated:
            return True
        hl = panel.half_life[t]
        return (np.isfinite(panel.adf_p[t]) and panel.adf_p[t] < ADF_ENTER_P
                and np.isfinite(hl) and hl_min <= hl <= hl_max)

    def gate_broken(t: int) -> bool:
        if not gated:
            return False
        hl = panel.half_life[t]
        adf = panel.adf_p[t]
        return (not np.isfinite(adf) or adf > ADF_EXIT_P
                or not np.isfinite(hl) or hl < hl_min or hl > hl_max)

    for k in range(n):
        sig = k - 1
        # funding belongs to the position that held the settlement
        if is_settle[k] and p:
            i = settle_pos[k]
            pnl[k] += p * (h * rates_x[i] - rates_y[i])
        if k:
            # prior position marks close_{k-1} -> open_k
            if p:
                pnl[k] += p * (opens[k, 0] / closes[k - 1, 0] - 1) - p * h * (opens[k, 1] / closes[k - 1, 1] - 1)
            z = panel.z[sig]
            target = p
            if p == 0:
                if np.isfinite(z) and z < -entry_z and gate_ok(sig):
                    target = 1
                elif np.isfinite(z) and z > entry_z and gate_ok(sig):
                    target = -1
            else:
                if not np.isfinite(z) or abs(z) < exit_z or abs(z) > stop_z or gate_broken(sig):
                    target = 0
            if target != p:
                h_new = h if target == 0 else panel.beta[sig] * closes[sig, 1] / closes[sig, 0]
                if target != 0 and (not np.isfinite(h_new) or h_new <= 0):
                    target = 0  # degenerate hedge — stay flat, no fill
                    h_new = h
                pnl[k] -= LEG_COST * (1 + (h_new if target else h)) * abs(target - p)
                transitions += 1
                turnover += abs(target - p)
                if target != 0:
                    entries += 1
                    h = h_new
                    ref_y, ref_x = opens[k]
                p = target
            elif p:
                # hedge-drift rebalance: live beta ratio vs held h, at the open
                h_live = panel.beta[sig] * opens[k, 1] / opens[k, 0]
                if np.isfinite(h_live) and h_live > 0 and abs(h_live / h - 1) > HEDGE_DRIFT_BAND:
                    pnl[k] -= LEG_COST * abs(h_live - h)
                    h = h_live
                    ref_x = opens[k, 1]
                    rebalances += 1
            if p:
                pnl[k] += p * (closes[k, 0] / opens[k, 0] - 1) - p * h * (closes[k, 1] / opens[k, 1] - 1)
        positions[k] = p
        hedge_arr[k] = h
        capital[k] = (1 + h) / leverage if np.isfinite(h) else np.nan
        if p and liquidation is None and k:
            # per-leg maintenance-margin check since the leg's anchor
            for leg in (0, 1):
                q = p if leg == 0 else -p * h
                ref = ref_y if leg == 0 else ref_x
                if q < 0:  # short leg breaches on highs
                    move = highs[k, leg] / ref - 1
                    if move >= 1 / leverage - MAINTENANCE_MARGIN * highs[k, leg] / ref:
                        liquidation = times[k]
                else:  # long leg breaches on lows
                    move = lows[k, leg] / ref - 1
                    if move <= -1 / leverage + MAINTENANCE_MARGIN * lows[k, leg] / ref:
                        liquidation = times[k]

    capital = np.where(np.isfinite(capital), capital, 2 / leverage)
    on_capital = pnl / capital + (1 - np.abs(positions)) * cash
    return PairsBookResult(
        times=times, positions=positions, hedge=hedge_arr,
        excess=on_capital - cash, on_capital=on_capital, cash=cash, capital=capital,
        settlement_bars=settlement_bars, transitions=transitions, entries=entries,
        turnover=round(turnover, 4), rebalances=rebalances, liquidation=liquidation,
    )


def _load_pair_tapes(research_db: str, pair: str):
    leg_y, leg_x = (s.strip().upper() for s in pair.split("-"))
    conn = sqlite3.connect(f"file:{research_db.removeprefix('sqlite:///')}?mode=ro", uri=True)
    try:
        start = CERTIFIABLE_FUNDING_START.date().isoformat()

        def funding(symbol: str) -> pd.DataFrame:
            df = pd.read_sql(
                "select * from funding_rates where symbol=? and funding_time >= ? order by funding_time",
                conn, params=(symbol, start),
            )
            if df.empty:
                raise CarryTapeError(f"no funding events for {symbol} — run ingest first")
            return df

        def candles(symbol: str) -> pd.DataFrame:
            df = pd.read_sql(
                "select open_time, open, high, low, close from candles where symbol=? and timeframe='4h'"
                " and venue='binance-usdm' and open_time >= ? order by open_time",
                conn, params=(symbol, start),
            )
            if df.empty:
                raise CarryTapeError(f"no 4h perp candles for {symbol} — run ingest first")
            return df.drop(columns="open_time").set_axis(_utc_index(df["open_time"]))

        try:
            cash = pd.read_sql("select date, apr from cash_rates order by date", conn)
        except pd.errors.DatabaseError as exc:
            raise CarryTapeError("no cash_rates table — stage the cash-yield tape first") from exc
        return funding(leg_y), funding(leg_x), candles(leg_y), candles(leg_x), cash.set_index("date")["apr"]
    finally:
        conn.close()


def evaluate_pairs_candidate(conn, candidate, *, phase: str, research_db: str, seed: int, symbol: str) -> dict:
    """One N cell on one phase: the M accrual gate on the excess-over-cash
    curve of the pairs book, plus rejection on any recorded liquidation and
    a declared minimum of 8 entries per phase."""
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
        "venue": "binance-usdm",
    }
    try:
        fr_y, fr_x, leg_y, leg_x, cash = _load_pair_tapes(research_db, symbol)
        if phase == "A":
            last_bar = OOS_SPLIT - pd.Timedelta(BAR_INTERVAL)
            leg_y, leg_x = leg_y.loc[leg_y.index < OOS_SPLIT], leg_x.loc[leg_x.index < OOS_SPLIT]
            if any(not {CERTIFIABLE_FUNDING_START, last_bar}.issubset(leg.index) for leg in (leg_y, leg_x)):
                raise CarryTapeError("paired candles must span the declared phase A window")
        result = run_pairs_book(
            fr_y, fr_x, leg_y, leg_x, cash,
            lookback=int(params["lookback"]), entry_z=float(params["entry_z"]),
            exit_z=float(params["exit_z"]), stop_z=float(params["stop_z"]),
            hl_min=float(params["hl_min"]), hl_max=float(params["hl_max"]),
            leverage=float(params["leverage"]), gated=bool(params.get("gated", True)),
        )
        frame = pd.DataFrame({
            "excess": result.excess,
            "on_capital": result.on_capital,
            "cash": result.cash,
            "position": result.positions,
            "settled": result.times.isin(result.settlement_bars),
            "transition": result.positions != np.r_[0, result.positions[:-1]],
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
    entries_phase = int((sliced["transition"] & (sliced["position"] != 0)).sum())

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
    if entries_phase < MIN_ENTRIES:
        reasons.append(f"entries {entries_phase} < declared minimum {MIN_ENTRIES}")
    liquidated = result.liquidation is not None and result.liquidation >= sliced.index[0]
    if liquidated:
        reasons.append(f"perp liquidation at {result.liquidation.isoformat()}")
    verdict = "validated" if not reasons else "rejected"
    if "error" in bs or "error" in wf:
        verdict = "untestable"
        reasons.insert(0, "statistics inconclusive — an empty verdict, not evidence")

    years = len(sliced) / BARS_PER_YEAR
    transitions = int(sliced["transition"].sum())
    diagnostics = {
        "on_capital_pct_yr": round(float(sliced["on_capital"].sum() / years * 100), 3),
        "cash_pct_yr": round(float(sliced["cash"].sum() / years * 100), 3),
        "excess_pct_yr": round(float(excess.sum() / years * 100), 3),
        "active_frac": round(float((sliced["position"] != 0).mean()), 3),
        "entries": entries_phase,
        "transitions": transitions,
        "rebalances_full_run": result.rebalances,
        "accrual_events": events,
        "leverage": params["leverage"],
        "gated": bool(params.get("gated", True)),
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
            "excess over prior-day DGS3MO on committed capital (1+h)/L; permutation/MC NULL — accrual book",
            f"diagnostics: {json.dumps(diagnostics, sort_keys=True)}",
        ]),
        "elapsed_s": round(time.monotonic() - started, 2),
        "wf_windows_json": json.dumps(wf.get("windows", [])),
    })
    apply_ledger_power(conn, row, bs)
    return {"id": ledger_append(conn, row), **row}
