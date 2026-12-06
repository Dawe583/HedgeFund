"""Subprocess runner for restart tests — one desk process per lifetime, the
way production runs.

The kernel's live node is architecturally one-per-process: clock and
component registries are process-global, and two sequential TradingNodes in
one interpreter share leftover state that intermittently blocks the second
node's startup or drops bars mid-run (measured 2026-11-25: in-process phase-2
stalls at emitted=0 in the majority of loaded runs; subprocess phase-2 is
deterministic across repeated iterations). A restart test that runs both
lifetimes in one process therefore measures an off-label configuration —
production restarts are new processes, so the test spawns them.

Protocol: each invocation prints one JSON line to stdout with the run's
facts; the parent test reads rows from the shared SQLite file for the DB-side
truth and the JSON for the in-memory side.
"""

from __future__ import annotations

import json
import sys
import threading
import time

import sqlalchemy as sa

# the runner is exec'd with cwd=backend — tests_trading is importable only
# through the package path
from tests_trading.test_desk import _candles_from_df, _ohlcv, Signal
from trading.backtest.engine import BTConfig
from trading.kernel import build_bars
from trading.models import (
    OpenPosition,
    init_schema,
    make_engine,
    make_session_factory,
)
from trading.desk.node import DeskNode, DeskSpec
from trading.desk.replay import ReplayFeeder


class WideLong:
    """One long at bar 150, protective levels wide enough that the tape never
    hits them — every close comes from the timeout logic."""

    def signal(self, i, df):
        if len(df) - 1 == 150:
            return Signal(side="long", confidence=0.9, stop_atr=50.0, tp_rr=20.0)
        return None


def _make_spec():
    return DeskSpec(
        bot="t1",
        symbol="BTCUSDT",
        timeframe="4h",
        strategy_cls=WideLong,
        bt_config=BTConfig(max_bars_in_trade=60),
    )


def phase1(db_path: str) -> None:
    """Fresh desk, feed bars[:190] — the position opens and stays open past
    the segment end (timeout close lands ~211)."""
    raw = _ohlcv(n=700)
    engine = make_engine(f"sqlite:///{db_path}")
    init_schema(engine)
    session_factory = make_session_factory(engine)
    spec = _make_spec()
    desk = DeskNode(specs=[spec], session_factory=session_factory, seed_history=lambda s, t: [])
    desk.build()
    instrument = desk.instruments["t1"]
    bars = build_bars(raw, instrument, "4h")
    feeder = ReplayFeeder(
        bars=bars[:190],
        instrument=instrument,
        interval_ms=5,
        quiescence=lambda: (desk._strategy_for("t1")._k + 1 >= feeder.emitted and desk.states["t1"].order_chain_drained()),
    )
    t = threading.Thread(target=desk.node.run, daemon=True)
    desk.node.trader.add_actor(feeder)
    t.start()
    row = None
    deadline = time.time() + 30
    while time.time() < deadline:
        s = session_factory()
        try:
            row = s.execute(sa.select(OpenPosition).where(OpenPosition.bot == "t1")).scalar_one_or_none()
        finally:
            s.close()
        if row is not None and feeder.emitted >= 190:
            break
        time.sleep(0.2)
    out = {
        "emitted": feeder.emitted,
        "open_row": None
        if row is None
        else {
            "entry_price": row.entry_price,
            "stop_loss": row.stop_loss,
            "take_profit": row.take_profit,
            "signal_time": row.signal_time.isoformat() if row.signal_time else None,
        },
    }
    print("RESULT " + json.dumps(out), flush=True)
    try:
        desk.node.stop()
    except Exception:
        pass


def phase2(db_path: str, seed_depth: int) -> None:
    """Restarted desk against the same DB. seed_depth controls how much
    history the new process sees: 190 seeds everything the first process saw
    (the recoverable path); shallow seeds can drop the signal bar, which must
    produce the unrecoverable close."""
    raw = _ohlcv(n=700)
    candles = _candles_from_df(raw)
    engine = make_engine(f"sqlite:///{db_path}")
    init_schema(engine)
    session_factory = make_session_factory(engine)
    spec = _make_spec()
    seed = candles[170:190] if seed_depth < 0 else candles[:seed_depth]
    desk = DeskNode(specs=[spec], session_factory=session_factory, seed_history=lambda s, t: seed)
    desk.build()
    desk.rearm_open_positions()
    instrument = desk.instruments["t1"]
    bars = build_bars(raw, instrument, "4h")
    feeder = ReplayFeeder(
        bars=bars[190:400],
        instrument=instrument,
        interval_ms=5,
        quiescence=lambda: (desk._strategy_for("t1")._k + 1 >= feeder.emitted and desk.states["t1"].order_chain_drained()),
    )
    t = threading.Thread(target=desk.node.run, daemon=True)
    desk.node.trader.add_actor(feeder)
    t.start()
    deadline = time.time() + 30
    while time.time() < deadline:
        if feeder.emitted >= 210:
            break
        time.sleep(0.2)
    time.sleep(2)
    strat = desk._strategy_for("t1")
    state = desk.states["t1"]
    open_pos = strat._open_pos
    out = {
        "emitted": feeder.emitted,
        "fills": [(f["role"], f["price"]) for f in state.fills],
        "positions": [
            {
                "closed": bool(p.get("closed")),
                "rearmed": bool(p.get("rearmed")),
                "signal_bar": p.get("signal_bar"),
                "stop_loss": p.get("stop_loss"),
                "take_profit": p.get("take_profit"),
                "entry_price": (p.get("entry_fill") or {}).get("price"),
                "exit_role": (p.get("exit_fill") or {}).get("role"),
            }
            for p in state.positions
        ],
        "open_pos": None
        if open_pos is None
        else {
            "rearmed": bool(open_pos.get("rearmed")),
            "signal_bar": open_pos.get("signal_bar"),
            "stop_loss": open_pos.get("stop_loss"),
            "take_profit": open_pos.get("take_profit"),
            "pending": bool(open_pos.get("pending", True)),
        },
    }
    print("RESULT " + json.dumps(out), flush=True)
    try:
        desk.node.stop()
    except Exception:
        pass


def parity(db_path: str) -> None:
    """Full tape, ScalpTrend, quiescence-paced — the live half of the parity
    contract. Runs in its own process for the same reason the restart phases
    do: a BacktestEngine never registers here, the node boots clean, and the
    measured path is the unmodified kernel."""
    from trading.bots.scalp_bot import ScalpTrend

    raw = _ohlcv(n=700)
    engine = make_engine(f"sqlite:///{db_path}")
    init_schema(engine)
    session_factory = make_session_factory(engine)
    cfg = BTConfig(max_bars_in_trade=30)
    spec = DeskSpec(bot="scalp", symbol="BTCUSDT", timeframe="4h", strategy_cls=ScalpTrend, bt_config=cfg)
    desk = DeskNode(specs=[spec], session_factory=session_factory, seed_history=lambda s, t: [])
    desk.build()
    instrument = desk.instruments["scalp"]
    bars = build_bars(raw, instrument, "4h")
    feeder = ReplayFeeder(
        bars=bars,
        instrument=instrument,
        interval_ms=5,
        quiescence=lambda: (desk._strategy_for("scalp")._k + 1 >= feeder.emitted and desk.states["scalp"].order_chain_drained()),
    )
    t = threading.Thread(target=desk.node.run, daemon=True)
    desk.node.trader.add_actor(feeder)
    t.start()
    deadline = time.time() + 40
    while time.time() < deadline:
        # emission of the last bar proves only the second-to-last bar was
        # processed — the pacing contract emits bar k once bar k-1 completed.
        # The result snapshot is meaningful only when the final bar's own
        # on_bar has run and every command it may have submitted is
        # adjudicated, which is what the drain waits on directly.
        if (
            feeder.emitted >= len(bars)
            and desk._strategy_for("scalp")._k + 1 >= len(bars)
            and desk.states["scalp"].order_chain_drained()
        ):
            break
        time.sleep(0.2)
    state = desk.states["scalp"]
    time.sleep(2)
    out = {
        "emitted": feeder.emitted,
        "positions": [
            {
                "closed": bool(p.get("closed")),
                "side": p.get("side"),
                "qty": p.get("qty"),
                "entry_price_net": p.get("entry_price_net"),
                "exit_price_net": p.get("exit_price_net"),
                "exit_role": (p.get("exit_fill") or {}).get("role"),
                "pnl": p.get("pnl"),
            }
            for p in state.positions
        ],
    }
    print("RESULT " + json.dumps(out), flush=True)
    try:
        desk.node.stop()
    except Exception:
        pass


def _falling_tape(n=400, start=None):
    """A tape that only falls — every long with a tight stop is a guaranteed
    stop-out, the loss machine the kill-switch regression runs on. Future-
    anchored like _ohlcv (the replay pacing demands it); noise small enough
    that stops dominate and the 12% drawdown is arithmetic, not luck.

    start: explicit anchor for cross-process equality comparisons — three
    subprocesses launched seconds apart can straddle a 4h boundary on the
    wall-clock anchor, and an equality test that compares them needs the
    tape byte-identical, not just the values."""
    import numpy as np
    import pandas as pd

    rng = np.random.default_rng(7)
    close = 40_000 - np.arange(n) * 60.0 + rng.normal(0, 5, n)
    open_ = np.concatenate([[close[0] + 60.0], close[:-1] + 60.0])
    high = np.maximum(open_, close) * 1.0005
    low = np.minimum(open_, close) * 0.9995
    vol = np.abs(rng.normal(1000, 100, n))
    if start is None:
        start = pd.Timestamp.now(tz="UTC").floor("4h") + pd.Timedelta("4h")
    idx = pd.date_range(start, periods=n, freq="4h", tz="UTC")
    return pd.DataFrame(
        {"open": open_, "high": high, "low": low, "close": close, "volume": vol},
        index=idx,
    )


class LossMachine:
    """Long on every bar from warm-up on, tight stop, far target — on the
    falling tape every entry is a guaranteed stop-out. The sizing pins each
    loss at ~leverage × risk_per_trade of equity, so the kill-switch trip is
    a matter of bars, not chance."""

    def signal(self, i, df):
        if i >= 5:
            return Signal(side="long", confidence=0.9, stop_atr=0.5, tp_rr=10.0)
        return None


def _kt_spec():
    return DeskSpec(
        bot="t1",
        symbol="BTCUSDT",
        timeframe="4h",
        strategy_cls=LossMachine,
        bt_config=BTConfig(
            fee_pct=0.0,
            slippage_bps=0.0,
            confidence_min=0.5,
            leverage=5.0,
            max_symbol_exposure=500.0,
            max_gross_exposure=500.0,
            # the daily-loss rail must not fire first and starve the
            # kill-switch of its day — the regression isolates the kill latch
            daily_loss_pct=0.99,
            max_bars_in_trade=300,
        ),
    )


def _kt_desk(db_path: str, seed):
    engine = make_engine(f"sqlite:///{db_path}")
    init_schema(engine)
    session_factory = make_session_factory(engine)
    spec = _kt_spec()
    desk = DeskNode(specs=[spec], session_factory=session_factory, seed_history=lambda s, t: seed)
    desk.build()
    return desk, session_factory


def _kt_feed(desk, bars, upto=None):
    raw_bars = bars if upto is None else bars[:upto]
    instrument = desk.instruments["t1"]
    feeder = ReplayFeeder(
        bars=raw_bars,
        instrument=instrument,
        interval_ms=5,
        quiescence=lambda: (desk._strategy_for("t1")._k + 1 >= feeder.emitted and desk.states["t1"].order_chain_drained()),
    )
    desk.node.trader.add_actor(feeder)
    return feeder


def _drain(desk, feeder, n_bars, timeout=60.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if (
            feeder.emitted >= n_bars
            and desk._strategy_for("t1")._k + 1 >= n_bars
            and desk.states["t1"].order_chain_drained()
        ):
            return
        time.sleep(0.1)
    raise SystemExit(f"feeder never drained: emitted={feeder.emitted} of {n_bars}")


def _kt_state_export(desk, feeder, extra):
    state = desk.states["t1"]
    out = {
        "emitted": feeder.emitted,
        "kill_tripped": bool(state.rails.kill_tripped),
        "fills": [(f["role"], round(f["price"], 2), int(f["ts_event"])) for f in state.fills],
        "vetoes": [{"rail": v.get("rail"), "tape_ts": v.get("tape_ts")} for v in state.vetoes],
        "rail_events": [
            {
                "rail": e["rail"],
                "decision": e["decision"],
                "ts": e["ts"],
                "peak_equity": (e.get("inputs") or {}).get("peak_equity"),
            }
            for e in state.rail_events
        ],
    }
    out.update(extra)
    return out


def kt_phase1(db_path: str) -> None:
    """Fresh desk on the falling tape: the loss machine must TRIP the
    kill-switch and the trip must land in the kv store — the write half of
    defect 2's repair, proven inside a real desk process."""
    from trading.models import get_state

    raw = _falling_tape(n=400)
    desk, session_factory = _kt_desk(db_path, seed=[])
    instrument = desk.instruments["t1"]
    bars = build_bars(raw, instrument, "4h")
    feeder = _kt_feed(desk, bars, upto=200)
    t = threading.Thread(target=desk.node.run, daemon=True)
    t.start()
    _drain(desk, feeder, 200)
    time.sleep(1)
    session = session_factory()
    try:
        kv_latch = get_state(session, "kill_tripped/t1")
        kv_meta = get_state(session, "kill_trip_meta/t1")
    finally:
        session.close()
    out = _kt_state_export(
        desk,
        feeder,
        {"kv_latch": kv_latch, "kv_meta": kv_meta},
    )
    print("RESULT " + json.dumps(out), flush=True)
    try:
        desk.node.stop()
    except Exception:
        pass


def kt_phase2(db_path: str) -> None:
    """The restart regression, end to end: boot a NEW process against the
    tripped database — the desk must come up killed (read half), veto every
    entry attempt, and after the operator's reset_kill_state mid-run the
    running rail must release and entries must flow again."""
    from trading.risk import reset_kill_state

    raw = _falling_tape(n=400)
    candles = _candles_from_df(raw)
    desk, session_factory = _kt_desk(db_path, seed=candles[:200])
    desk.rearm_open_positions()
    instrument = desk.instruments["t1"]
    bars = build_bars(raw, instrument, "4h")
    feeder = _kt_feed(desk, bars[200:360])
    t = threading.Thread(target=desk.node.run, daemon=True)
    t.start()

    # the operator: once the restarted desk has had its chance to veto
    # (bar 30 of the segment — entries are attempted from the first bars),
    # reset the kill state exactly as the operator endpoint does
    reset_done = threading.Event()

    def operator():
        deadline = time.time() + 60
        while time.time() < deadline and feeder.emitted < 30:
            time.sleep(0.05)
        reset_kill_state(session_factory, note="regression drill — operator un-kill")
        reset_done.set()

    op = threading.Thread(target=operator, daemon=True)
    op.start()
    _drain(desk, feeder, 160)
    op.join(timeout=30)
    time.sleep(1)
    out = _kt_state_export(desk, feeder, {"reset_done": reset_done.is_set()})
    print("RESULT " + json.dumps(out), flush=True)
    try:
        desk.node.stop()
    except Exception:
        pass

def kt_phase3(db_path: str) -> None:
    """Defect D2's restart regression (soak window 1, 2026-11-29): boot a
    THIRD process against the post-reset database. The pre-repair boot
    floored the rail peak at the all-time realized maximum — the starting
    bankroll on this loss-only tape — so the reset never survived the
    restart it was granted in. The repaired boot floors at the realized
    curve SINCE the reset: strictly below the bankroll, and any later
    veto must explain itself with that re-baselined peak, never with the
    pre-reset one."""
    raw = _falling_tape(n=400)
    candles = _candles_from_df(raw)
    desk, session_factory = _kt_desk(db_path, seed=candles[:300])
    desk.rearm_open_positions()
    state = desk.states["t1"]
    boot_peak = float(state.rails.peak_equity)
    boot_tripped = bool(state.rails.kill_tripped)
    instrument = desk.instruments["t1"]
    bars = build_bars(raw, instrument, "4h")
    feeder = _kt_feed(desk, bars[300:340])
    t = threading.Thread(target=desk.node.run, daemon=True)
    t.start()
    _drain(desk, feeder, 40)
    time.sleep(1)
    out = _kt_state_export(
        desk,
        feeder,
        {"boot_peak": boot_peak, "boot_tripped": boot_tripped},
    )
    print("RESULT " + json.dumps(out), flush=True)
    try:
        desk.node.stop()
    except Exception:
        pass


# ----------------------------------------------------- equity reconstruction
# The never-restarted reference vs the two-process restarted run. The tape
# anchor is FIXED (2030) because three subprocesses launched seconds apart
# can straddle a 4h boundary on a wall-clock anchor — the equality
# comparison needs the tape byte-identical, and 2030 is far enough in the
# future to keep the replay pacing invariant the wall anchor exists for.

EQ_START = "2030-01-01T00:00:00Z"


def _shaped_tape(n=400):
    """Rise-then-fall on the fixed 2030 anchor: the rise grows the rail
    peak through both realized wins and unrealized marks (the high-water
    the restart must remember), the fall banks the losses the restart must
    not forget. Noise small against the drift so the shape is arithmetic,
    not luck."""
    import numpy as np
    import pandas as pd

    rng = np.random.default_rng(7)
    drift = np.concatenate([np.full(80, 15.0), np.full(n - 80, -75.0)])
    close = 40_000 + np.cumsum(drift) + rng.normal(0, 5, n)
    open_ = np.concatenate([[close[0] - 15.0], close[:-1]])
    high = np.maximum(open_, close) * 1.0005
    low = np.minimum(open_, close) * 0.9995
    vol = np.abs(rng.normal(1000, 100, n))
    start = pd.Timestamp(EQ_START)
    idx = pd.date_range(start, periods=n, freq="4h", tz="UTC")
    return pd.DataFrame(
        {"open": open_, "high": high, "low": low, "close": close, "volume": vol},
        index=idx,
    )


def _eq_spec():
    # leverage 1, 10-bar timeout, moderate stop: the machine turns over
    # positions continuously without bankrupting itself, so post-boundary
    # sizing carries the reconstruction evidence. The kill-switch must NOT
    # trip: a tripped rail vetoes the very entries whose quantities are
    # the evidence.
    return DeskSpec(
        bot="t1",
        symbol="BTCUSDT",
        timeframe="4h",
        strategy_cls=ShapedLossMachine,
        bt_config=BTConfig(
            fee_pct=0.0,
            slippage_bps=0.0,
            confidence_min=0.5,
            leverage=1.0,
            max_symbol_exposure=500.0,
            max_gross_exposure=500.0,
            killswitch_dd_pct=0.99,
            daily_loss_pct=0.99,
            max_bars_in_trade=10,
        ),
    )

class ShapedLossMachine:
    """The equity-reconstruction scenario's machine: always long on a
    strict cadence, moderate stop, short timeout. The cadence is the
    experiment's control: positions are entered on i%CYCLE==ENTER and
    time out after CYCLE-ENTER-1 bars at the latest, so the machine is
    PROVABLY flat on the bar before each cycle start — and the segment
    boundary is chosen on that flat bar. No position ever crosses the
    restart seam, the re-arm divergence class never enters the evidence,
    and exact equality with the never-restarted reference is a question
    about reconstruction and nothing else.

    Quantities are the sizing evidence: they scale with the equity the
    run believes it has, which is exactly what reconstruction must carry
    across the restart."""

    CYCLE = 24
    ENTER = 0

    def signal(self, i, df):
        if i >= 5 and i % self.CYCLE == self.ENTER:
            return Signal(side="long", confidence=0.9, stop_atr=1.5, tp_rr=10.0)
        return None



def _eq_desk(db_path: str, seed):
    engine = make_engine(f"sqlite:///{db_path}")
    init_schema(engine)
    session_factory = make_session_factory(engine)
    desk = DeskNode(specs=[_eq_spec()], session_factory=session_factory, seed_history=lambda s, t: seed)
    desk.build()
    return desk, session_factory


def _eq_export(desk, feeder, extra=None):
    state = desk.states["t1"]
    out = {
        "emitted": feeder.emitted,
        "final_realized": state.realized_net,
        "final_peak": state.rails.peak_equity,
        "positions": [
            {
                "closed": bool(p.get("closed")),
                "side": p.get("side"),
                "qty": p.get("qty"),
                "entry_price_net": p.get("entry_price_net"),
                "exit_price_net": p.get("exit_price_net"),
                "pnl": p.get("pnl"),
            }
            for p in state.positions
        ],
    }
    out.update(extra or {})
    return out


def _eq_run(desk, feeder, n_bars):
    t = threading.Thread(target=desk.node.run, daemon=True)
    t.start()
    _drain(desk, feeder, n_bars)
    time.sleep(1)


def eq_ref(db_path: str) -> None:
    """The never-restarted reference: one process, the full 360-bar tape."""
    raw = _shaped_tape(n=400)
    desk, session_factory = _eq_desk(db_path, seed=[])
    instrument = desk.instruments["t1"]
    bars = build_bars(raw, instrument, "4h")
    feeder = _kt_feed(desk, bars[:360])
    _eq_run(desk, feeder, 360)
    print("RESULT " + json.dumps(_eq_export(desk, feeder)), flush=True)
    try:
        desk.node.stop()
    except Exception:
        pass


def eq_p1(db_path: str) -> None:
    """Segment one of the restarted run: fresh DB, bars[:216]. The losses
    this segment banks are what the second process must reconstruct. The
    boundary is the machine's provably flat bar: entries at 24c, timeout
    closes at the latest at 24c+10, so no position is open at 216=9*24
    and nothing crosses the re-arm seam."""
    raw = _shaped_tape(n=400)
    desk, session_factory = _eq_desk(db_path, seed=[])
    instrument = desk.instruments["t1"]
    bars = build_bars(raw, instrument, "4h")
    feeder = _kt_feed(desk, bars[:216])
    _eq_run(desk, feeder, 216)
    print("RESULT " + json.dumps(_eq_export(desk, feeder)), flush=True)
    try:
        desk.node.stop()
    except Exception:
        pass


def eq_p2(db_path: str) -> None:
    """The restart: a NEW process against the same database. The boot-time
    snapshot is captured AFTER build (which reconstructs) and BEFORE any bar
    flows — the proof that reconstruction happened at boot, not eventually."""
    raw = _shaped_tape(n=400)
    candles = _candles_from_df(raw)
    desk, session_factory = _eq_desk(db_path, seed=candles[:216])
    boot = {
        "boot_realized": desk.states["t1"].realized_net,
        "boot_peak": desk.states["t1"].rails.peak_equity,
    }
    desk.rearm_open_positions()
    instrument = desk.instruments["t1"]
    bars = build_bars(raw, instrument, "4h")
    feeder = _kt_feed(desk, bars[216:360])
    _eq_run(desk, feeder, 144)
    print("RESULT " + json.dumps(_eq_export(desk, feeder, boot)), flush=True)
    try:
        desk.node.stop()
    except Exception:
        pass




if __name__ == "__main__":
    mode, db_path = sys.argv[1], sys.argv[2]
    if mode == "phase1":
        phase1(db_path)
    elif mode == "phase2":
        phase2(db_path, int(sys.argv[3]))
    elif mode == "parity":
        parity(db_path)
    elif mode == "kt_phase1":
        kt_phase1(db_path)
    elif mode == "kt_phase2":
        kt_phase2(db_path)
    elif mode == "kt_phase3":
        kt_phase3(db_path)
    elif mode == "eq_ref":
        eq_ref(db_path)
    elif mode == "eq_p1":
        eq_p1(db_path)
    elif mode == "eq_p2":
        eq_p2(db_path)
    else:
        raise SystemExit(f"unknown mode {mode}")
