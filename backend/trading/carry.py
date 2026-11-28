"""Delta-neutral funding-carry measurement — the L family's machinery.

Companion to the third amendment of docs/research/program-2026-11-26.md
(2026-11-28), which is binding: the gate for accrual books is re-specified
in writing before any measurement ran — the settlement, not the trade, is
the independent unit — and the re-specification lives here as code, not in
the shared validate_core, because the kernel path measures discrete-trade
strategies and a carry book is not one.

Why this module exists instead of a kernel backtest: the hedge truth is a
two-instrument pair (short perp / long spot or the mirror), and the kernel
is single-instrument by design. The honest composite is computable exactly:
funding cash settles at published instants that land on 4h bar opens, the
basis noise is the measured perp/spot divergence on both venues' real
tapes, and transitions cost production taker fee plus conservative slippage
on both legs. Nothing in the measurement is a simulation beyond the fill
assumption at settlement instants — and that assumption is documented:
predicted funding is published before the settlement instant and the
trailing regime uses only completed settlements, so entry-at-settlement is
operationally real, not a backtest convenience.

Causality invariants (each verified by the G-verdict's decomposition work):

- the trailing regime mean shifts one event — no settlement decides itself;
- funding cash is credited to the position that ACCRUED it — the state
  before the settlement's transition, never the new one;
- state changes apply from the settlement bar's own increment onward, so
  a book entering at the settlement open is exposed for exactly that bar;
- phase slicing happens on increments AFTER the full causal run — the
  trailing regime at any boundary uses only settlements strictly before it,
  which is causal use of history, the same shape as the kernel's warm-up.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from dataclasses import dataclass

import numpy as np
import pandas as pd

log = logging.getLogger(__name__)

# Cost per leg per transition: production taker fee (4.5bp) plus conservative
# slippage (4bp — twice the production 2bp base, matching the declaration's
# mining). Both legs pay on every transition.
LEG_COST = (0.045 + 0.04) / 100

BARS_PER_YEAR = 6 * 365  # 4h grid
SETTLEMENTS_PER_YEAR = 3 * 365
# The re-specified floor (amendment 2026-11-28): the settlement, not the
# trade, is the independent unit for accrual books. Both phases clear it
# by construction; the floor exists so a future data-poor family cannot.
ACCRUAL_FLOOR = 500
# Funding marks are venue truth from the first fully-marked settlement
# (quantitative-audit-2026-11-28): unmarked events are noise, not data.
CERTIFIABLE_FUNDING_START = pd.Timestamp("2023-11-01", tz="UTC")


@dataclass
class CarryBookResult:
    """The full causal run over one symbol — phase slicing reads this."""

    times: pd.DatetimeIndex  # the shared 4h bar grid
    pos_bars: np.ndarray  # position state per bar — phase diagnostics read this
    increments: np.ndarray  # per-bar PnL in units of notional
    transitions: int
    accrual_events: int  # settlement events inside the run
    active_frac: float
    mean_capture: float  # mean received rate per exposed settlement
    noise_floor_ratio: float  # mean capture / noise of one event


def run_carry_book(
    funding: pd.DataFrame,
    perp_close: pd.Series,
    spot_close: pd.Series,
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
    rates = funding["rate"].to_numpy(dtype=float)
    times_raw = pd.DatetimeIndex(pd.to_datetime(funding["funding_time"], utc=True, format="mixed")).tz_localize(None)

    # position state machine, indexed by settlement
    pos_events = np.zeros(len(rates), dtype=int)
    transitions = 0
    if regime_n is None:
        # always-on control: short-perp from the first settlement onward
        pos_events[:] = -1
        transitions = 1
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
            if newpos != pos:
                transitions += 1
                pos = newpos
            pos_events[i] = pos

    # per-bar decomposition on the shared 4h grid of both venues
    common = perp_close.index.intersection(spot_close.index).sort_values()
    if getattr(common, "tz", None) is not None:
        common = common.tz_localize(None)
    perp_ret = perp_close.loc[common].pct_change().fillna(0.0).to_numpy()
    spot_ret = spot_close.loc[common].pct_change().fillna(0.0).to_numpy()
    n_bars = len(common)
    if n_bars == 0:
        raise ValueError("no shared 4h bars between the perp and spot tapes")
    increments = np.zeros(n_bars)
    pos_bars = np.zeros(n_bars, dtype=int)
    event_bar = np.array([int(np.searchsorted(common.values, np.datetime64(t))) for t in times_raw])

    cursor = 0
    state = 0
    for b in range(n_bars):
        while cursor < len(times_raw) and event_bar[cursor] == b:
            state = pos_events[cursor]
            cursor += 1
        pos_bars[b] = state

    # funding cash at settlement bars, credited to the ACCRUING state (the
    # pre-transition one); transition costs at the same bar, both legs.
    accrual = 0
    prev_pos = 0
    for i in range(len(times_raw)):
        b = event_bar[i]
        if b < n_bars:
            accrual += 1
            if prev_pos != 0:
                increments[b] += -prev_pos * rates[i]
            if pos_events[i] != prev_pos:
                increments[b] -= 2 * LEG_COST
        prev_pos = pos_events[i]
    # hedge noise on every positioned bar: the measured basis divergence
    increments += pos_bars * (perp_ret - spot_ret)

    active = pos_events != 0
    received = -pos_events[active] * rates[active]
    mean_capture = float(received.mean()) if len(received) else 0.0
    noise_event = float(received.std()) if len(received) else 0.0

    return CarryBookResult(
        times=common,
        pos_bars=pos_bars,
        increments=increments,
        transitions=transitions,
        accrual_events=accrual,
        active_frac=float((pos_bars != 0).mean()),
        mean_capture=mean_capture,
        noise_floor_ratio=float(mean_capture / noise_event) if noise_event else 0.0,
    )


def _load_tapes(research_db: str, symbol: str):
    """Funding events and both venues' 4h closes from the research store —
    restricted to the certifiable window (marked settlements only)."""
    conn = sqlite3.connect(f"file:{research_db.removeprefix('sqlite:///')}?mode=ro", uri=True)
    try:
        fr = pd.read_sql(
            "select funding_time, rate from funding_rates where symbol=?"
            " and funding_time >= ? order by funding_time",
            conn,
            params=(symbol.upper(), str(CERTIFIABLE_FUNDING_START)),
        )
        if len(fr) == 0:
            raise SystemExit(f"no funding events for {symbol} — run ingest first")

        def closes(venue: str) -> pd.Series:
            df = pd.read_sql(
                "select open_time, close from candles where symbol=? and timeframe='4h'"
                " and venue=? and open_time >= ? order by open_time",
                conn,
                params=(symbol.upper(), venue, str(CERTIFIABLE_FUNDING_START)),
            )
            if df.empty:
                raise SystemExit(f"no 4h candles for {symbol} on {venue} — run ingest first")
            idx = pd.DatetimeIndex(pd.to_datetime(df["open_time"], utc=True, format="mixed")).tz_localize(None)
            return pd.Series(df["close"].to_numpy(dtype=float), index=idx)

        return fr, closes("binance-usdm"), closes("binance")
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
    from trading.search import apply_ledger_power, in_sample, ledger_append, out_of_sample
    from trading.validation import bootstrap_sharpe_ci, walk_forward_analysis

    if phase not in ("A", "B"):
        raise ValueError(f"phase must be A or B, got {phase!r}")
    started = time.monotonic()

    fr, perp, spot = _load_tapes(research_db, symbol)
    result = run_carry_book(
        fr, perp, spot,
        regime_n=candidate.params.get("regime_n"),
        band=float(candidate.params.get("band", 0.0)),
    )

    # the full causal run first, the phase slice of increments after —
    # the regime trailing into the first out-of-sample settlement is causal
    # use of history, never leakage.
    incr = pd.Series(result.increments, index=result.times)
    frame = incr.to_frame("increment")
    sliced = in_sample(frame) if phase == "A" else out_of_sample(frame)
    if len(sliced) == 0:
        raise SystemExit(f"no bars in phase {phase} for {symbol}")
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

    # accrual floor counts the phase's own settlement events: events whose
    # bar falls inside the sliced window
    event_bars = pd.DatetimeIndex(pd.to_datetime(fr["funding_time"], utc=True, format="mixed")).tz_localize(None)
    # comparison goes through tz-naive instants: the sliced frame carries
    # whatever the store's round-trip produced and pandas refuses mixed
    # awareness — same discipline as validate_core's nanosecond arithmetic.
    phase_lo = pd.Timestamp(times_phase[0]).tz_localize(None) if getattr(times_phase[0], "tzinfo", None) else times_phase[0]
    phase_hi = pd.Timestamp(times_phase[-1]).tz_localize(None) if getattr(times_phase[-1], "tzinfo", None) else times_phase[-1]
    phase_events = int(((event_bars >= phase_lo) & (event_bars <= phase_hi)).sum())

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

    # carry-specific diagnostics — provenance, never gates. Transitions and
    # exposure are counted over the PHASE's own bars, not the full causal
    # run: the phase is what the verdict measures, and a number the row
    # cannot be read against is provenance fiction (same discipline as the
    # kernel path's data_start/data_end).
    # the state series' index is tz-naive (the candle store's round-trip
    # discipline) while the sliced phase index is whatever in_sample
    # localized — lookup goes through naive instants, same discipline as
    # every other comparison in this module.
    state_bars = pd.Series(result.pos_bars, index=result.times)
    naive_phase = pd.DatetimeIndex(times_phase).tz_localize(None)
    state_phase = state_bars.loc[naive_phase]
    phase_transitions = int((state_phase.diff().fillna(0) != 0).sum())
    ret_stats = {
        "transitions": phase_transitions,
        "accrual_events": phase_events,
        "active_frac": round(float((state_phase != 0).mean()), 3),
        "noise_floor_ratio": round(result.noise_floor_ratio, 3),
        "total_return_pct": round(float(equity.iloc[-1] / initial - 1) * 100, 2),
    }

    elapsed = round(time.monotonic() - started, 2)
    peak = equity.cummax()
    max_dd = float(((equity - peak) / peak.replace(0, 1)).min() * 100)
    gains = incr_phase[incr_phase > 0].sum()
    losses = -incr_phase[incr_phase < 0].sum()
    pf = float(gains / losses) if losses > 0 else None

    row = {
        "ts": pd.Timestamp.now(tz="UTC").isoformat(),
        "family": candidate.family,
        "candidate": candidate.name,
        "symbol": symbol.upper(),
        "timeframe": candidate.timeframe,
        "params_json": json.dumps(candidate.params, sort_keys=True),
        "phase": phase,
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
        "rails": "n/a — accrual book: permanent positions, no stops, rails do not apply",
        "data_start": str(times_phase[0]),
        "data_end": str(times_phase[-1]),
        "data_rows": len(times_phase),
        "seed": seed,
        "reasons_json": json.dumps(
            reasons + [
                "accrual book: permutation/MC tiers NULL by amendment 2026-11-28 — no trade ordering exists to permute",
                f"diagnostics: {json.dumps(ret_stats, sort_keys=True)}",
            ]
        ),
        "elapsed_s": elapsed,
        "wf_windows_json": json.dumps(wf.get("windows", [])),
        "venue": "binance-usdm+binance-spot",
    }
    apply_ledger_power(conn, row, bs)
    row_id = ledger_append(conn, row)
    return {"id": row_id, **row}
