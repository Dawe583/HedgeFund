"""M3 slice 4 — Layer-0 hard rails in the kernel harness.

Two levels, honestly separated:

1. RailBook unit tests — the state machine's exact arithmetic (risk_guard
   semantics, UTC-day latching, drawdown from peak), fast and deterministic.
2. Kernel integration tests — the wiring: settles feed the rails, tripped
   rails veto entries BEFORE sizing, every firing lands in the evidence
   tapes, and the external halts (manual kill-switch, halt sentinel) are
   fail-closed.

The losing machine: a falling tape plus a long-every-bar strategy with a
tight stop. Sizing makes every stop-out cost exactly leverage ×
risk_per_trade × equity by construction — leverage 5 is 10% of equity per
loss — so three stop-outs draw down ~27%, far past the 12% kill-switch, and
the losses are losses regardless of noise.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from trading.backtest.engine import BTConfig, Signal
from trading.features import build_features
from trading.kernel import run_kernel_backtest
from trading.rails import RailBook


def _falling(n=600, seed=7, freq="min", start="2025-03-10"):
    """A tape that only falls — every long with a tight stop is a guaranteed
    stop-out. OHLC-consistent, anchored mid-week so UTC-day tests control
    their windows."""
    rng = np.random.default_rng(seed)
    close = 40_000 - np.arange(n) * 25.0 + rng.normal(0, 3, n)
    open_ = np.concatenate([[close[0] + 25.0], close[:-1] + 25.0])
    high = np.maximum(open_, close) * 1.0005
    low = np.minimum(open_, close) * 0.9995
    vol = np.abs(rng.normal(1000, 100, n))
    idx = pd.date_range(start, periods=n, freq=freq, tz="UTC")
    return pd.DataFrame(
        {"open": open_, "high": high, "low": low, "close": close, "volume": vol},
        index=idx,
    )


class LongEveryBar:
    """Long signal on every bar from warmup on, tight stop, far target — the
    harness enters whenever flat, so on a falling tape this is a loss
    machine whose loss size the sizing arithmetic pins exactly."""

    def __init__(self, start=120, stop_atr=0.5):
        self._start = start
        self._stop = stop_atr

    def signal(self, i, df):
        if i >= self._start:
            return Signal(side="long", confidence=0.9, stop_atr=self._stop, tp_rr=10.0)
        return None


def _losing_run(cfg_overrides=None, n=600):
    df = build_features(_falling(n=n))
    kw = dict(
        fee_pct=0.0,
        slippage_bps=0.0,
        confidence_min=0.5,
        leverage=5.0,
        # caps far above the tape's entry notional — tight stops size large,
        # and the rails under test must be the ONLY thing that can veto
        max_symbol_exposure=500.0,
        max_gross_exposure=500.0,
        max_bars_in_trade=300,
    )
    kw.update(cfg_overrides or {})
    cfg = BTConfig(**kw)
    return run_kernel_backtest(df, LongEveryBar(), cfg, "1m")


# ------------------------------------------------------------------ RailBook


def test_cooldown_follows_risk_guard_semantics_exactly():
    """3 consecutive losses → 4h cooldown from the third close; wins reset;
    breakeven counts as a loss — risk_guard.py's arithmetic, in-run state."""
    rb = RailBook(1000.0, killswitch_dd_pct=0.12, daily_loss_pct=0.05)
    t0 = 1_700_000_000.0
    assert rb.entry_verdict(t0) is None
    rb.settle(-1.0, t0, 999.0)
    rb.settle(0.0, t0, 999.0)  # breakeven is a loss
    events = rb.settle(-1.0, t0, 998.0)
    assert len(events) == 1 and events[0]["decision"] == "cooldown_started"
    assert rb.cooldown_until == t0 + 4 * 3600
    assert rb.loss_streak == 0  # the streak zeroes when the cooldown arms
    v = rb.entry_verdict(t0 + 60)
    assert v is not None and v["rail"] == "loss_streak_cooldown"
    assert rb.entry_verdict(t0 + 4 * 3600 + 1) is None


def test_win_resets_the_streak():
    rb = RailBook(1000.0, killswitch_dd_pct=0.12, daily_loss_pct=0.05)
    t0 = 1_700_000_000.0
    rb.settle(-1.0, t0, 999.0)
    rb.settle(-1.0, t0, 998.0)
    rb.settle(+5.0, t0, 1003.0)
    assert rb.loss_streak == 0
    rb.settle(-1.0, t0, 1002.0)
    assert rb.loss_streak == 1  # one, not three


def test_kill_switch_trips_at_drawdown_from_peak_and_latches():
    rb = RailBook(1000.0, killswitch_dd_pct=0.12, daily_loss_pct=0.05)
    t0 = 1_700_000_000.0
    rb.settle(+200.0, t0, 1200.0)  # peak moves to 1200
    assert rb.peak_equity == 1200.0
    # 12% below the 1200 peak is 1056 — a drop to 1057 must NOT trip
    events = rb.settle(-143.0, t0, 1057.0)
    assert not any(e["rail"] == "kill_switch_drawdown" for e in events)
    events = rb.settle(-2.0, t0, 1055.0)
    trips = [e for e in events if e["rail"] == "kill_switch_drawdown"]
    assert len(trips) == 1 and trips[0]["decision"] == "tripped"
    assert trips[0]["inputs"]["peak_equity"] == pytest.approx(1200.0)
    v = rb.entry_verdict(t0 + 10)
    assert v["rail"] == "kill_switch_drawdown"
    # the latch is one-way: recovery does not reopen entries
    rb.settle(+500.0, t0, 1555.0)
    assert rb.entry_verdict(t0 + 20)["rail"] == "kill_switch_drawdown"


def test_migration_rebase_reset_clears_phantom_drawdown():
    """Incident regression (2026-12-10): splitting one book into three rebased
    equity to the paper start while the rails peak survived from the combined
    book — a structural phantom drawdown that latched every kill-switch
    desk-wide. The post-migration boot state: a fresh rail at the rebased
    equity, rearmed with the pre-split peak floor. The invariant: the operator
    reset must re-baseline the peak to the equity marked now, so the rebased
    book trades again."""
    t0 = 1_700_000_000.0
    rb = RailBook(7500.0, killswitch_dd_pct=0.12, daily_loss_pct=0.05)
    rb.rearm_kill_trip(peak_floor=15895.0)  # the pre-split peak rides back in
    assert rb.kill_tripped is True
    # phantom drawdown: 7500 vs peak 15895 is 52.8% — entries are vetoed even
    # though the rebased book never lost anything
    v = rb.entry_verdict(t0 + 10)
    assert v is not None and v["rail"] == "kill_switch_drawdown"
    # the operator reset re-baselines the peak to the marked equity —
    # after it the phantom is gone and the book trades again
    rb.release_trip()
    assert rb.peak_equity == pytest.approx(7500.0)
    assert rb.entry_verdict(t0 + 20) is None


def test_daily_loss_latches_for_the_utc_day_and_rolls():
    rb = RailBook(1000.0, killswitch_dd_pct=0.99, daily_loss_pct=0.05)
    day1 = 1_700_006_400.0  # 2023-11-14T13:20:00Z
    rb.settle(-60.0, day1, 940.0)  # 6% loss in the day
    assert rb.daily_breached is True
    assert rb.entry_verdict(day1 + 60)["rail"] == "daily_loss_limit"
    # later wins do not un-forfeit the day
    rb.settle(+100.0, day1 + 120, 1040.0)
    assert rb.entry_verdict(day1 + 130)["rail"] == "daily_loss_limit"
    # the next UTC day rolls the window — entries flow again
    day2 = day1 + 86400
    assert rb.entry_verdict(day2) is None
    assert rb.daily_breached is False
    assert rb.day_start_equity == 1040.0


def test_snapshot_reports_consumed_fractions():
    rb = RailBook(1000.0, killswitch_dd_pct=0.12, daily_loss_pct=0.05)
    t0 = 1_700_000_000.0
    rb.settle(-25.0, t0, 975.0)
    snap = rb.snapshot(t0)
    assert snap["daily_loss"] == pytest.approx(25.0)
    assert snap["daily_loss_limit"] == pytest.approx(50.0)
    assert snap["daily_loss_consumed"] == pytest.approx(0.5)
    assert snap["drawdown_pct"] == pytest.approx(0.025)
    assert snap["loss_streak"] == 1


# -------------------------------------------------------- kernel integration


def test_kill_switch_trips_in_kernel_and_vetoes_with_rail_events():
    """The wiring end to end: stop-outs feed realized_net, the drawdown
    trips the kill-switch, later signals are vetoed BEFORE sizing, the trip
    is a rail event with its inputs, and the vetoes carry the rail's name."""
    # daily loss off: the first stop-out already costs 10% of equity, which
    # breaches the 5% daily limit before the kill-switch can trip — correct
    # behavior, and exactly why this test isolates the kill-switch
    res = _losing_run({"daily_loss_pct": 0.99})
    assert len(res.trades) >= 1, "the losing machine must trade before it trips"
    assert all(t["pnl"] < 0 for t in res.trades), "a falling tape with tight stops only loses"

    events = res.metrics["rail_events"]
    trips = [e for e in events if e["rail"] == "kill_switch_drawdown" and e["decision"] == "tripped"]
    assert len(trips) == 1, f"exactly one trip, got {events}"
    inputs = trips[0]["inputs"]
    assert inputs["peak_equity"] > inputs["realized_net"]
    assert inputs["drawdown_pct"] >= inputs["killswitch_dd_pct"]

    vetoes = res.metrics["vetoes"]
    ks_vetoes = [v for v in vetoes if v.get("rail") == "kill_switch_drawdown"]
    assert len(ks_vetoes) >= 1, "entries after the trip must be vetoed, not silently skipped"
    for v in ks_vetoes:
        assert v["reason"] == "kill_switch_drawdown"
        assert "drawdown_pct" in v["inputs"]
    # the rail vetoed BEFORE sizing — no notional was ever computed for it
    assert "notional" not in ks_vetoes[0]


def test_daily_loss_limit_vetoes_entries_in_kernel():
    res = _losing_run({"killswitch_dd_pct": 0.99, "daily_loss_pct": 0.05})
    events = res.metrics["rail_events"]
    breaches = [e for e in events if e["rail"] == "daily_loss_limit" and e["decision"] == "breached"]
    assert len(breaches) >= 1
    inputs = breaches[0]["inputs"]
    assert inputs["loss"] >= inputs["limit"]
    vetoes = [v for v in res.metrics["vetoes"] if v.get("rail") == "daily_loss_limit"]
    assert len(vetoes) >= 1


def test_loss_streak_cooldown_blocks_and_expires_in_kernel():
    """1m bars, 4h cooldown = 240 bars: three quick losses arm the cooldown,
    entries stop, and after expiry the machine trades again — the timing is
    the rail's contract, measured on the tape's clock."""
    # leverage 0.5: 1% per stop-out — below the daily 5% for several losses,
    # and the kill-switch effectively off, so the cooldown is the only rail
    # that can fire
    res = _losing_run(
        {"killswitch_dd_pct": 0.99, "daily_loss_pct": 0.99, "leverage": 0.5},
        n=600,
    )
    events = res.metrics["rail_events"]
    starts = [e for e in events if e["rail"] == "loss_streak_cooldown" and e["decision"] == "cooldown_started"]
    assert len(starts) >= 1, f"cooldown never armed: trades={len(res.trades)} events={events[:4]}"
    first = starts[0]
    assert first["inputs"]["streak"] == 3
    assert first["inputs"]["cooldown_hours"] == 4.0

    cd_vetoes = [v for v in res.metrics["vetoes"] if v.get("rail") == "loss_streak_cooldown"]
    assert len(cd_vetoes) >= 1
    # cooldown timing on the tape clock: every veto sits inside one of the
    # armed windows, and entries flow again after expiry — proof the timing
    # is the contract, not a perpetual block. The machine re-arms cycles:
    # trade 3 losses, cool down 240 minutes, repeat.
    windows = [(s["ts"], s["ts"] + 4 * 3600) for s in starts]
    for v in cd_vetoes:
        assert any(a <= v["tape_ts"] < b for a, b in windows), (
            f"veto at {v['tape_ts']} is outside every cooldown window {windows[:3]}"
        )
    armed_ts = first["ts"]
    late_trades = [t for t in res.trades if pd.Timestamp(t["entry_time"]).timestamp() > armed_ts + 4 * 3600]
    assert late_trades, "the machine must trade again after the cooldown expires"

def test_kernel_kill_switch_reset_unlatches_in_process():
    """The operator reset takes effect WITHOUT a restart (paper.py:756's
    discipline, extended to the desk kernel): once the persisted latch
    clears, the running rail releases at entry cadence, re-baselines its
    risk budget, and entries flow again — until the losses re-earn the
    trip, which is the rail working, not the reset failing."""
    consults = {"n": 0, "reset_seen": False}

    def latch():
        """Simulates the persisted per-bot latch: tripped while the operator
        has not reset (the trip's own persist writes True), False exactly
        once for the reset read, then True again — the re-trip's persist
        overwriting the stale clear, as the desk's hook does in production."""
        consults["n"] += 1
        if consults["n"] == 5 and not consults["reset_seen"]:
            consults["reset_seen"] = True
            return False  # the operator's reset, read at entry cadence
        return True

    df = build_features(_falling(n=400))
    kw = dict(
        fee_pct=0.0, slippage_bps=0.0, confidence_min=0.5, leverage=5.0,
        max_symbol_exposure=500.0, max_gross_exposure=500.0, max_bars_in_trade=300,
        daily_loss_pct=0.99,
    )
    res3 = run_kernel_backtest(df, LongEveryBar(), BTConfig(**kw), "1m", kill_latch_check=latch)
    assert consults["n"] >= 5, "the tripped rail must consult the persisted latch at entry cadence"
    cleared = [
        e for e in res3.metrics["rail_events"]
        if e["rail"] == "kill_switch_drawdown" and e["decision"] == "cleared"
    ]
    assert len(cleared) >= 1, f"the reset never released the rail: {res3.metrics['rail_events']}"
    clear_ts = cleared[0]["ts"]
    ks_vetoes = [v for v in res3.metrics["vetoes"] if v.get("rail") == "kill_switch_drawdown"]
    assert ks_vetoes and ks_vetoes[0]["tape_ts"] < clear_ts, "entries must be vetoed BEFORE the reset lands"
    # the causal chain, clock-free: the machine holds at most one position at
    # a time, so at most ONE trade can close before the first trip — and
    # every entry between trip and clear is vetoed (asserted above). A
    # second trade existing at all is therefore proof an entry flowed
    # AFTER the reset. (Fill stamps and rail-event stamps live one bar apart
    # — opens vs closes — so the sequence, not a timestamp comparison, is
    # the honest evidence.) Fill stamps misleading is exactly why.
    assert len(res3.trades) >= 2, "entries must flow after the reset — a reset that cannot reset is a lie"
    # and the release was a fresh budget, not a rail removal: the machine's
    # continued losses must RE-TRIP the kill-switch after the clear, from
    # the re-baselined peak
    trips = [e for e in res3.metrics["rail_events"] if e["rail"] == "kill_switch_drawdown" and e["decision"] == "tripped"]
    assert len(trips) >= 2, "the re-baselined rail must re-earn its trip when the losses continue"
    assert trips[0]["ts"] < clear_ts < trips[-1]["ts"]



def test_manual_killswitch_fail_closed():
    """Tripped manual kill-switch: zero trades, every entry vetoed. And a
    check that ERRORS reads as tripped — a rail that cannot see its state
    says no."""
    df = build_features(_falling(n=200))
    cfg = BTConfig(fee_pct=0.0, slippage_bps=0.0, confidence_min=0.5, leverage=5.0,
                   max_symbol_exposure=500.0, max_gross_exposure=500.0)

    tripped = run_kernel_backtest(df.copy(), LongEveryBar(), cfg, "1m", manual_halt_check=lambda: True)
    assert tripped.trades == []
    vetoes = [v for v in tripped.metrics["vetoes"] if v.get("rail") == "manual_killswitch"]
    assert len(vetoes) >= 1

    def broken():
        raise RuntimeError("database unreachable")

    failed = run_kernel_backtest(df.copy(), LongEveryBar(), cfg, "1m", manual_halt_check=broken)
    assert failed.trades == [], "a kill-switch check that errors must fail CLOSED"
    fvetoes = [v for v in failed.metrics["vetoes"] if v.get("rail") == "manual_killswitch"]
    assert len(fvetoes) >= 1
    assert "check_error" in fvetoes[0]["inputs"]


def test_halt_sentinel_blocks_entries(tmp_path):
    sentinel = tmp_path / "HALT"
    df = build_features(_falling(n=200))
    cfg = BTConfig(fee_pct=0.0, slippage_bps=0.0, confidence_min=0.5, leverage=5.0,
                   max_symbol_exposure=500.0, max_gross_exposure=500.0)

    clear = run_kernel_backtest(df.copy(), LongEveryBar(), cfg, "1m", halt_sentinel_path=str(sentinel))
    assert len(clear.trades) >= 1, "no sentinel file — entries flow"

    sentinel.write_text("anything, even corrupt: \x00\x01")
    halted = run_kernel_backtest(df.copy(), LongEveryBar(), cfg, "1m", halt_sentinel_path=str(sentinel))
    assert halted.trades == []
    vetoes = [v for v in halted.metrics["vetoes"] if v.get("rail") == "halt_sentinel"]
    assert len(vetoes) >= 1


# ------------------------------------------------------- desk persistence


@pytest.fixture()
def session_factory(tmp_path):
    from trading.models import init_schema, make_engine, make_session_factory

    engine = make_engine(f"sqlite:///{tmp_path}/rails.db")
    init_schema(engine)
    return make_session_factory(engine)


def test_desk_veto_hook_writes_risk_events_row(session_factory):
    """The DB seam: a veto leaving the harness becomes a risk_events row with
    the rail name and every input — the row IS the explanation."""
    import json

    import sqlalchemy as sa

    from trading.desk.node import DeskNode, DeskSpec
    from trading.models import RiskEvent

    desk = DeskNode(specs=[], session_factory=session_factory, seed_history=lambda s, t: [])
    spec = DeskSpec(bot="scalp-v1", symbol="BTCUSDT", timeframe="4h", strategy_cls=object)
    hook = desk._make_veto_hook(spec)
    hook(
        {
            "rail": "kill_switch_drawdown",
            "reason": "kill_switch_drawdown",
            "instrument": "BTCUSDT-PERP.BINANCE",
            "side": "long",
            "signal_bar": 150,
            "tape_ts": 1_700_000_000.0,
            "inputs": {"peak_equity": 1000.0, "realized_net": 870.0, "drawdown_pct": 0.13},
        }
    )
    session = session_factory()
    try:
        rows = list(session.execute(sa.select(RiskEvent)).scalars())
    finally:
        session.close()
    assert len(rows) == 1
    row = rows[0]
    assert row.bot == "scalp-v1"
    assert row.rail == "kill_switch_drawdown"
    assert row.decision == "veto"
    inputs = json.loads(row.inputs_json)
    assert inputs["peak_equity"] == 1000.0
    assert inputs["signal_bar"] == 150
    assert row.tape_ts == 1_700_000_000.0


def test_desk_rail_hook_writes_non_veto_events(session_factory):
    import json

    import sqlalchemy as sa

    from trading.desk.node import DeskNode, DeskSpec
    from trading.models import RiskEvent

    desk = DeskNode(specs=[], session_factory=session_factory, seed_history=lambda s, t: [])
    spec = DeskSpec(bot="scalp-v1", symbol="BTCUSDT", timeframe="4h", strategy_cls=object)
    hook = desk._make_rail_hook(spec)
    hook({"rail": "loss_streak_cooldown", "decision": "cooldown_started",
          "inputs": {"streak": 3}, "ts": 1_700_000_000.0})
    session = session_factory()
    try:
        rows = list(session.execute(sa.select(RiskEvent)).scalars())
    finally:
        session.close()
    assert len(rows) == 1
    assert rows[0].decision == "cooldown_started"
    assert json.loads(rows[0].inputs_json)["streak"] == 3


def test_desk_boots_empty_roster(session_factory):
    """The honest M3 end state: an empty roster is a first-class boot, not a
    crash — zero strategies, a ledger that exists, nothing traded, nothing
    rearmed."""
    from trading.desk.node import DeskNode

    desk = DeskNode(specs=[], session_factory=session_factory, seed_history=lambda s, t: [])
    desk.build()
    assert desk.states == {}
    assert desk._realized_total() == desk.initial_equity
    desk.rearm_open_positions()  # no-op, must not raise
    try:
        desk.node.stop()
    except Exception:
        pass
    # the desk was never run — no loop, no timers: stop suffices, nothing to drain.
    # (dispose() races a never-started kernel; the zombie-kernel hazard of
    # test_desk._stop_node applies only to nodes that ran)

def test_desk_rail_hook_persists_kill_trip(session_factory):
    """Defect 2's write half (negative-control verdict 2026-11-28): the
    kill-switch trip must land in the kv store at the instant it fires —
    the latch per bot, the evidence beside it, and NOTHING for the other
    rails (daily loss and cooldowns are time-windowed; only the one-way
    kill latch must survive the process)."""
    import sqlalchemy as sa

    from trading.desk.node import DeskNode, DeskSpec
    from trading.models import RiskEvent, get_state

    desk = DeskNode(specs=[], session_factory=session_factory, seed_history=lambda s, t: [])
    spec = DeskSpec(bot="randomctl-v1", symbol="BTCUSDT", timeframe="1h", strategy_cls=object)
    hook = desk._make_rail_hook(spec)
    inputs = {
        "peak_equity": 1057.26, "equity_marked": 926.34, "realized_net": 926.34,
        "unrealized": 0.0, "drawdown_pct": 0.1238, "killswitch_dd_pct": 0.12,
        "flattened": False, "flatten_loss": 0.0,
    }
    hook({"rail": "kill_switch_drawdown", "decision": "tripped", "inputs": inputs, "ts": 1_700_000_000.0})
    session = session_factory()
    try:
        assert get_state(session, "kill_tripped/randomctl-v1") is True
        meta = get_state(session, "kill_trip_meta/randomctl-v1")
        assert meta is not None, "the trip evidence must persist beside the latch"
        assert meta["peak_equity"] == 1057.26
        assert meta["drawdown_pct"] == 0.1238
        # the risk_events row still lands — the tape and the latch are both written
        rows = list(session.execute(sa.select(RiskEvent)).scalars())
        assert len(rows) == 1 and rows[0].decision == "tripped"
        # other bots are untouched — the latch is per bot, never desk-wide
        assert get_state(session, "kill_tripped/scalp-v1") is None
    finally:
        session.close()

    # a non-kill rail firing must not write any latch
    hook({"rail": "daily_loss_limit", "decision": "breached", "inputs": {}, "ts": 1_700_000_100.0})
    hook({"rail": "loss_streak_cooldown", "decision": "cooldown_started", "inputs": {}, "ts": 1_700_000_200.0})
    session = session_factory()
    try:
        assert get_state(session, "daily_loss_limit/randomctl-v1") is None
        assert get_state(session, "loss_streak_cooldown/randomctl-v1") is None
    finally:
        session.close()


class _NoSignal:
    def signal(self, i, df):
        return None


def test_desk_boot_rearms_persisted_kill_trip(session_factory):
    """Defect 2's read half — the restart regression: a desk booting against
    a database whose kv store holds the trip latch must come up KILLED, with
    entries vetoed by the kill-switch rail. A fresh boot against a clean
    database stays armed — the latch is the restart's memory, never a
    default."""
    from trading.backtest.engine import BTConfig
    from trading.desk.node import DeskNode, DeskSpec
    from trading.models import set_state

    spec = DeskSpec(bot="t1", symbol="BTCUSDT", timeframe="4h", strategy_cls=_NoSignal, bt_config=BTConfig())

    session = session_factory()
    try:
        set_state(session, "kill_tripped/t1", True)
        set_state(session, "kill_trip_meta/t1", {"peak_equity": 1057.26, "drawdown_pct": 0.1238})
    finally:
        session.close()

    desk = DeskNode(specs=[spec], session_factory=session_factory, seed_history=lambda s, t: [])
    desk.build()
    try:
        rails = desk.states["t1"].rails
        assert rails is not None and rails.kill_tripped is True, (
            "the restarted desk forgot the kill — restarting the process must not be a risk reset"
        )
        assert rails.peak_equity == pytest.approx(1057.26), "the veto arithmetic must explain itself with the trip's own peak"
        verdict = rails.entry_verdict(1_700_000_000.0)
        assert verdict is not None and verdict["rail"] == "kill_switch_drawdown"
    finally:
        try:
            desk.node.stop()
        except Exception:
            pass


def test_desk_boot_without_latch_starts_armed(session_factory):
    from trading.backtest.engine import BTConfig
    from trading.desk.node import DeskNode, DeskSpec

    spec = DeskSpec(bot="t1", symbol="BTCUSDT", timeframe="4h", strategy_cls=_NoSignal, bt_config=BTConfig())
    desk = DeskNode(specs=[spec], session_factory=session_factory, seed_history=lambda s, t: [])
    desk.build()
    try:
        assert desk.states["t1"].rails.kill_tripped is False
    finally:
        try:
            desk.node.stop()
        except Exception:
            pass

def _write_kernel_trade(session, bot, pnl, **kw):
    """One ledger row exactly as the desk's position_closed writes it —
    gate_source 'kernel' is what reconstruction keys on."""
    import datetime as dt

    from trading.models import Trade

    session.add(
        Trade(
            bot=bot,
            symbol=kw.get("symbol", "BTCUSDT"),
            side=kw.get("side", "long"),
            qty=kw.get("qty", 0.01),
            entry_price=kw.get("entry_price", 40000.0),
            exit_price=kw.get("exit_price", 39000.0),
            entry_time=kw.get("entry_time", dt.datetime(2025, 3, 10, tzinfo=dt.UTC)),
            exit_time=kw.get("exit_time", dt.datetime(2025, 3, 11, tzinfo=dt.UTC)),
            pnl=pnl,
            fees=kw.get("fees", 0.0),
            confidence=kw.get("confidence", 0.9),
            mode="paper",
            gate_source=kw.get("gate_source", "kernel"),
        )
    )
    session.commit()


def _boot_test_desk(session_factory):
    from trading.backtest.engine import BTConfig
    from trading.desk.node import DeskNode, DeskSpec

    spec = DeskSpec(bot="t1", symbol="BTCUSDT", timeframe="4h", strategy_cls=_NoSignal, bt_config=BTConfig())
    desk = DeskNode(specs=[spec], session_factory=session_factory, seed_history=lambda s, t: [])
    desk.build()
    return desk


def _stop_quietly(desk):
    try:
        desk.node.stop()
    except Exception:
        pass


def test_desk_boot_reconstructs_realized_net_from_ledger(session_factory):
    """The ledger is the record: a boot against a database holding this
    bot's closed kernel trades resumes sizing and rail arithmetic from
    initial + Σ pnl — never from the starting bankroll. Summed in row order
    so the reconstruction is the exact sequence the never-restarted run
    incremented."""
    session = session_factory()
    try:
        _write_kernel_trade(session, "t1", -50.0)
        _write_kernel_trade(session, "t1", +120.0)
        _write_kernel_trade(session, "t1", -20.0)
        # legacy rows and other bots must NOT enter this bot's reconstruction
        _write_kernel_trade(session, "scalp", +999.0)
        _write_kernel_trade(session, "t1", +555.0, gate_source="legacy")
    finally:
        session.close()

    desk = _boot_test_desk(session_factory)
    try:
        state = desk.states["t1"]
        initial = desk.initial_equity
        assert state.realized_net == pytest.approx(initial - 50.0 + 120.0 - 20.0, rel=1e-12), (
            "realized_net must reconstruct from this bot's kernel trades only"
        )
    finally:
        _stop_quietly(desk)


def test_desk_boot_peak_floor_covers_realized_maximum_and_highwater(session_factory):
    """The rail peak must never resume below what the ledger proves: the
    realized maximum is the deterministic floor (here the +120 trade peaked
    realized equity above the final value), and the persisted high-water —
    the marked curve's memory, including unrealized highs no trade row can
    carry — raises it further."""
    from trading.models import set_state

    session = session_factory()
    try:
        _write_kernel_trade(session, "t1", +200.0)   # realized peak initial+200
        _write_kernel_trade(session, "t1", -150.0)   # final realized initial+50
        set_state(session, "rail_peak/t1", 1400.0)
    finally:
        session.close()

    desk = _boot_test_desk(session_factory)
    try:
        rails = desk.states["t1"].rails
        assert rails.peak_equity == pytest.approx(1400.0), "the persisted high-water wins over the realized floor"
    finally:
        _stop_quietly(desk)

def test_desk_boot_peak_floor_is_realized_maximum_without_highwater(session_factory):
    """Without a persisted high-water the boot floor degrades honestly to
    what the ledger alone proves: the realized MAXIMUM — never the final
    realized value, never the initial bankroll."""
    session = session_factory()
    try:
        _write_kernel_trade(session, "t1", +200.0)
        _write_kernel_trade(session, "t1", -150.0)
    finally:
        session.close()

    desk = _boot_test_desk(session_factory)
    try:
        rails = desk.states["t1"].rails
        initial = desk.initial_equity
        assert rails.peak_equity == pytest.approx(initial + 200.0), (
            "the floor is the realized MAXIMUM the trades prove, not the final realized value"
        )
        assert desk.states["t1"].realized_net == pytest.approx(initial + 50.0)
    finally:
        _stop_quietly(desk)

def _write_cleared_reset(session, bot, tape_ts, peak_equity=926.34):
    """The kernel-observed operator release, as the release path writes it:
    a kill_switch_drawdown / cleared row whose inputs carry the re-baselined
    peak and whose tape_ts is the watermark the reconstruction keys on."""
    import json as _json

    from trading.models import RiskEvent

    session.add(
        RiskEvent(
            bot=bot,
            symbol="BTCUSDT",
            rail="kill_switch_drawdown",
            decision="cleared",
            inputs_json=_json.dumps({"peak_equity": peak_equity, "killswitch_dd_pct": 0.12,
                                     "source": "persisted latch cleared — operator reset (risk.reset_kill_state)"}),
            tape_ts=float(tape_ts),
        )
    )
    session.commit()


def test_desk_boot_peak_floor_survives_operator_reset(session_factory):
    """Defect D2's regression (soak window 1, 2026-11-29): the operator
    reset re-baselines the peak to the forgiven equity, and a restart must
    NOT re-raise it to the pre-reset realized maximum. The floor is the
    realized curve since the reset — seeded at the watermark's own value,
    so a reset with no later trades floors exactly at the forgiveness."""
    import datetime as dt

    wmk = dt.datetime(2025, 3, 12, 12, 0, tzinfo=dt.UTC)
    session = session_factory()
    try:
        _write_kernel_trade(session, "t1", +200.0, exit_time=dt.datetime(2025, 3, 11, tzinfo=dt.UTC))
        _write_kernel_trade(session, "t1", -150.0, exit_time=dt.datetime(2025, 3, 12, 6, 0, tzinfo=dt.UTC))
        _write_cleared_reset(session, "t1", tape_ts=wmk.timestamp())
    finally:
        session.close()

    desk = _boot_test_desk(session_factory)
    try:
        rails = desk.states["t1"].rails
        initial = desk.initial_equity
        assert rails.peak_equity == pytest.approx(initial + 50.0), (
            "no trade closed after the reset: the floor is the curve's value at the watermark "
            "(the forgiven baseline), never the pre-reset maximum"
        )
        assert rails.last_marked == pytest.approx(initial + 50.0), (
            "last_marked resumes as realized equity — settle semantics until the first mark"
        )
    finally:
        _stop_quietly(desk)


def test_desk_boot_peak_floor_walks_post_reset_trades(session_factory):
    """Trades closed after the reset extend the floor normally: the curve
    since the watermark is the post-reset truth, and its maximum floors the
    peak — the reset forgives the past, never the future."""
    import datetime as dt

    wmk = dt.datetime(2025, 3, 12, 12, 0, tzinfo=dt.UTC)
    session = session_factory()
    try:
        _write_kernel_trade(session, "t1", +200.0, exit_time=dt.datetime(2025, 3, 11, tzinfo=dt.UTC))
        _write_kernel_trade(session, "t1", -150.0, exit_time=dt.datetime(2025, 3, 12, 6, 0, tzinfo=dt.UTC))
        _write_cleared_reset(session, "t1", tape_ts=wmk.timestamp())
        _write_kernel_trade(session, "t1", +80.0, exit_time=dt.datetime(2025, 3, 13, tzinfo=dt.UTC))
    finally:
        session.close()

    desk = _boot_test_desk(session_factory)
    try:
        rails = desk.states["t1"].rails
        initial = desk.initial_equity
        assert rails.peak_equity == pytest.approx(initial + 50.0 + 80.0), (
            "the post-reset trade's close IS the new floor — pre-reset peaks stay forgiven"
        )
    finally:
        _stop_quietly(desk)


def test_desk_boot_stale_highwater_does_not_unreset(session_factory):
    """The desk-stopped reset path: the kernel never observed the release,
    so the kv high-water still carries the PRE-RESET peak. A bare-float row
    is untimestamped, and an untimestamped high-water must not cross a reset
    — otherwise the operator's un-kill silently un-does itself at boot."""
    import datetime as dt

    from trading.models import set_state

    wmk = dt.datetime(2025, 3, 12, 12, 0, tzinfo=dt.UTC)
    session = session_factory()
    try:
        _write_kernel_trade(session, "t1", +200.0, exit_time=dt.datetime(2025, 3, 11, tzinfo=dt.UTC))
        _write_kernel_trade(session, "t1", -150.0, exit_time=dt.datetime(2025, 3, 12, 6, 0, tzinfo=dt.UTC))
        _write_cleared_reset(session, "t1", tape_ts=wmk.timestamp())
        # the stale pre-reset high-water, in the pre-timestamping float shape
        set_state(session, "rail_peak/t1", 1400.0)
    finally:
        session.close()

    desk = _boot_test_desk(session_factory)
    try:
        rails = desk.states["t1"].rails
        initial = desk.initial_equity
        assert rails.peak_equity == pytest.approx(initial + 50.0), (
            "the stale high-water is pre-reset truth — trusting it would un-reset the operator"
        )
    finally:
        _stop_quietly(desk)


def test_desk_boot_fresh_highwater_wins_across_reset(session_factory):
    """A high-water written AFTER the reset is the marked curve's live
    memory and wins normally — the freshness test is a wall-clock compare,
    never a blanket distrust."""
    import datetime as dt

    from trading.models import set_state

    wmk = dt.datetime(2025, 3, 12, 12, 0, tzinfo=dt.UTC)
    session = session_factory()
    try:
        _write_kernel_trade(session, "t1", +200.0, exit_time=dt.datetime(2025, 3, 11, tzinfo=dt.UTC))
        _write_kernel_trade(session, "t1", -150.0, exit_time=dt.datetime(2025, 3, 12, 6, 0, tzinfo=dt.UTC))
        _write_cleared_reset(session, "t1", tape_ts=wmk.timestamp())
        # fresh dict row: written now — after the reset's wall time by construction
        set_state(session, "rail_peak/t1", {"peak": 1400.0, "wall_iso": dt.datetime.now(dt.UTC).isoformat()})
    finally:
        session.close()

    desk = _boot_test_desk(session_factory)
    try:
        rails = desk.states["t1"].rails
        assert rails.peak_equity == pytest.approx(1400.0), (
            "a post-reset high-water is the live marked curve — it floors the peak as before"
        )
    finally:
        _stop_quietly(desk)


def test_desk_boot_day_baseline_reconstructs_from_midnight(session_factory):
    """Defect D1's regression (soak window 1, 2026-11-29): the UTC-day
    baseline is the realized curve's value AT MIDNIGHT — never the starting
    bankroll, never today's end state. Without this the boot-time snapshot
    rolls the day against the wrong baseline and the daily-loss rail
    vetoes against money the day never had."""
    import datetime as dt

    today_midnight = dt.datetime.now(dt.UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    session = session_factory()
    try:
        _write_kernel_trade(session, "t1", -80.0, exit_time=today_midnight - dt.timedelta(hours=2))
        _write_kernel_trade(session, "t1", +20.0, exit_time=today_midnight - dt.timedelta(hours=1))
        _write_kernel_trade(session, "t1", -10.0, exit_time=today_midnight + dt.timedelta(hours=1))
    finally:
        session.close()

    desk = _boot_test_desk(session_factory)
    try:
        rails = desk.states["t1"].rails
        initial = desk.initial_equity
        assert rails._day == today_midnight.strftime("%Y-%m-%d")
        assert rails.day_start_equity == pytest.approx(initial - 80.0 + 20.0), (
            "the baseline is the last close before midnight — the first live observation "
            "must not re-anchor it to the boot instant"
        )
        assert not rails.daily_breached, "a 10/940 loss is inside the 5% rail — no breach"
    finally:
        _stop_quietly(desk)


def test_desk_boot_daily_breach_reconstructs_from_todays_closes(session_factory):
    """The latched breach survives restart when today's closed-trade curve
    already broke the rail — restart is not a risk reset for the daily rail
    either. Close-to-close reconstruction only: a 6% loss against a 5%
    limit must come up latched."""
    import datetime as dt

    today_midnight = dt.datetime.now(dt.UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    session = session_factory()
    try:
        _write_kernel_trade(session, "t1", +20.0, exit_time=today_midnight - dt.timedelta(hours=1))
        # two closes today: 1020 → 990 → 960 — the second breaks 5% of 1020
        _write_kernel_trade(session, "t1", -30.0, exit_time=today_midnight + dt.timedelta(hours=1))
        _write_kernel_trade(session, "t1", -30.0, exit_time=today_midnight + dt.timedelta(hours=2))
    finally:
        session.close()

    desk = _boot_test_desk(session_factory)
    try:
        rails = desk.states["t1"].rails
        assert rails.daily_breached is True, (
            "today's closes already lost 60 of the 1020 baseline — the breach is ledger truth, "
            "and a boot that forgets it is a risk reset"
        )
        verdict = rails.entry_verdict(today_midnight.timestamp() + 3 * 3600)
        assert verdict is not None and verdict["rail"] == "daily_loss_limit"
    finally:
        _stop_quietly(desk)


def test_reset_act_record_written_for_slashed_latches(session_factory):
    """The desk-stopped watermark: reset_kill_state records the act per
    cleared latch — kill_reset/<bot> with the wall time — because a desk
    that was stopped at reset time never produces the kernel-observed
    cleared risk event, and without this record that path has no watermark
    at all."""
    from trading.models import get_state, set_state
    from trading.risk import reset_kill_state

    session = session_factory()
    try:
        set_state(session, "kill_tripped/t1", True)
        set_state(session, "kill_tripped", True)  # the legacy global latch
    finally:
        session.close()

    reset_kill_state(session_factory, note="test reset")

    session = session_factory()
    try:
        act = get_state(session, "kill_reset/t1")
        assert isinstance(act, dict) and act.get("reset_wall_iso"), (
            "the per-bot reset act must exist — it is the desk-stopped boot's only watermark"
        )
        assert act.get("note") == "test reset"
        # the legacy global latch is no bot — no bot-keyed act may exist for it
        assert get_state(session, "kill_reset") is None
    finally:
        session.close()


# ------------------------------------------------------------ api endpoint


@pytest.mark.parametrize("schema", ["empty", "no-status", "no-risk-events", "migrated"])
@pytest.mark.parametrize("halted", [False, True])
def test_rails_endpoint_empty_is_honest(tmp_path, monkeypatch, schema, halted):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from sqlalchemy import inspect

    from app.routers import trading
    from trading.config import Settings
    from trading.models import BotStatus, RiskEvent, init_schema

    settings = Settings(database_url=f"sqlite:///{tmp_path}/t.db", data_dir=str(tmp_path))
    monkeypatch.setattr(trading, "get_settings", lambda: settings)
    monkeypatch.setenv("TRADING_ENGINE_TOKEN", "test-write-token")
    if halted:
        (tmp_path / "HALT").touch()

    app = FastAPI()
    app.include_router(trading.router)
    trading._session_factory.cache_clear()
    engine = trading._session_factory().kw["bind"]
    try:
        if schema != "empty":
            init_schema(engine)
        if schema == "no-status":
            BotStatus.__table__.drop(engine)
        elif schema == "no-risk-events":
            RiskEvent.__table__.drop(engine)
        original_tables = set(inspect(engine).get_table_names())
        if schema == "empty":
            assert not original_tables
        with TestClient(app) as c:
            res = c.get("/api/trading/status")
            assert res.status_code == 200
            assert res.json()["strategies_registered"] == 0
            res = c.get("/api/trading/rails")
            if schema != "migrated":
                refusal = c.post(
                    "/api/trading/kill-switch", json={"enabled": True},
                    headers={"Authorization": "Bearer test-write-token"},
                )
                assert refusal.status_code == 503
        assert res.status_code == 200
        body = res.json()
        assert body["bots"] == []
        assert body["recent_events"] == []
        assert body["vetoes_today"] == []
        assert body["manual_killswitch"] is False
        assert body["manual_killswitch_available"] is (schema == "migrated")
        assert body["halt_sentinel"] is halted
        assert set(inspect(engine).get_table_names()) == original_tables
    finally:
        trading._session_factory.cache_clear()
        engine.dispose()


def test_rails_endpoint_reads_snapshots_and_events(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.routers.trading import get_trading_db, router
    from trading.models import RiskEvent, init_schema, make_engine, make_session_factory, set_state

    engine = make_engine(f"sqlite:///{tmp_path}/t.db")
    init_schema(engine)
    sf = make_session_factory(engine)
    with sf() as session:
        set_state(session, "rails/scalp-v1", {
            "written_at": "2026-11-26T10:00:00+00:00",
            "equity": 950.0, "peak_equity": 1000.0, "drawdown_pct": 0.05,
            "killswitch_dd_pct": 0.12, "kill_tripped": False,
            "daily_loss": 20.0, "daily_loss_limit": 50.0, "daily_loss_consumed": 0.4,
            "daily_breached": False, "loss_streak": 2, "max_losses": 3,
            "cooldown_remaining_s": 0.0, "vetoes_total": 1,
            "exposure": {"instrument_notional": 100.0, "gross_notional": 100.0,
                         "symbol_cap": 5.0, "gross_cap": 8.0},
        })
        session.add(RiskEvent(bot="scalp-v1", symbol="BTCUSDT", rail="daily_loss_limit",
                              decision="veto", inputs_json='{"loss": 20.0}', tape_ts=1.0))
        session.commit()

    def override():
        db = sf()
        try:
            yield db
        finally:
            db.close()

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_trading_db] = override
    c = TestClient(app)
    res = c.get("/api/trading/rails")
    assert res.status_code == 200
    body = res.json()
    assert len(body["bots"]) == 1
    bot = body["bots"][0]
    assert bot["bot"] == "scalp-v1"
    assert bot["drawdown_pct"] == 0.05
    assert bot["daily_loss_consumed"] == 0.4
    assert bot["loss_streak"] == 2
    assert bot["exposure"]["gross_cap"] == 8.0
    assert len(body["recent_events"]) == 1
    assert body["recent_events"][0]["rail"] == "daily_loss_limit"
    assert body["recent_events"][0]["inputs"]["loss"] == 20.0
    app.dependency_overrides.clear()
    engine.dispose()
