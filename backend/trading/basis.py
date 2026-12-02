"""Dated-futures cash-and-carry basis on Deribit quarterly futures — the O family.

Declared in the 2026-12-02 (third) amendment of
docs/research/program-2026-11-26.md, which is binding.

The book is delta-neutral: long the cash leg (Binance spot, or the Deribit
perpetual) against a short Deribit quarterly future of equal notional. The
edge is the annualized basis — `z = (F/S − 1)·365/dte` — which decays
toward zero as the contract converges into expiry. The book rolls out of
any contract whose remaining life falls below `roll_dte` days into the
next quarterly, so it never holds into settlement and never takes
delivery risk.

The selective rule is the M family's, unchanged in shape: an EWMA
forecast of the basis APR against a hurdle of cash plus the amortized
round trip plus the expected rolls inside the declared horizon, scored as
a z over the forecast's own dispersion; weights are quantized to
0.25 steps and a held book keeps at least a quarter of full size. The
ungated control holds weight 1 continuously. For `leg = 'perp'` the cash
leg is the Deribit perpetual and the measured `interest_8h` funding is
charged to the long leg — the borrow cost of the carry.

Causality: everything indexed at bar t uses only closes at or before t;
the forecast at t shifts one bar (no settlement decides itself); funding
of a 4h bar belongs to the position that held it; fills happen at the
next bar's open; the cash yield is the prior UTC day's DGS3MO. The
measured series is the excess over cash on committed capital K — a flat
book scores exactly zero, the M/N convention.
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
from trading.selective_carry import (
    BAR_YEAR_FRACTION,
    MAINTENANCE_MARGIN,
    cash_per_bar,
    target_weight,
)

SETTLEMENT_MODEL = "deribit-quarterly-basis-4h-open-fills-v1"
MIN_ENTRIES = 8  # a phase with fewer entries is thin evidence, declared
LEGS_ROUND_TRIP = 4  # open spot+future, close both
ROLL_LEGS = 2  # close old future short, open the new one
FUTURES_MARGIN_REBALANCE = 0.5  # drift fraction of initial margin that re-anchors


@dataclass
class BasisBookResult:
    times: pd.DatetimeIndex
    weights: np.ndarray  # notional weight per bar, 0..1
    contracts: np.ndarray  # chosen quarterly index per bar
    basis_apr: np.ndarray  # measured z per bar, nan before first usable pair
    excess: np.ndarray
    on_capital: np.ndarray
    cash: np.ndarray
    transitions: int
    entries: int
    rolls: int
    rebalances: int
    liquidation: pd.Timestamp | None


def _resample_4h(df: pd.DataFrame, grid: pd.DatetimeIndex) -> pd.DataFrame:
    """1h candles -> the shared 4h grid; NaN rows where no 1h candle fell."""
    df = df.set_axis(_utc_index(df.index)).sort_index()
    bucket = df.index.floor(BAR_INTERVAL)
    out = df.groupby(bucket).agg(
        open=("open", "first"), high=("high", "max"),
        low=("low", "min"), close=("close", "last"), n=("close", "size"),
    ).reindex(grid)
    return out


def _load_basis_tapes(research_db: str, asset: str):
    """Read the staged O tape for one asset into per-contract 4h panels."""
    conn = sqlite3.connect(f"file:{research_db.removeprefix('sqlite:///')}?mode=ro", uri=True)
    try:
        start = CERTIFIABLE_FUNDING_START.date().isoformat()
        symbol = f"{asset}USDT"
        spot = pd.read_sql(
            "select open_time, open, high, low, close from candles where symbol=?"
            " and timeframe='4h' and venue='binance' and open_time >= ? order by open_time",
            conn, params=(symbol, start),
        )
        if spot.empty:
            raise CarryTapeError(f"no Binance spot 4h candles for {symbol} — stage the tape first")
        spot = spot.drop(columns="open_time").set_axis(_utc_index(spot["open_time"])).sort_index()
        grid = pd.date_range(spot.index[0].ceil(BAR_INTERVAL), spot.index[-1], freq=BAR_INTERVAL)
        if not spot.index.equals(grid):
            raise CarryTapeError("spot candles must cover a continuous UTC 4h grid")
        for col in ("open", "high", "low", "close"):
            spot[col] = pd.to_numeric(spot[col], errors="coerce")
        if not np.isfinite(spot.to_numpy()).all() or (spot <= 0).any().any():
            raise CarryTapeError("spot OHLC must be finite and positive")

        contracts = pd.read_sql(
            "select instrument, creation_ts, expiry_ts from fut_contracts where symbol=?",
            conn, params=(asset,),
        )
        if contracts.empty:
            raise CarryTapeError(f"no quarterly contracts for {asset} — stage the tape first")
        contracts["expiry_ts"] = _utc_index(contracts["expiry_ts"])
        contracts["creation_ts"] = _utc_index(contracts["creation_ts"])
        contracts = contracts.sort_values("expiry_ts").reset_index(drop=True)

        fut: dict[str, pd.DataFrame] = {}
        for name in contracts["instrument"]:
            df = pd.read_sql(
                "select open_time, open, high, low, close from fut_candles"
                " where instrument=? order by open_time",
                conn, params=(name,),
            )
            if df.empty:
                continue
            df = df.drop(columns="open_time").set_axis(_utc_index(df["open_time"]))
            for col in ("open", "high", "low", "close"):
                df[col] = pd.to_numeric(df[col], errors="coerce")
            fut[name] = _resample_4h(df, grid)

        perp = pd.read_sql(
            "select open_time, open, high, low, close from deribit_perp_candles"
            " where symbol=? order by open_time",
            conn, params=(asset,),
        )
        if perp.empty:
            raise CarryTapeError(f"no Deribit perp candles for {asset} — stage the tape first")
        perp = perp.drop(columns="open_time").set_axis(_utc_index(perp["open_time"]))
        for col in ("open", "high", "low", "close"):
            perp[col] = pd.to_numeric(perp[col], errors="coerce")
        perp = _resample_4h(perp.drop(columns=["n"], errors="ignore"), grid)
        if perp[["open", "close"]].isna().any().any():
            raise CarryTapeError("Deribit perp candles must cover a continuous 4h grid")

        fr = pd.read_sql(
            "select funding_time, interest_8h from deribit_perp_funding"
            " where symbol=? order by funding_time",
            conn, params=(asset,),
        )
        if fr.empty:
            raise CarryTapeError(f"no Deribit perp funding for {asset} — stage the tape first")
        ftimes = _utc_index(fr["funding_time"])
        rate = pd.to_numeric(fr["interest_8h"], errors="coerce")
        if not np.isfinite(rate).all():
            raise CarryTapeError("perp funding rates must be finite")
        # hourly records of the 8h rate -> cost per 4h bar = sum(rate)/8
        bar_cost = (rate / 8).groupby(ftimes.floor(BAR_INTERVAL)).sum().reindex(grid)
        if bar_cost.isna().any():
            raise CarryTapeError("perp funding must cover every 4h bar")
        try:
            cash = pd.read_sql("select date, apr from cash_rates order by date", conn)
        except pd.errors.DatabaseError as exc:
            raise CarryTapeError("no cash_rates table — stage the cash-yield tape first") from exc
    finally:
        conn.close()
    return spot, contracts, fut, perp, bar_cost.to_numpy(dtype=float), cash.set_index("date")["apr"]


def run_basis_book(
    spot: pd.DataFrame,
    contracts: pd.DataFrame,
    fut: dict[str, pd.DataFrame],
    perp: pd.DataFrame,
    funding_cost: np.ndarray,
    cash_apr: pd.Series,
    *,
    leg: str,
    hl: int | None,
    horizon: int | None,
    leverage: float,
    roll_dte: int,
) -> BasisBookResult:
    """The causal basis book. leg='spot' is true cash-and-carry (cash leg
    fully paid); leg='perp' longs the Deribit perpetual and pays the
    measured funding as the borrow of the carry. `hl`/`horizon` None is the
    always-on control."""
    if leg not in ("spot", "perp"):
        raise ValueError(f"leg must be 'spot' or 'perp', got {leg!r}")
    if not 1 <= leverage <= 2:
        raise ValueError("leverage must lie in [1, 2] — the crypto_high_risk ceiling")
    if roll_dte < 7:
        raise ValueError("roll_dte under a week is too close to settlement risk")
    grid = spot.index
    n = len(grid)
    s_open = spot["open"].to_numpy(dtype=float)
    s_close = spot["close"].to_numpy(dtype=float)
    c_open = perp["open"].to_numpy(dtype=float)
    c_low = perp["low"].to_numpy(dtype=float)
    c_close = perp["close"].to_numpy(dtype=float)
    cash = cash_per_bar(cash_apr, grid)

    names = list(contracts["instrument"])
    expiries = contracts["expiry_ts"].to_numpy()
    missing = [name for name in names if name not in fut]
    if missing:
        raise CarryTapeError(f"no futures candles for {missing[:3]} — stage the tape first")
    f_open = np.column_stack([fut[name]["open"].to_numpy(dtype=float) for name in names])
    f_high = np.column_stack([fut[name]["high"].to_numpy(dtype=float) for name in names])
    f_low = np.column_stack([fut[name]["low"].to_numpy(dtype=float) for name in names])
    f_close = np.column_stack([fut[name]["close"].to_numpy(dtype=float) for name in names])

    # contract choice at bar t: earliest quarterly expiry at least roll_dte away
    chosen = np.full(n, -1, dtype=int)
    dte_days = np.full(n, np.nan)
    for k in range(n):
        ok = np.nonzero(expiries >= grid[k] + pd.Timedelta(days=roll_dte))[0]
        if len(ok):
            j = int(ok[0])
            chosen[k] = j
            dte_days[k] = (expiries[j] - grid[k]) / np.timedelta64(1, "D")
    if (chosen < 0).any():
        raise CarryTapeError("no quarterly contract covers part of the window")

    # basis APR on the chosen contract's close vs the cash leg's close
    s_use = s_close if leg == "spot" else c_close
    basis = np.full(n, np.nan)
    has_f = np.isfinite(f_close[np.arange(n), chosen])
    basis[has_f] = (f_close[np.arange(n), chosen][has_f] / s_use[has_f] - 1.0) * (365.0 / dte_days[has_f])

    capital = 1 + 1 / leverage if leg == "spot" else 2 / leverage
    if hl is None:
        z = np.full(n, np.inf)
    else:
        horizon_days = horizon * 4 / 24
        rolls_per_hold = horizon_days / 91.25  # one roll per quarter
        amortized = (LEGS_ROUND_TRIP + ROLL_LEGS * rolls_per_hold) * LEG_COST / horizon_days * 365
        past = pd.Series(basis).ewm(halflife=hl, min_periods=hl)
        forecast = past.mean().shift(1).to_numpy()
        spread = np.maximum(past.std().shift(1).to_numpy(), 1e-6)
        cash_apr_frac = cash / BAR_YEAR_FRACTION  # APR as a fraction, matching z's units
        z = (forecast - cash_apr_frac * capital - amortized) / spread

    w_arr = np.zeros(n)
    basis_out = basis
    pnl = np.zeros(n)
    w = 0.0
    held_contract = -1
    anchor_f = anchor_c = np.nan
    transitions = entries = rolls = rebalances = 0
    turnover = 0.0
    liquidation = None
    contracts_out = chosen

    for k in range(n):
        sig = k - 1
        j, j_prev = chosen[k], (chosen[k - 1] if k else -1)
        # prior position marks close_{k-1} -> open_k on both legs
        if w and k:
            pnl[k] += w * ((s_open[k] if leg == "spot" else c_open[k])
                           / (s_close[k - 1] if leg == "spot" else c_close[k - 1]) - 1)
            pnl[k] -= w * (f_open[k, j_prev] / f_close[k - 1, j_prev] - 1)
        if k:
            w_pre = w
            if hl is None:
                new_w = 1.0  # always-on control: weight 1 from the first bar
            else:
                new_w = target_weight(float(z[sig]), held=w > 0) if sig >= 0 else 0.0
                if not np.isfinite(basis[sig]):
                    new_w = 0.0
            target_contract = j
            roll = w and new_w and target_contract != held_contract
            if new_w != w or roll:
                cost = LEG_COST * 2 * abs(new_w - w)  # both legs at taker+slippage
                if roll:
                    cost += ROLL_LEGS * LEG_COST * new_w  # close + open the future short
                pnl[k] -= cost
                if new_w != w:
                    transitions += 1
                    turnover += abs(new_w - w)
                    if new_w and not w:
                        entries += 1
                if roll:
                    rolls += 1
                w = new_w
                held_contract = target_contract if w else -1
                if w:
                    anchor_f = f_open[k, held_contract]
                    anchor_c = (s_open[k] if leg == "spot" else c_open[k])
                else:
                    anchor_f = anchor_c = np.nan
            elif w:
                # margin rebalance on leg drift from its anchor
                f_ref = f_open[k, held_contract]
                drift = f_ref / anchor_f - 1
                if abs(drift) >= FUTURES_MARGIN_REBALANCE / leverage:
                    pnl[k] -= 2 * LEG_COST * w * abs(drift)
                    anchor_f = f_ref
                    rebalances += 1
                if leg == "perp":
                    c_ref = c_open[k]
                    drift_c = c_ref / anchor_c - 1
                    if abs(drift_c) >= FUTURES_MARGIN_REBALANCE / leverage:
                        pnl[k] -= 2 * LEG_COST * w * abs(drift_c)
                        anchor_c = c_ref
                        rebalances += 1
            if w:
                # the open->close move accrues to the post-transition book
                pnl[k] += w * ((s_close[k] if leg == "spot" else c_close[k])
                               / (s_open[k] if leg == "spot" else c_open[k]) - 1)
                pnl[k] -= w * (f_close[k, held_contract] / f_open[k, held_contract] - 1)
            # perp funding: the bar's cost belongs to the position that held it
            if w_pre and leg == "perp":
                pnl[k] -= w_pre * funding_cost[k]
        w_arr[k] = w
        if w and liquidation is None and k:
            move_f = f_high[k, held_contract] / anchor_f - 1
            if move_f >= 1 / leverage - MAINTENANCE_MARGIN * f_high[k, held_contract] / anchor_f:
                liquidation = grid[k]
            if leg == "perp":
                move_c = c_low[k] / anchor_c - 1
                if move_c <= -1 / leverage + MAINTENANCE_MARGIN * c_low[k] / anchor_c:
                    liquidation = grid[k]

    if not np.isfinite(pnl).all():
        raise CarryTapeError("a transacted bar is missing a futures candle — the book cannot fill honestly")
    on_capital = (pnl + (1 - w_arr) * capital * cash) / capital
    return BasisBookResult(
        times=grid, weights=w_arr, contracts=contracts_out, basis_apr=basis_out,
        excess=on_capital - cash, on_capital=on_capital, cash=cash,
        transitions=transitions, entries=entries, rolls=rolls,
        rebalances=rebalances, liquidation=liquidation,
    )


def evaluate_basis_candidate(conn, candidate, *, phase: str, research_db: str,
                             seed: int, symbol: str) -> dict:
    """One O cell on one phase: the M/N accrual gate on the excess-over-cash
    curve of the basis book, plus rejection on any recorded liquidation and
    a declared minimum of 8 entries per phase."""
    from trading.search import OOS_SPLIT, apply_ledger_power, ledger_append, out_of_sample
    from trading.validation import bootstrap_sharpe_ci, walk_forward_analysis

    if phase not in ("A", "B"):
        raise ValueError(f"phase must be A or B, got {phase!r}")
    started = time.monotonic()
    params = candidate.params
    asset = symbol.upper().removesuffix("USDT")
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
        "venue": "deribit+binance",
    }
    try:
        spot, contracts, fut, perp, funding_cost, cash = _load_basis_tapes(research_db, asset)
        if phase == "A":
            spot = spot.loc[spot.index < OOS_SPLIT]
            if len(spot) < ACCRUAL_FLOOR:
                raise CarryTapeError("spot candles do not span the declared phase A window")
            # the staged tape is a contiguous grid, so the phase is its prefix
            perp = perp.loc[spot.index]
            fut = {name: df.loc[spot.index] for name, df in fut.items()}
            funding_cost = funding_cost[: len(spot)]
        result = run_basis_book(
            spot, contracts, fut, perp, funding_cost, cash,
            leg=params["leg"],
            hl=(int(params["hl"]) if params.get("hl") is not None else None),
            horizon=(int(params["horizon"]) if params.get("horizon") is not None else None),
            leverage=float(params["leverage"]),
            roll_dte=int(params["roll_dte"]),
        )
        frame = pd.DataFrame({
            "excess": result.excess,
            "on_capital": result.on_capital,
            "cash": result.cash,
            "position": result.weights,
            "settled": np.ones(len(result.times), dtype=bool),
            "transition": (result.weights > 0) & (np.r_[0.0, result.weights[:-1]] == 0),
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
    entries_phase = int(sliced["transition"].sum())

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
        reasons.append(f"bars {events} < accrual floor {ACCRUAL_FLOOR}")
    if entries_phase < MIN_ENTRIES and params.get("hl") is not None:
        reasons.append(f"entries {entries_phase} < declared minimum {MIN_ENTRIES}")
    liquidated = result.liquidation is not None and result.liquidation >= sliced.index[0]
    if liquidated:
        reasons.append(f"future liquidation at {result.liquidation.isoformat()}")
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
        "active_frac": round(float((sliced["position"] > 0).mean()), 3),
        "mean_basis_apr_pct": round(float(np.nanmean(result.basis_apr[
            result.times >= sliced.index[0]]) * 100), 3),
        "entries": entries_phase,
        "rolls_full_run": result.rolls,
        "rebalances_full_run": result.rebalances,
        "accrual_events": events,
        "leg": params["leg"],
        "leverage": params["leverage"],
        "roll_dte": params["roll_dte"],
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
            "excess over prior-day DGS3MO on committed capital; permutation/MC NULL — accrual book",
            f"diagnostics: {json.dumps(diagnostics, sort_keys=True)}",
        ]),
        "elapsed_s": round(time.monotonic() - started, 2),
        "wf_windows_json": json.dumps(wf.get("windows", [])),
    })
    apply_ledger_power(conn, row, bs)
    return {"id": ledger_append(conn, row), **row}
