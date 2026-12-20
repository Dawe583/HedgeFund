"""P0 rearm/order-failure detection in the kernel harness.

Three failures were silent before this tape existed, and each one is a
position the harness believes in that the venue does not have:

1.  **A rejected or denied rearm entry.** `rearm()` defers its market order
    to the first bar close, so the rejection arrives AFTER `_pending_rearm`
    was cleared and `_open_pos` was installed as pending. Nothing read the
    event: the phantom pending position blocked every entry forever
    ("in_position", never a veto, never a trade) while the desk's ledger
    still showed a position. Restart repair that silently disables the bot
    is worse than a crash — a crash is visible.
2.  **A rejected or denied protective leg.** The stop/take-profit pair is
    submitted after the fill; if the venue refuses either one the position
    runs with no protective order at that level while the harness records a
    "protected" position. The `reduce_only` rejection is the measured real
    case (probe 2026-12-12: `REDUCE_ONLY MARKET BUY order would have
    increased position` — the venue position is flat or already closed).
3.  **A missing instrument at rearm.** `rearm()` runs at boot, before the
    venue's instrument provider has answered; the old code reached
    `instrument.make_qty(...)` on `None` and raised inside `on_bar`, killing
    the strategy's bar handler mid-bar with no evidence at all.

The contract every test here pins: fail closed (no phantom position, no new
exposure on top of an unknown one), one risk_events firing on the existing
`rail_events` tape plus a visible error line, NO automatic retry, and no
trading economics invented — an abandoned rearm produces no trade, and a
rejected protective leg produces no replacement order.

The venue boundary is stubbed, not simulated: the instrument cache, the
order factory and submission are the three seams a real venue owns, and the
rejection is injected exactly where a real venue reports it (a nautilus
`OrderRejected`/`OrderDenied` event). Everything else is the production
strategy class from `trading.kernel`.
"""

from types import SimpleNamespace

import pandas as pd
import pytest
from nautilus_trader.common.component import TestClock
from nautilus_trader.common.factories import OrderFactory
from nautilus_trader.config import StrategyConfig
from nautilus_trader.core.uuid import UUID4
from nautilus_trader.model.events import OrderDenied, OrderRejected
from nautilus_trader.model.identifiers import AccountId, ClientOrderId, StrategyId, TraderId

import trading.kernel as kernel
from trading.backtest.engine import BTConfig, Signal
from trading.kernel import HarnessRunState, StaticFrame, build_bars, make_sim_instrument

TRADER_ID = TraderId("KERNEL-BT-001")
STRATEGY_ID = StrategyId("Harness-001")
INSTRUMENT = make_sim_instrument("BTCUSDT")


class _EmitLong:
    """One long emission per bar — enough to prove the entry gate refused
    it, nothing about the signal's merits."""

    def signal(self, i, df):
        return Signal(side="long", confidence=0.9, stop_atr=2.0, tp_rr=1.5)


class _HarnessConfig(StrategyConfig, frozen=True):
    """The production config shape from `run_kernel_backtest` — duplicated
    here on purpose: a field that moves must break these tests loudly."""

    instrument_id: str
    bar_spec: str
    harness_state: object
    frame_source: object
    pure_strategy: object
    bt_config: object


class _Venue:
    """The venue's three seams, stubbed: the instrument cache (a boot can run
    before the provider answers), the order factory (the trader owns it), and
    submission (there is no venue here — the rejection is injected, exactly
    where a real one arrives)."""

    def __init__(self, instrument):
        self.instrument = instrument
        self.holds_instrument = True
        self.submitted = []
        self.cache = SimpleNamespace(
            instrument=lambda instrument_id: self.instrument if self.holds_instrument else None
        )
        self.order_factory = OrderFactory(TRADER_ID, STRATEGY_ID, TestClock())


def _frame(n=6):
    idx = pd.date_range("2025-01-01", periods=n, freq="4h", tz="UTC")
    return pd.DataFrame(
        {
            "open": [100.0] * n,
            "high": [101.0] * n,
            "low": [99.0] * n,
            "close": [100.0] * n,
            "volume": [10.0] * n,
            "atr_pct": [0.01] * n,
        },
        index=idx,
    )


def _harness():
    """The production strategy class on a stubbed venue, plus the bar tape it
    would receive."""
    instrument = INSTRUMENT
    frame = _frame()
    venue = _Venue(instrument)
    state = HarnessRunState(100_000.0)
    base = kernel._strategy_class()

    class Harness(base):
        @property
        def cache(self):
            return venue.cache

        @property
        def order_factory(self):
            return venue.order_factory

        def submit_order(self, order, position_id=None, client_id=None):
            venue.submitted.append(order)

    strat = Harness(
        _HarnessConfig(
            strategy_id=str(STRATEGY_ID),
            instrument_id=str(instrument.id),
            bar_spec=kernel.TIMEFRAME_BAR_SPEC["4h"],
            harness_state=state,
            frame_source=StaticFrame(frame),
            pure_strategy=_EmitLong(),
            bt_config=BTConfig(confidence_min=0.5),
        )
    )
    return strat, state, venue, build_bars(frame, instrument, "4h"), frame


def _rearm(strat, frame, ledger_row_id=7):
    """The production boot call: re-arm a position the DB says survived."""
    strat.rearm(
        side="long",
        qty=1.0,
        stop_loss=90.0,
        take_profit=130.0,
        confidence=0.9,
        signal_time=frame.index[1].to_pydatetime(),
        ledger_row_id=ledger_row_id,
    )


def _rejected(client_order_id, reason="REDUCE_ONLY MARKET BUY order would have increased position"):
    return OrderRejected(
        trader_id=TRADER_ID,
        strategy_id=STRATEGY_ID,
        instrument_id=INSTRUMENT.id,
        client_order_id=ClientOrderId(str(client_order_id)),
        account_id=AccountId("SIM-001"),
        reason=reason,
        event_id=UUID4(),
        ts_event=1_000,
        ts_init=1_000,
    )


def _denied(client_order_id, reason="INSUFFICIENT_MARGIN"):
    return OrderDenied(
        trader_id=TRADER_ID,
        strategy_id=STRATEGY_ID,
        instrument_id=INSTRUMENT.id,
        client_order_id=ClientOrderId(str(client_order_id)),
        reason=reason,
        event_id=UUID4(),
        ts_init=1_000,
    )


def _filled(order, instrument, price, ts_event):
    """The fill fact the kernel reads — the same four fields the venue's
    OrderFilled carries, without a full nautilus event."""
    return SimpleNamespace(
        client_order_id=order.client_order_id,
        last_px=instrument.make_price(price),
        last_qty=order.quantity,
        ts_event=ts_event,
    )


def _failures(state):
    return [event for event in state.rail_events if event["rail"] == "order_failure"]


# -- 1. a rejected or denied rearm entry ------------------------------------


def test_rejected_rearm_order_fails_closed_and_is_never_retried():
    """The measured P0: the venue refuses the rearm entry, the kernel drops
    the phantom position, records one firing and never resubmits."""
    strat, state, venue, bars, frame = _harness()
    _rearm(strat, frame, ledger_row_id=7)
    strat._on_bar(bars[0])  # the rearm order goes out at the first bar close
    [order] = venue.submitted

    strat.on_order_rejected(_rejected(order.client_order_id))

    [failure] = _failures(state)
    assert failure["decision"] == "rejected"
    assert failure["inputs"]["role"] == "rearm"
    assert failure["inputs"]["ledger_row_id"] == 7
    assert "REDUCE_ONLY" in failure["inputs"]["reason"]
    assert failure["inputs"]["client_order_id"] == str(order.client_order_id)
    # fail closed: no phantom position, nothing pending, no trade invented
    assert strat._open_pos is None
    assert getattr(strat, "_pending_rearm", None) is None
    assert state.positions == []

    # no retry: two further bars resubmit nothing
    strat._on_bar(bars[1])
    strat._on_bar(bars[2])
    assert venue.submitted == [order]
    assert getattr(strat, "_pending_rearm", None) is None

    # and the entry gate refuses new exposure on top of the unknown position:
    # every emission lands in the existing veto tape with the failure as its
    # explanation, and no entry order exists
    strat._on_bar(bars[3])
    assert state.vetoes, "the refused entry never reached the veto tape"
    assert {veto["rail"] for veto in state.vetoes} == {"order_failure"}
    assert state.vetoes[-1]["reason"] == "rejected"
    assert state.vetoes[-1]["inputs"]["ledger_row_id"] == 7
    assert venue.submitted == [order]


def test_denied_rearm_order_fails_closed_and_adjudicates():
    """A risk-engine denial is the same risk fact as a rejection — and it
    must adjudicate, or the replay gate waits on an order that never was."""
    strat, state, venue, bars, frame = _harness()
    _rearm(strat, frame, ledger_row_id=11)
    strat._on_bar(bars[0])
    [order] = venue.submitted

    strat.on_order_denied(_denied(order.client_order_id))

    [failure] = _failures(state)
    assert failure["decision"] == "denied"
    assert failure["inputs"]["role"] == "rearm"
    assert failure["inputs"]["reason"] == "INSUFFICIENT_MARGIN"
    assert str(order.client_order_id) in state.adjudicated_order_ids
    assert state.order_chain_drained(), "a denied order must not stall the replay gate"
    assert strat._open_pos is None


# -- 2. a rejected or denied protective leg ---------------------------------


def _rearmed_with_protection():
    """Drive the production flow up to a filled rearm with its protective
    pair resting; returns the stop and take-profit orders."""
    strat, state, venue, bars, frame = _harness()
    _rearm(strat, frame, ledger_row_id=9)
    strat._on_bar(bars[0])
    [rearm_order] = venue.submitted
    strat._on_bar(bars[1])  # reveal the signal bar so the age resolves
    strat.on_order_filled(_filled(rearm_order, venue.instrument, 100.0, int(bars[1].ts_init)))
    assert strat._open_pos is not None and strat._open_pos["pending"] is False
    stop, take_profit = venue.submitted[1:]
    assert state.order_meta[str(stop.client_order_id)]["role"] == "stop"
    assert state.order_meta[str(take_profit.client_order_id)]["role"] == "take_profit"
    return strat, state, venue, stop, take_profit


def test_protective_acknowledgements_distinguish_both_legs_and_terminal_events():
    strat, _, _, stop, take_profit = _rearmed_with_protection()
    legs = strat._open_pos["protective_orders"]
    assert {leg["status"] for leg in legs.values()} == {"submitted"}
    ack = SimpleNamespace(client_order_id=stop.client_order_id, ts_event=1_000)
    strat.on_order_accepted(ack)
    assert legs["stop"]["status"] == "accepted"
    assert legs["take_profit"]["id"] == str(take_profit.client_order_id)
    assert legs["take_profit"]["status"] == "submitted"
    strat.on_order_accepted(SimpleNamespace(client_order_id=take_profit.client_order_id, ts_event=1_500))
    assert {leg["status"] for leg in legs.values()} == {"accepted"}
    strat.on_order_expired(SimpleNamespace(client_order_id=stop.client_order_id, ts_event=2_000))
    strat.on_order_accepted(ack)
    assert legs["stop"]["status"] == "expired"
    assert legs["stop"]["ts_event"] == 2_000


def test_rollout_freeze_blocks_fresh_entries_without_blocking_rearm(tmp_path):
    freeze = tmp_path / "FREEZE_NEW_ENTRIES"
    freeze.touch()
    strat, state, venue, bars, _ = _harness()
    state.entry_freeze_path = freeze
    for bar in bars[:4]:
        strat._on_bar(bar)
    assert state.vetoes and state.vetoes[-1]["rail"] == "entry_freeze"
    assert not venue.submitted

    recovering, recovery_state, broker, bars, frame = _harness()
    recovery_state.entry_freeze_path = freeze
    _rearm(recovering, frame)
    recovering._on_bar(bars[0])
    recovering._on_bar(bars[1])
    [order] = broker.submitted
    recovering.on_order_filled(_filled(order, broker.instrument, 100.0, int(bars[1].ts_init)))
    assert set(recovering._open_pos["protective_orders"]) == {"stop", "take_profit"}
    assert len(broker.submitted) == 3


def test_rejected_protective_order_reports_the_position_unprotected():
    """The naked-position P0: the stop is refused, the position stays open
    and is flagged unprotected, the firing names the level — and no
    replacement order is invented."""
    strat, state, venue, stop, _ = _rearmed_with_protection()
    strat.on_order_rejected(_rejected(stop.client_order_id))

    [failure] = _failures(state)
    assert failure["decision"] == "rejected"
    assert failure["inputs"]["role"] == "stop"
    assert failure["inputs"]["ledger_row_id"] == 9
    assert failure["inputs"]["level"] == pytest.approx(90.0)
    pos = strat._open_pos
    assert pos is not None, "the position is real exposure — it must not vanish"
    assert pos.get("closed") is not True
    assert pos["protective_failed"]["role"] == "stop"
    assert pos["protective_failed"]["decision"] == "rejected"
    assert len(venue.submitted) == 3, "a failed protective leg is never resubmitted"


def test_denied_protective_order_reports_the_position_unprotected():
    strat, state, venue, _, take_profit = _rearmed_with_protection()
    strat.on_order_denied(_denied(take_profit.client_order_id))

    [failure] = _failures(state)
    assert failure["decision"] == "denied"
    assert failure["inputs"]["role"] == "take_profit"
    assert failure["inputs"]["level"] == pytest.approx(130.0)
    assert strat._open_pos["protective_failed"]["role"] == "take_profit"
    assert len(venue.submitted) == 3


# -- 3. a missing instrument at rearm ---------------------------------------


def test_rearm_without_an_instrument_fails_closed_instead_of_raising():
    """The boot-before-provider case: `rearm()` must report, not raise, and
    the kernel must not pretend it holds the position."""
    strat, state, venue, bars, frame = _harness()
    venue.holds_instrument = False

    _rearm(strat, frame, ledger_row_id=42)
    assert not _failures(state)
    strat._on_bar(bars[0])

    [failure] = _failures(state)
    assert failure["decision"] == "instrument_missing"
    assert failure["inputs"]["ledger_row_id"] == 42
    assert failure["inputs"]["instrument"] == str(venue.instrument.id)
    assert strat._open_pos is None
    assert getattr(strat, "_pending_rearm", None) is None
    assert venue.submitted == []

    # the entry gate refuses: an unrepresentable position is not a green light
    strat._on_bar(bars[1])
    assert state.vetoes and state.vetoes[-1]["rail"] == "order_failure"
    assert state.vetoes[-1]["reason"] == "instrument_missing"
    assert venue.submitted == []


def test_instrument_ready_by_first_bar_is_enough_for_rearm():
    strat, state, venue, bars, frame = _harness()
    venue.holds_instrument = False
    _rearm(strat, frame)
    venue.holds_instrument = True
    strat._on_bar(bars[0])
    assert len(venue.submitted) == 1
    assert not _failures(state)


def test_pending_rearm_without_an_instrument_fails_closed_instead_of_raising():
    """The same gap one bar later: the instrument was in the cache at boot
    and gone at submission — the old code raised inside `on_bar`."""
    strat, state, venue, bars, frame = _harness()
    _rearm(strat, frame, ledger_row_id=13)
    venue.holds_instrument = False

    strat._on_bar(bars[0])

    [failure] = _failures(state)
    assert failure["decision"] == "instrument_missing"
    assert failure["inputs"]["ledger_row_id"] == 13
    assert getattr(strat, "_pending_rearm", None) is None
    assert strat._open_pos is None
    assert venue.submitted == []


def test_protective_repair_without_an_instrument_reports_unprotected():
    """The rearm fill landed, then the instrument vanished before the
    protective pair could be built: the position is real exposure with no
    stop, and it must say so instead of raising on a None instrument."""
    strat, state, venue, bars, frame = _harness()
    _rearm(strat, frame, ledger_row_id=21)
    strat._on_bar(bars[0])
    [rearm_order] = venue.submitted
    strat._on_bar(bars[1])
    venue.holds_instrument = False

    strat.on_order_filled(_filled(rearm_order, venue.instrument, 100.0, int(bars[1].ts_init)))

    [failure] = _failures(state)
    assert failure["decision"] == "instrument_missing"
    assert failure["inputs"]["role"] == "protective"
    assert failure["inputs"]["ledger_row_id"] == 21
    pos = strat._open_pos
    assert pos is not None and pos["pending"] is False
    assert pos["protective_failed"]["decision"] == "instrument_missing"
    assert venue.submitted == [rearm_order], "no order can exist without an instrument"


# -- the inert case ---------------------------------------------------------


def test_a_failure_for_an_unknown_order_stays_inert():
    """An order the harness never recorded (not ours, or already forgotten)
    adjudicates and reports nothing — the tape carries only our own facts."""
    strat, state, venue, bars, frame = _harness()

    strat.on_order_rejected(_rejected("O-20250101-000000-001-000-9"))

    assert _failures(state) == []
    assert strat._open_pos is None
    assert "O-20250101-000000-001-000-9" in state.adjudicated_order_ids


def test_rejected_entry_clears_open_pos_and_exposure_book():
    strat, state, _venue, _bars, _frame = _harness()
    oid = "O-ENTRY-1"
    state.exposure_book.add(str(strat.instrument_id), oid, 500.0)
    state.order_meta[oid] = {"role": "entry", "side": "long", "qty": 5.0}
    strat._open_pos = {"entry_order_id": oid, "entry_fill": None, "child_order_ids": []}

    strat.on_order_rejected(_rejected(oid))

    assert strat._open_pos is None
    assert state.exposure_book.gross_notional() == 0.0
    [failure] = _failures(state)
    assert failure["inputs"]["role"] == "entry"


def test_failed_exit_clears_exit_order_id_for_retry():
    strat, state, _venue, _bars, _frame = _harness()
    oid = "O-EXIT-1"
    state.order_meta[oid] = {"role": "kill_flatten", "side": "long", "qty": 5.0}
    strat._open_pos = {"entry_order_id": "O-E", "entry_fill": {"price": 100.0}, "exit_order_id": oid, "child_order_ids": []}

    strat.on_order_rejected(_rejected(oid))

    assert strat._open_pos is not None
    assert strat._open_pos["exit_order_id"] is None
    [failure] = _failures(state)
    assert failure["inputs"]["role"] == "kill_flatten"


def test_refused_frame_bar_skips_last_close_and_evaluation():
    strat, state, _venue, bars, _frame = _harness()
    strat._frame_source.on_bar_close = lambda _bar: False
    strat._last_close = 123.0
    called = []
    state.on_bar_processed = lambda: called.append(True)

    strat._on_bar(bars[0])

    assert strat._last_close == 123.0
    assert called == []
