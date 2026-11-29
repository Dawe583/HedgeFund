"""Phase-A family diagnostic; never used by the validation or execution gates."""

from importlib.metadata import version

import numpy as np
import pandas as pd
from arch.bootstrap import SPA

from trading.kernel import TIMEFRAME_NS
from trading.research import ENGINE_VERSION


def strategy_comparison(
    rows: list[dict], *, family: str, timeframe: str, venue: str, benchmark: str,
    block_size: int, seed: int,
) -> dict:
    """Run ARCH on negative realized net P&L per bar, scaled by starting capital."""
    names = sorted(row["candidate"] for row in rows)
    if len(set(names)) != len(names) or "cash" in names:
        raise ValueError("SPA requires a unique row for every candidate")
    if benchmark != "cash" and benchmark not in names:
        raise ValueError(f"SPA benchmark {benchmark!r} is missing")
    if len(set(names) - {benchmark}) < 2:
        raise ValueError("SPA needs at least two alternative candidates")

    ref_index = ref_config = ref_execution = None
    returns = {}
    members = {}
    for row in sorted(rows, key=lambda row: row["candidate"]):
        name = row["candidate"]
        sample = row.get("_spa")
        if sample is None or row["verdict"] in ("error", "untestable"):
            raise ValueError(f"SPA needs usable equity for every candidate: {name} ({row['verdict']})")
        execution = sample["execution"]
        if any(execution.get(key) for key in ("gaps", "late_signal_reveals", "unmappable_fill_bars", "post_window_exits")):
            raise ValueError(f"SPA cannot use degraded execution data: {name}")
        execution_tape = {k: execution[k] for k in ("mode", "timeframe", "note")}
        config = sample["config"]
        if sample["venue"] != venue or (ref_config is not None and (config, execution_tape) != (ref_config, ref_execution)):
            raise ValueError(f"SPA needs the same venue, execution mode and backtest config for all candidates: {name}")
        ref_config, ref_execution = config, execution_tape

        equity = sample["equity"]
        index = equity.index
        if not isinstance(index, pd.DatetimeIndex) or index.hasnans:
            raise ValueError(f"SPA needs valid equity timestamps: {name}")
        index = index.tz_localize("UTC") if index.tz is None else index.tz_convert("UTC")
        if ref_index is None:
            if block_size < 2 or len(index) < 10 * block_size:
                raise ValueError("SPA needs at least ten expected blocks of at least two bars each")
            if not np.all(np.diff(index.as_unit("ns").asi8) == TIMEFRAME_NS[timeframe]):
                raise ValueError("SPA needs a complete, ordered and equally spaced bar grid")
            ref_index = index
        elif not index.equals(ref_index):
            raise ValueError(f"SPA needs identical bar timestamps for every candidate: {name}")

        initial = float(config["initial_equity"])
        values = equity.to_numpy(dtype=float)
        if not np.isfinite(initial) or initial <= 0 or not np.isfinite(values).all():
            raise ValueError(f"SPA needs finite equity and positive starting capital: {name}")
        net = np.diff(values, prepend=initial) / initial
        if not np.isfinite(net).all():
            raise ValueError(f"SPA needs finite bar returns: {name}")
        returns[name] = net
        members[name] = {"ledger_id": row["id"], "verdict": row["verdict"], "mean_net_per_bar": float(net.mean())}

    benchmark_returns = np.zeros(len(ref_index)) if benchmark == "cash" else returns[benchmark]
    models = np.column_stack([returns[name] for name in names if name != benchmark])
    improvement = models - benchmark_returns[:, None]
    mean_improvement = improvement.mean(axis=0)
    if np.any((np.ptp(improvement, axis=0) == 0) & (mean_improvement > 0)):
        raise ValueError("SPA cannot estimate sampling uncertainty for a constant positive differential")

    reps = 1000
    p_values = dict.fromkeys(("lower", "consistent", "upper"), 1.0)
    observed = mean_improvement.max()
    if observed > 0:
        spa = SPA(
            -benchmark_returns, -models, block_size=block_size, reps=reps,
            bootstrap="stationary", nested=True, seed=seed,
        )
        spa.compute()
        # ARCH 8 has no public draw accessor and drops ties in its p-values.
        maxima = spa._simulated_vals.max(axis=0)
        tolerance = 8 * np.finfo(float).eps * np.abs(improvement).max()
        inclusive_counts = (maxima >= observed - tolerance).sum(axis=0)
        p_values = dict(zip(p_values, ((inclusive_counts + 1) / (reps + 1)).tolist(), strict=True))

    return {
        "methodology": "arch-spa-realized-net-v1",
        "arch_version": version("arch"),
        "engine_version": ENGINE_VERSION,
        "phase": "A",
        "family": family,
        "symbol": rows[0]["symbol"],
        "venue": venue,
        "timeframe": timeframe,
        "first_bar_open_utc": ref_index[0].isoformat(),
        "last_bar_open_utc": ref_index[-1].isoformat(),
        "bars": len(ref_index),
        "execution": ref_execution,
        "backtest_config": ref_config,
        "bootstrap": {"type": "stationary", "block_size": block_size, "reps": reps, "seed": seed},
        "benchmark": benchmark,
        "candidates": members,
        "p_values": p_values,
    }
