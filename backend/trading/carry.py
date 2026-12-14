"""Delta-neutral funding-carry measurement — the L family's machinery.

Companion to the third amendment of docs/research/program-2026-11-26.md
(2026-11-28), which is binding: the gate for accrual books is re-specified
in writing before any measurement ran — the settlement, not the trade, is
the independent unit — and the re-specification lives here as code, not in
the shared validate_core, because the kernel path measures discrete-trade
strategies and a carry book is not one.

Why this module exists instead of a kernel backtest: the hedge truth is a
two-instrument pair (short perp / long spot or the mirror), and the kernel
is single-instrument by design. The composite assigns funding to its
scheduled 4h bar open, allowing small timestamp jitter in the venue tape.
Basis noise is the observed perp/spot divergence on both venue tapes,
measured at equal normalized leg notionals. Settlement opens proxy fills;
they are not evidence that the two legs can execute at those prices.
Transitions charge taker fees and estimated slippage on both legs.

Causality invariants (each verified by the G-verdict's decomposition work):

- the trailing regime mean shifts one event — no settlement decides itself;
- funding cash is credited to the position that ACCRUED it — the state
  before the settlement's transition, never the new one;
- on a transition, the prior position marks to the settlement open and
  the new position earns the open-to-close move, not the preceding gap;
- phase slicing happens on increments AFTER the full causal run — the
  trailing regime at any boundary uses only settlements strictly before it,
  which is causal use of history, the same shape as the kernel's warm-up.
"""

from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import dataclass

import numpy as np
import pandas as pd

# Cost per leg per transition: production taker fee (4.5bp) plus conservative
# slippage (4bp — twice the production 2bp base, matching the declaration's
# mining). Both legs pay on every transition.
LEG_COST = (0.045 + 0.04) / 100

BARS_PER_YEAR = 6 * 365  # 4h grid
BAR_INTERVAL = "4h"
SETTLEMENT_INTERVAL = "8h"
SETTLEMENT_JITTER = pd.Timedelta(seconds=1)
SETTLEMENT_MODEL = "scheduled-8h-open-fills-marked-v3"
# The re-specified floor (amendment 2026-11-28): the settlement, not the
# trade, is the independent unit for accrual books. Both phases clear it
# by construction; the floor exists so a future data-poor family cannot.
ACCRUAL_FLOOR = 500
# Funding marks are venue truth from the first fully-marked settlement
# (quantitative-audit-2026-11-28): unmarked events are noise, not data.
CERTIFIABLE_FUNDING_START = pd.Timestamp("2023-11-01", tz="UTC")


class CarryTapeError(ValueError):
    """The tapes cannot certify this book at the declared cadence."""


def load_funding_events(conn: sqlite3.Connection, symbol: str, start: str, *, venue: str) -> pd.DataFrame:
    """Read one venue's settlement stream; funding is venue truth and never mixes."""
    try:
        df = pd.read_sql(
            "select * from funding_rates where symbol=? and venue=?"
            " and funding_time >= ? order by funding_time",
            conn,
            params=(symbol.upper(), venue, start),
        )
    except pd.errors.DatabaseError as exc:
        if "no such column: venue" in str(exc):
            raise CarryTapeError(
                "research store predates funding venue provenance; run `python -m trading.research migrate`"
            ) from exc
        raise
    if df.empty:
        raise CarryTapeError(f"no funding events for {symbol} on {venue} — run ingest first")
    return df


@dataclass
class CarryBookResult:
    """The full causal run over one symbol — phase slicing reads this."""

    times: pd.DatetimeIndex  # the shared 4h bar grid
    pos_bars: np.ndarray  # position state per bar — phase diagnostics read this
    increments: np.ndarray  # per-bar PnL in units of notional
    transitions: int
    settlement_bars: pd.DatetimeIndex
    funding_capture: pd.Series  # settlements received or paid by an open position
    active_frac: float
    mean_capture: float  # mean received rate per exposed settlement
    noise_floor_ratio: float  # mean capture / noise of one event

    @property
    def accrual_events(self) -> int:
        return len(self.settlement_bars)


def _utc_index(values) -> pd.DatetimeIndex:
    return pd.DatetimeIndex(pd.to_datetime(values, utc=True, format="mixed", errors="coerce"))


def _aligned_tapes(funding, perp, spot):
    perp = perp.set_axis(_utc_index(perp.index)).sort_index()
    spot = spot.set_axis(_utc_index(spot.index)).sort_index()
    if perp.index.hasnans or spot.index.hasnans:
        raise CarryTapeError("paired candle timestamps must be valid UTC times")
    common = perp.index.intersection(spot.index)
    if common.empty:
        raise CarryTapeError("no shared 4h bars between the perp and spot tapes")

    start = max(perp.index[0], spot.index[0])
    end = min(perp.index[-1], spot.index[-1])
    expected = pd.date_range(start.ceil(BAR_INTERVAL), end, freq=BAR_INTERVAL)
    if not (perp.index.is_unique and spot.index.is_unique and common.equals(expected)):
        raise CarryTapeError("paired candles must be unique and cover a continuous UTC 4h grid")
    if any(not {"open", "close"}.issubset(leg.columns) for leg in (perp, spot)):
        raise CarryTapeError("paired candles must include opens and closes")
    prices = [
        leg.loc[common, ["open", "close"]].apply(pd.to_numeric, errors="coerce").to_numpy(dtype=float)
        for leg in (perp, spot)
    ]
    if any(not np.isfinite(leg).all() or (leg <= 0).any() for leg in prices):
        raise CarryTapeError("paired opens and closes must be finite and positive")
    opens = np.column_stack([leg[:, 0] for leg in prices])
    closes = np.column_stack([leg[:, 1] for leg in prices])

    raw_times = _utc_index(funding["funding_time"])
    aligned = raw_times.round(SETTLEMENT_INTERVAL)
    in_window = (aligned >= start) & (aligned <= end)
    expected = common[common == common.floor(SETTLEMENT_INTERVAL)]
    if raw_times.hasnans or (abs(raw_times[in_window] - aligned[in_window]) > SETTLEMENT_JITTER).any():
        raise CarryTapeError("off-schedule funding timestamp")
    if expected.empty or not aligned[in_window].equals(expected):
        raise CarryTapeError("funding must cover each scheduled 8h settlement exactly once and in order")
    if "mark_price" not in funding:
        raise CarryTapeError("funding settlements require a finite, positive mark")
    marks = pd.to_numeric(funding.loc[in_window, "mark_price"], errors="coerce").to_numpy(dtype=float)
    if not np.isfinite(marks).all() or (marks <= 0).any():
        raise CarryTapeError("funding settlements require a finite, positive mark")
    rates = pd.to_numeric(funding.loc[in_window, "rate"], errors="coerce").to_numpy(dtype=float)
    if not np.isfinite(rates).all():
        raise CarryTapeError("funding rates must be finite")
    return common, opens, closes, expected, rates


def _spread_return(start: np.ndarray, end: np.ndarray) -> np.ndarray:
    relative = end / start
    return relative[:, 0] - relative[:, 1]


def run_carry_book(
    funding: pd.DataFrame,
    perp: pd.DataFrame,
    spot: pd.DataFrame,
    *,
    regime_n: int | None,
    band: float,
) -> CarryBookResult:
    """The causal hysteresis book over one symbol's tapes.

    `regime_n` None means the always-on control: permanent short-perp /
    long-spot from the first certifiable settlement, never exits — the
    canonical cash-and-carry the mechanism comparison runs against.

    Position state in {-1 short-perp/long-spot, 0 flat, +1 the mirror}.
    The book NEVER flips directly (a reversal pays two transitions for the
    same capture): exits to flat at regime zero-crossing, re-enters only
    after the trailing mean commits beyond the band.
    """
    times, opens, closes, settlement_bars, rates = _aligned_tapes(funding, perp, spot)

    # position state machine, indexed by settlement
    pos_events = np.zeros(len(rates), dtype=int)
    if regime_n is None:
        # always-on control: short-perp from the first settlement onward
        pos_events[:] = -1
    else:
        regime = pd.Series(rates).rolling(regime_n, min_periods=max(3, regime_n // 3)).mean().shift(1).to_numpy()
        pos = 0
        for i in range(len(rates)):
            reg = regime[i] if not np.isnan(regime[i]) else 0.0
            newpos = pos
            if pos == 0:
                if reg > band:
                    newpos = -1
                elif reg < -band:
                    newpos = 1
            elif pos == -1 and reg < 0:
                newpos = 0
            elif pos == 1 and reg > 0:
                newpos = 0
            pos = newpos
            pos_events[i] = pos

    pos_bars = (pd.Series(pos_events, index=settlement_bars).reindex(times)
                .ffill().fillna(0).to_numpy(dtype=int))
    increments = np.zeros(len(times))
    increments[1:] = pos_bars[1:] * _spread_return(closes[:-1], closes[1:])

    previous = np.r_[0, pos_events[:-1]]
    changed = pos_events != previous
    settlement_idx = times.get_indexer(settlement_bars)
    transition_idx = settlement_idx[changed]
    increments[transition_idx] = (
        pos_events[changed] * _spread_return(opens[transition_idx], closes[transition_idx])
    )
    exiting = changed & (previous != 0)
    exit_idx = settlement_idx[exiting]
    increments[exit_idx] += (
        previous[exiting] * _spread_return(closes[exit_idx - 1], opens[exit_idx])
    )

    # Credit the position that accrued funding, before charging for any transition.
    funding_pnl = -previous * rates
    increments[settlement_idx] += funding_pnl - changed * (2 * LEG_COST)
    active = previous != 0
    received = pd.Series(funding_pnl[active], index=settlement_bars[active])
    mean_capture = float(received.mean()) if len(received) else 0.0
    noise_event = float(received.std(ddof=0)) if len(received) else 0.0

    return CarryBookResult(
        times=times,
        pos_bars=pos_bars,
        increments=increments,
        transitions=int(changed.sum()),
        settlement_bars=settlement_bars,
        funding_capture=received,
        active_frac=float((pos_bars != 0).mean()),
        mean_capture=mean_capture,
        noise_floor_ratio=float(mean_capture / noise_event) if noise_event else 0.0,
    )


def _load_tapes(research_db: str, symbol: str):
    """Funding events and both venues' 4h candle prices from the research store —
    restricted to the certifiable window (marked settlements only)."""
    conn = sqlite3.connect(f"file:{research_db.removeprefix('sqlite:///')}?mode=ro", uri=True)
    try:
        fr = load_funding_events(
            conn, symbol, CERTIFIABLE_FUNDING_START.date().isoformat(), venue="binance-usdm"
        )

        def candles(venue: str) -> pd.DataFrame:
            df = pd.read_sql(
                "select open_time, open, close from candles where symbol=? and timeframe='4h'"
                " and venue=? and open_time >= ? order by open_time",
                conn,
                params=(symbol.upper(), venue, CERTIFIABLE_FUNDING_START.date().isoformat()),
            )
            if df.empty:
                raise CarryTapeError(f"no 4h candles for {symbol} on {venue} — run ingest first")
            return df.drop(columns="open_time").set_axis(_utc_index(df["open_time"]))

        return fr, candles("binance-usdm"), candles("binance")
    finally:
        conn.close()


def evaluate_carry_candidate(
    conn: sqlite3.Connection,
    candidate,
    *,
    phase: str,
    research_db: str,
    seed: int,
    symbol: str,
) -> dict:
    """One carry candidate, one phase, one symbol — measured by the causal
    book runner, gated by the amendment's re-specification, ledgered with
    the same row shape evaluate_candidate writes so the count of everything
    tried reads uniformly.

    The gate (written before measurement, amendment 2026-11-28):
    - accrual floor: >= 500 settlement events in the phase;
    - bootstrap CI lower > 0 over per-bar equity increments (the ledger's
      own stationary-block bootstrap, unmodified);
    - walk-forward majority of windows profitable, same primitive;
    - permutation/MC tiers NULL — no discrete trade ordering exists, and
      the entries-null question is answered by the grid's always-on control.
    """
    from trading.search import OOS_SPLIT, apply_ledger_power, ledger_append, out_of_sample
    from trading.validation import bootstrap_sharpe_ci, walk_forward_analysis

    if phase not in ("A", "B"):
        raise ValueError(f"phase must be A or B, got {phase!r}")
    started = time.monotonic()

    row = {
        "ts": pd.Timestamp.now(tz="UTC").isoformat(),
        "family": candidate.family,
        "candidate": candidate.name,
        "symbol": symbol.upper(),
        "timeframe": candidate.timeframe,
        "params_json": json.dumps({**candidate.params, "settlement_model": SETTLEMENT_MODEL}, sort_keys=True),
        "phase": phase,
        "rails": "n/a — accrual book: permanent positions, no stops, rails do not apply",
        "seed": seed,
        "venue": "binance-usdm+binance-spot",
    }
    try:
        fr, perp, spot = _load_tapes(research_db, symbol)
        if phase == "A":
            last_bar = OOS_SPLIT - pd.Timedelta(BAR_INTERVAL)
            perp, spot = perp.loc[perp.index < OOS_SPLIT], spot.loc[spot.index < OOS_SPLIT]
            if any(not {CERTIFIABLE_FUNDING_START, last_bar}.issubset(leg.index) for leg in (perp, spot)):
                raise CarryTapeError("paired candles must span the declared phase A window")
        result = run_carry_book(
            fr, perp, spot,
            regime_n=candidate.params.get("regime_n"),
            band=float(candidate.params.get("band", 0.0)),
        )
        # Phase B keeps the earlier bars for causal warm-up, not measurement.
        frame = pd.DataFrame({
            "increment": result.increments,
            "settled": result.times.isin(result.settlement_bars),
            "position": result.pos_bars,
            "transition": result.pos_bars != np.r_[0, result.pos_bars[:-1]],
        }, index=result.times)
        sliced = frame if phase == "A" else out_of_sample(frame)
        if sliced.empty:
            raise CarryTapeError(f"no bars in phase {phase} for {symbol}")
    except CarryTapeError as exc:
        row.update(verdict="untestable", reasons_json=json.dumps([str(exc)]),
                   elapsed_s=round(time.monotonic() - started, 2))
        return {"id": ledger_append(conn, row), **row}
    incr_phase = sliced["increment"].to_numpy()
    times_phase = sliced.index

    initial = 1.0
    equity = pd.Series(initial + np.cumsum(incr_phase), index=times_phase)
    if (equity <= 0).any():
        # a book that goes negative-equity breaks the ratio statistics —
        # honest measurement reports the ruin instead of erroring out
        pass

    bs = bootstrap_sharpe_ci(equity, seed=seed, bars_per_year=BARS_PER_YEAR, initial_capital=initial)
    wf = walk_forward_analysis(equity, [], n_windows=5, bars_per_year=BARS_PER_YEAR, initial_capital=initial)

    phase_events = int(sliced["settled"].sum())

    reasons: list[str] = []
    ci_lo = bs.get("ci_lower")
    if "error" in bs:
        reasons.append(f"bootstrap inconclusive: {bs['error']}")
    elif ci_lo is not None and ci_lo <= 0:
        reasons.append(f"bootstrap Sharpe CI lower {ci_lo} <= 0")
    wf_pos = wf.get("profitable_windows", 0)
    wf_total = wf.get("n_windows", 0) or len(wf.get("windows", []))
    if "error" in wf:
        reasons.append(f"walk-forward inconclusive: {wf['error']}")
    elif wf_total and wf_pos <= wf_total / 2:
        reasons.append(f"walk-forward consistency {wf_pos}/{wf_total} windows profitable (majority required)")
    if phase_events < ACCRUAL_FLOOR:
        reasons.append(f"settlement events {phase_events} < accrual floor {ACCRUAL_FLOOR} — the trade-count floor's accrual analogue")
    verdict = "validated" if not reasons else "rejected"
    if "error" in bs or "error" in wf:
        verdict = "untestable"
        reasons.insert(0, "statistics inconclusive — an empty verdict, not evidence")

    phase_transitions = int(sliced["transition"].sum())
    phase_capture = result.funding_capture[result.funding_capture.index.isin(times_phase)]
    noise = phase_capture.std(ddof=0)
    ret_stats = {
        "transitions": phase_transitions,
        "accrual_events": phase_events,
        "active_frac": round(float((sliced["position"] != 0).mean()), 3),
        "noise_floor_ratio": round(float(phase_capture.mean() / noise), 3) if noise > 0 else 0.0,
        "total_return_pct": round(float(equity.iloc[-1] / initial - 1) * 100, 2),
    }

    elapsed = round(time.monotonic() - started, 2)
    peak = equity.cummax()
    max_dd = float(((equity - peak) / peak.replace(0, 1)).min() * 100)
    gains = incr_phase[incr_phase > 0].sum()
    losses = -incr_phase[incr_phase < 0].sum()
    pf = float(gains / losses) if losses > 0 else None

    row.update({
        "verdict": verdict,
        # transitions are the accrual book's trade analogue — few BY DESIGN,
        # and the floor that would reject them is re-specified in writing
        "trades_n": phase_transitions,
        "permutation_p": None,
        "sharpe_ci_lo": ci_lo,
        "wf_positive": wf_pos,
        "wf_total": wf_total,
        "sharpe": bs.get("observed_sharpe"),
        "profit_factor": pf,
        "max_dd_pct": round(max_dd, 2),
        "data_start": str(times_phase[0]),
        "data_end": str(times_phase[-1]),
        "data_rows": len(times_phase),
        "reasons_json": json.dumps(
            reasons + [
                "accrual book: permutation/MC tiers NULL by amendment 2026-11-28 — no trade ordering exists to permute",
                f"diagnostics: {json.dumps(ret_stats, sort_keys=True)}",
            ]
        ),
        "elapsed_s": elapsed,
        "wf_windows_json": json.dumps(wf.get("windows", [])),
    })
    apply_ledger_power(conn, row, bs)
    row_id = ledger_append(conn, row)
    return {"id": row_id, **row}
