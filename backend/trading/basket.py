"""Basket composite validation — the slow families' only honest measurement.

docs/research/f1-ledger-2026-11-26.md established the structural fact: slow
momentum per-symbol cannot reach 30 trades in two years at any honest
lookback, while the edge signature is present. The measurement fix is
aggregation: the same candidate fired independently across N coins is a
single composite claim, and the composite's pooled trades carry the sample
size no single coin can.

What a basket is here, precisely: N independent slot backtests, each sized
against its own initial equity, ledger-composed afterwards. The composite
equity is the SUM of slot equities — the honest reading of "capital split
evenly into N independent slots, never rebalanced". The composite initial
capital is N × the slot's. This is NOT a portfolio harness: positions
never interact, margin never pools, and correlation structure enters the
verdict only through the statistics' honesty about it. That is the right
shape for screening; production truth stays phase B rails-on per the
program, and any basket survivor still owes the per-symbol walk before it
trades.

The approximation's known cost: the permutation test treats the pooled
trade sequence as exchangeable, but overlapping positions across coins
share volatility regimes — shuffling breaks clusters the same way it does
in single-symbol tests, so the bias direction is not new, only wider.
Recorded here because the ledger cannot say it.
"""

from __future__ import annotations

import json

import pandas as pd

from trading.backtest.engine import BTConfig, BarsPerYear
from trading.kernel import TIMEFRAME_NS, run_kernel_backtest
from trading.research import (
    MIN_TRADES,
    clip_certifiable_window,
    exec_covering,
    gate_stats,
    load_exec_frame,
    trades_to_records,
)
from trading.search import apply_ledger_power, in_sample, ledger_append, load_frame, out_of_sample



def compose_basket(
    results: dict,
    initial: float,
) -> tuple[list, pd.Series]:
    """Pool trade records (time-ordered) and sum slot equities onto the
    union time grid. Slots contribute their starting cash before their
    first bar — an unborn slot is capital at rest, not zero — and
    forward-fill carries each slot's last equity so late-starting tapes do
    not pretend to be early ones."""
    records = []
    equities = {}
    for symbol, result in results.items():
        records.extend(trades_to_records(result.trades, symbol))
        equities[symbol] = result.equity
    records.sort(key=lambda r: r.exit_time)

    union_index = pd.DatetimeIndex(sorted(set().union(*[eq.index for eq in equities.values()])))
    composite = pd.Series(0.0, index=union_index)
    for eq in equities.values():
        if eq.empty:
            composite += initial
            continue
        aligned = eq.reindex(union_index, method="ffill")
        aligned.loc[aligned.index < eq.index[0]] = initial
        composite += aligned
    return records, composite


def evaluate_basket(
    conn,
    candidate,
    *,
    symbols: list[str],
    phase: str,
    research_db: str,
    seed: int,
    cfg: BTConfig,
    dfs: dict[str, pd.DataFrame] | None = None,
    min_trades: int = MIN_TRADES,
) -> dict:
    """Evaluate one candidate as a basket composite across `symbols` and
    append the verdict to the ledger. `symbol` in the row is the joined
    basket — the composite IS the claim, per-leg provenance lives in
    legs_json. Same candidate, same phase: exactly one row per basket,
    because the ledger counts evaluations and a basket is one evaluation."""
    import time

    if phase not in ("A", "B"):
        raise ValueError(f"phase must be A or B, got {phase!r}")

    started = time.monotonic()
    window_fn = in_sample if phase == "A" else out_of_sample
    dfs = dfs or {
        s: load_frame(research_db, s, candidate.timeframe, venue=candidate.venue)
        for s in symbols
    }
    windows = {s: window_fn(df) for s, df in dfs.items()}
    # cross-sectional hook (F3, 2026-11-26): a candidate may reshape the
    # windows before any backtest — causal injection only, the hook's own
    # docstring owns the honesty argument. Probe the class once; instances
    # are per-slot afterwards exactly as before.
    injector = getattr(candidate.instance(), "inject_cross_section", None)
    if callable(injector):
        windows = injector(windows)

    initial = float(cfg.initial_equity)
    legs: dict[str, dict] = {}
    results = {}
    for symbol in sorted(symbols):
        window = windows[symbol]
        instance = candidate.instance()
        if window.empty:
            raise ValueError(f"no phase-{phase} bars for basket leg {symbol}")
        # same instrument revision as validate_core (quantitative-audit
        # 2026-11-28): funding-bearing legs measure only the certifiable
        # marks window, and protective execution streams the finest tape
        # that covers it. The basket composes per-leg verdict inputs, so
        # every leg must measure on the same instrument the single-symbol
        # path does — otherwise the composite mixes execution semantics.
        window, _clipped = clip_certifiable_window(window)
        if window.empty:
            raise ValueError(f"certifiable window leaves no phase-{phase} bars for basket leg {symbol}")
        tape, tape_tf = load_exec_frame(
            research_db, symbol, candidate.timeframe, window.attrs.get("venue"), window=window
        )
        if exec_covering(tape, window, candidate.timeframe, tape_tf):
            end_ns = window.index[-1].value + TIMEFRAME_NS[candidate.timeframe]
            tape_ns = tape.index.values.astype("datetime64[ns]").view("int64")
            span = tape[(tape_ns >= window.index[0].value) & (tape_ns < end_ns)]
            leg_exec, leg_exec_tf = span, tape_tf
        else:
            leg_exec = leg_exec_tf = None
        result = run_kernel_backtest(window, instance, cfg, candidate.timeframe, symbol=symbol,
                                     exec_df=leg_exec, exec_timeframe=leg_exec_tf)
        results[symbol] = result
        legs[symbol] = {
            "trades_n": len(result.trades),
            "sharpe": round(float(result.metrics.get("sharpe", 0.0)), 4),
            "bars": len(window),
            "start": str(window.index[0]),
            "end": str(window.index[-1]),
            "venue": window.attrs.get("venue"),
            "funding_pnl": result.metrics["funding_pnl"],
            "funding_events": result.metrics["funding_events"],
            "funding_issue": result.metrics["funding_issue"],
            "exec_mode": "fine" if leg_exec is not None else "coarse",
            "exec_timeframe": leg_exec_tf,
        }

    records, composite = compose_basket(results, initial)
    n_trades = len(records)
    composite_initial = initial * len(symbols)
    peak = composite.cummax().clip(lower=composite_initial)
    bars_per_year = BarsPerYear.get(candidate.timeframe, 2190)
    gate = gate_stats(records, composite, composite_initial, seed, bars_per_year, min_trades, n_trades)
    for symbol, leg in legs.items():
        if issue := leg["funding_issue"]:
            gate["verdict"] = "untestable"
            gate["reasons"].append(f"funding: {symbol}: {issue}")
    elapsed = round(time.monotonic() - started, 2)

    venues = {leg["venue"] for leg in legs.values()}
    row = {
        "ts": pd.Timestamp.now(tz="UTC").isoformat(),
        "family": candidate.family,
        "candidate": candidate.name,
        "symbol": "+".join(sorted(symbols)),
        "timeframe": candidate.timeframe,
        "params_json": json.dumps(candidate.params, sort_keys=True),
        "phase": phase,
        "verdict": gate["verdict"],
        "trades_n": n_trades,
        "permutation_p": gate["p_sharpe"],
        "sharpe_ci_lo": gate["bs"].get("ci_lower"),
        "wf_positive": gate["wf_pos"],
        "wf_total": gate["wf_total"],
        "sharpe": gate["bs"].get("observed_sharpe"),
        "profit_factor": None,
        "max_dd_pct": round(float(((composite - peak) / peak).min()) * 100, 3),
        "rails": "off" if phase == "A" else "on",
        "data_start": str(composite.index[0]),
        "data_end": str(composite.index[-1]),
        "data_rows": len(composite),
        "venue": next(iter(venues)) if len(venues) == 1 else None,
        "seed": seed,
        "reasons_json": json.dumps(gate["reasons"]),
        "elapsed_s": elapsed,
        "wf_windows_json": json.dumps(gate["validation_payload"]["walk_forward"].get("windows", [])),
        "legs_json": json.dumps(legs, sort_keys=True),
    }
    apply_ledger_power(conn, row, gate["bs"])
    row_id = ledger_append(conn, row)
    return {"id": row_id, **row, "gate": gate, "legs": legs}
