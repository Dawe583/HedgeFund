"""Desk node — a live TradingNode running the harness strategies against
the kernel's sandbox venue.

Wiring, in one picture:

    feed (replay in tests / binance WS in production)
        -> msgbus endpoint DataEngine.process      (the kernel's own data path)
        -> live DataEngine routes bars to subscribers
            -> KernelHarnessStrategy.on_bar        (the M2 class, unmodified)
            -> SandboxExecutionClient.on_data      (SimulatedExchange matching)
        -> orders flow back through the same sandbox venue

The sandbox exchange IS the backtest matching engine (nautilus implements
`SandboxExecutionClient` over `SimulatedExchange`), so paper fills are the
same code that validation measured — parity by construction, not by audit.

State discipline: kernel state is in-memory and dies with the process; the
DB (via DeskLedger) is the record. On boot the node re-arms every open
position found there — market re-entry tagged "rearm" (excluded from trade
economics) plus the ORIGINAL stop/take-profit levels, so a restart never
flattens a book it doesn't understand.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

from trading.backtest.engine import BTConfig
from trading.desk.worker import FeedHealth
from trading.divergence import DivergenceBudget, budget_breaches, dev_ticks, reference_price
from trading.risk_policy import DESK_RISK_BUDGET
from trading.kernel import (
    TIMEFRAME_BAR_SPEC,
    TIMEFRAME_NS,
    ExposureBook,
    HarnessRunState,
    _strategy_class,
    make_sim_instrument,
)

from .frame import IncrementalFrame
from .provenance import DeskLedger, frame_time_at

log = logging.getLogger(__name__)

PAPER_VENUE = "PAPER"


@dataclass
class DeskSpec:
    """One strategy-instrument pair the desk trades. Since slice 4 the roster
    comes from the lifecycle registry (trading/registry.py: versions in state
    `paper`); the node itself only ever sees a list of these. `strategy_params`
    is the registered version's parameter set — applied to the constructor,
    which register_version already proved accepts them."""

    bot: str
    symbol: str
    timeframe: str
    strategy_cls: type
    bt_config: BTConfig = field(default_factory=BTConfig)
    strategy_params: dict = field(default_factory=dict)
    # the declared divergence budget (design §7 gate item 6) — the registered
    # version's declaration for registry-driven desks, the zero-drift defaults
    # for everything else (tests, pre-registry soak bots). Never None: an
    # undeclared budget IS the default contract, honestly reported.
    budget: "DivergenceBudget" = field(default_factory=lambda: DivergenceBudget())
    # the registered version's declared risk profile; a declared profile also
    # binds the desk-wide asset-class budget (risk_policy.DESK_RISK_BUDGET).
    # None keeps the legacy per-strategy caps only.
    risk_profile: str | None = None


def make_harness_config():
    """The frozen StrategyConfig shape — one per process, same trick as
    kernel.py: msgspec config classes must be built once."""
    from nautilus_trader.config import StrategyConfig

    class DeskStrategyConfig(StrategyConfig, frozen=True):
        instrument_id: str
        bar_spec: str
        harness_state: object
        frame_source: object
        pure_strategy: object
        bt_config: object

    return DeskStrategyConfig


class DeskNode:
    """Builds, owns and supervises the TradingNode. Everything restart-
    sensitive is decided in `boot`, before the node starts: seed the frames
    from candle history, re-arm open positions, then subscribe bars."""

    def __init__(
        self,
        specs: list[DeskSpec],
        session_factory,
        seed_history,
        trader_id: str = "DESK-001",
        initial_equity: float | None = None,
        feed_stale_after_s: float | None = None,
        venue: str = PAPER_VENUE,
        instrument_ids: dict[str, str] | None = None,
        venue_symbols: dict[str, str] | None = None,
        frame_backfills: dict[str, object] | None = None,
        frame_enrichments: dict[str, object] | None = None,
        flow_writers: dict[str, object] | None = None,
        flow_event_writers: dict[str, object] | None = None,
        halt_sentinel_path: Path | None = None,
        control_session_factory=None,
        funding_feeds: dict[str, object] | None = None,
    ):
        """
        seed_history: fn(symbol, timeframe) -> list of candle dicts, newest-last,
        covering at least the feature warm-up (~130 bars) plus whatever the
        restart logic needs to re-derive signal bars of open positions.

        venue: the sandbox exchange's venue label — PAPER in tests, BINANCE
        in production wiring (live.py documents why the label follows the
        data source). instrument_ids: per-bot real instrument id strings,
        used INSTEAD of synthesizing zero-margin sim instruments — the
        production path passes them and the actual instrument definitions
        arrive from the data client's provider at connect time; tests pass
        nothing and get the sim instrument on `venue`.
        """
        self.specs = specs
        self.session_factory = session_factory
        self.seed_history = seed_history
        self.trader_id = trader_id
        self.venue = venue
        self.instrument_ids = instrument_ids or {}
        self.venue_symbols = venue_symbols or {}
        self.frame_backfills = frame_backfills or {}
        self.frame_enrichments = frame_enrichments or {}
        self.flow_writers = flow_writers or {}
        self.flow_event_writers = flow_event_writers or {}
        # per-bot factory(start_ns) -> kernel funding_feed; absent means no funding
        self.funding_feeds = funding_feeds or {}
        if initial_equity is None:
            # the paper desk's equity is the validation equity: sizing parity
            # between backtest and paper is meaningless otherwise
            from trading.config import get_settings

            initial_equity = get_settings().paper_equity_start
        self.initial_equity = initial_equity
        self.feed_stale_after_s = feed_stale_after_s
        self.feed_health: dict[str, FeedHealth] = {}
        # one shared book — the gross exposure cap reads desk-wide truth
        self._exposure_book = ExposureBook()
        self.instruments = {}
        self._instrument_id_strs: dict[str, str] = {}
        # missed-bars breach latching: the counter is monotone within a boot,
        # so one risk_events row per boot per crossing is the honest tape —
        # a breach re-reports across restarts because the frame counter resets
        self._missed_breach_count: dict[str, int] = {}
        self.frames: dict[str, IncrementalFrame] = {}
        self.states: dict[str, HarnessRunState] = {}
        self.ledger = None
        self.node = None
        # Layer-4 halt sentinel (design §6): existence of this file halts
        # every entry and defers every re-arm, fail-closed, content never
        # read. Lives in the scratch data dir next to the worker lock —
        # an operator creates it when everything else is wrong.
        from trading.config import get_settings as _gs

        self.halt_sentinel_path = str(halt_sentinel_path or Path(_gs().data_dir) / "HALT")

        self.control_session_factory = control_session_factory

        def _manual_halt_check() -> bool:
            from trading.risk import killswitch_state

            # The dashboard's kill-switch writes the desk's control book —
            # for a venue with a separate book (Hyperliquid) the runner
            # passes the dashboard DB as control_session_factory, or the
            # API's halt would never reach this desk's entry check.
            factories = [self.session_factory]
            if self.control_session_factory is not None:
                factories.append(self.control_session_factory)
            return any(killswitch_state(factory)["tripped"] for factory in factories)

        self._manual_halt_check = _manual_halt_check

    def _tick_size(self, instrument_id_str: str):
        """The instrument's price increment out of the node cache — lazy at
        fill time because production instruments arrive from the data client
        at connect, after build() wires the hooks. None means unknowable,
        and an unknowable tick size means no measurement, never an assumed
        one."""
        if self.node is None:
            return None
        try:
            from nautilus_trader.model.identifiers import InstrumentId

            instrument = self.node.cache.instrument(InstrumentId.from_str(instrument_id_str))
        except Exception:
            return None
        if instrument is None:
            return None
        return float(instrument.price_increment.as_decimal())

    def _measure_fill(self, spec: DeskSpec, pos: dict, fill: dict, kind: str) -> dict:
        """One fill's drift measurement against the role-implied reference
        (trading/divergence.py owns the semantics). Returns the evidence
        keys for the pos dict — values None when the reference is honestly
        unknowable: the filling bar missing from the frame means the fill
        cannot be tied to the tape it claims to belong to, and inventing a
        reference price would be exactly the lie the budget exists to catch."""
        import pandas as pd

        frame = self.frames[spec.bot].frame()
        interval_ns = TIMEFRAME_NS[spec.timeframe]
        open_ns = (int(fill["ts_event"]) - interval_ns) // interval_ns * interval_ns
        key = pd.Timestamp(open_ns, unit="ns", tz="UTC")
        out = {f"{kind}_dev_ticks": None, f"{kind}_ref_price": None}
        if kind == "entry":
            out["entry_lag_bars"] = None
        try:
            bar_pos = frame.index.get_loc(key)
        except KeyError:
            log.warning(
                "%s %s fill at %s keys no frame bar (fill %.2f) — drift unmeasurable, not assumed",
                spec.bot, kind, key.isoformat(), fill["price"],
            )
            return out
        tick = self._tick_size(self._instrument_id_strs.get(spec.bot, ""))
        if tick is None or tick <= 0:
            return out
        bar_close = float(frame.iloc[bar_pos]["close"])
        ref = reference_price(fill["role"], bar_close, pos.get("stop_loss") or 0.0, pos.get("take_profit") or 0.0)
        dev = dev_ticks(fill["price"], ref, tick)
        out[f"{kind}_dev_ticks"] = dev
        out[f"{kind}_ref_price"] = ref
        lag = None
        if kind == "entry" and pos.get("signal_bar") is not None and pos["signal_bar"] >= 0:
            # signal(k-1) → close(k) is lag zero; every bar beyond that is the
            # async-chain divergence class made visible
            lag = int(bar_pos) - int(pos["signal_bar"]) - 1
            out["entry_lag_bars"] = lag
        breaches = budget_breaches(spec.budget, dev=dev, lag_bars=lag if kind == "entry" else None)
        if breaches:
            self._write_risk_event(
                spec,
                "divergence_budget",
                "breached",
                {
                    "dimensions": breaches,
                    "fill_kind": kind,
                    "role": fill["role"],
                    "dev_ticks": round(dev, 4),
                    "budget_dev_ticks": spec.budget.dev_ticks,
                    "lag_bars": lag,
                    "budget_entry_lag_bars": spec.budget.entry_lag_bars,
                    "fill_price": fill["price"],
                    "ref_price": ref,
                    "bar_open": key.isoformat(),
                },
                int(fill["ts_event"]) / 1e9,
            )
        return out

    def _make_bar_watch(self, spec: DeskSpec, health: FeedHealth):
        """Chained on_bar_processed: the feed-health beat plus the missed-bar
        budget check. Missed bars are the soak acceptance dimension — bars the
        stream never delivered and REST could not recover — and the budget is
        the version's declared tolerance for them. The check runs at bar
        cadence inside the kernel thread: the frame counters are written
        there, so no lock and no staleness window exists. A crossing writes
        one risk_events row per new maximum: the tape shows every worsening,
        never a flood."""

        def watch() -> None:
            health.beat()
            frame = self.frames[spec.bot]
            missed = frame.missed_bars
            if missed > spec.budget.missed_bars and missed > self._missed_breach_count.get(spec.bot, -1):
                self._missed_breach_count[spec.bot] = missed
                log.error("%s missed-bars budget breached: %d missed of %d tolerated", spec.bot, missed, spec.budget.missed_bars)
                self._write_risk_event(
                    spec,
                    "divergence_budget",
                    "breached",
                    {
                        "dimensions": ["missed_bars"],
                        "missed_bars": missed,
                        "budget_missed_bars": spec.budget.missed_bars,
                        "backfilled_bars": frame.backfilled_bars,
                    },
                    0.0,
                )

        return watch

    def _make_hook(self, spec: DeskSpec):
        ledger = self.ledger
        # the fill-time conversion interval is this spec's own: the hook is
        # built per spec, so a 1h bot on a 4h-first roster still keys 1h bars
        interval_ns = TIMEFRAME_NS[spec.timeframe]

        def hook(event: str, pos: dict) -> None:
            try:
                if event == "entry":
                    pos.update(self._measure_fill(spec, pos, pos["entry_fill"], "entry"))
                    pos["ledger_row_id"] = ledger.entry_opened(
                        spec.bot, {"symbol": spec.symbol}, pos, interval_ns
                    )
                    budget = self.states[spec.bot].desk_budget
                    if hasattr(budget, "committed"):
                        budget.committed()
                    if spec.bot in self.funding_feeds:
                        # SQLite reuses a deleted max id; the closed row's funding must not carry over
                        self._clear_open_funding(spec)
                elif event == "close":
                    pos.update(self._measure_fill(spec, pos, pos["exit_fill"], "exit"))
                    ledger.position_closed(spec.bot, {"symbol": spec.symbol}, pos, interval_ns)
                    ledger.equity_point(self._realized_total())
            except Exception:
                log.exception("provenance write failed for %s — desk state and DB now diverge", spec.bot)

        return hook

    def _open_funding(self, spec: DeskSpec, row_id: int) -> dict | None:
        """Funding booked on the open ledger row `row_id`, or None."""
        from trading.models import get_state

        session = self.session_factory()
        try:
            kv = get_state(session, f"funding_open/{spec.bot}")
        finally:
            session.close()
        return kv if isinstance(kv, dict) and kv.get("ledger_row_id") == row_id else None

    def _clear_open_funding(self, spec: DeskSpec) -> None:
        from trading.models import set_state

        session = self.session_factory()
        try:
            set_state(session, f"funding_open/{spec.bot}", None)
        finally:
            session.close()

    def _funding_start_ns(self, spec: DeskSpec) -> int:
        """Book from the last persisted settlement of the open position, from its
        entry when none was persisted (downtime settlements are still owed), or
        from now when flat."""
        import time as _time

        import pandas as pd

        for row in self.ledger.open_positions(spec.bot):
            kv = self._open_funding(spec, row.id)
            if kv is not None:
                return int(kv["through_ns"])
            if row.opened_at is not None:
                ts = pd.Timestamp(row.opened_at)
                ts = ts if ts.tzinfo is not None else ts.tz_localize("UTC")
                return int(ts.value) + TIMEFRAME_NS[spec.timeframe]
        return _time.time_ns()

    def _make_funding_hook(self, spec: DeskSpec):
        from trading.models import set_state

        def hook(pos: dict, ts_ns: int, cash: float) -> None:
            session = self.session_factory()
            try:
                set_state(session, f"funding_open/{spec.bot}", {
                    "ledger_row_id": pos.get("ledger_row_id"),
                    "funding_pnl": float(pos["funding_pnl"]),
                    "through_ns": int(ts_ns),
                })
            except Exception:
                session.rollback()
                log.exception("funding persist failed for %s — a restart re-books from the entry", spec.bot)
            finally:
                session.close()

        return hook

    def _write_risk_event(self, spec: DeskSpec, rail: str, decision: str, inputs: dict, tape_ts: float) -> None:
        """One risk_events row per firing, written synchronously inside the
        event — the same provenance discipline as the position ledger (the
        DB is the record; kernel state is derived). A failed write must not
        kill the node loop: the firing already vetoed or tripped in memory,
        which is the rail's job; the row is its explanation."""
        import json as _json

        from trading.models import RiskEvent

        session = self.session_factory()
        try:
            session.add(
                RiskEvent(
                    bot=spec.bot,
                    symbol=spec.symbol,
                    rail=rail,
                    decision=decision,
                    inputs_json=_json.dumps(inputs, default=str),
                    tape_ts=float(tape_ts or 0.0),
                )
            )
            session.commit()
        except Exception:
            session.rollback()
            log.exception("risk_events write failed for %s — the firing stands, its explanation is missing", spec.bot)
        finally:
            session.close()

    def _make_veto_hook(self, spec: DeskSpec):
        """Every refused entry — sizing caps and Layer-0 rails share the veto
        tape — becomes a risk_events row with the inputs the refusal stands
        on: a rail that cannot explain itself is removed, not trusted
        (design §6)."""

        def hook(veto: dict) -> None:
            log.warning("entry vetoed [%s/%s]: %s", spec.bot, spec.symbol, veto)
            rail = veto.get("rail") or veto.get("reason", "unknown")
            inputs = {k: v for k, v in veto.items() if k not in ("rail", "reason")}
            merged = dict(veto.get("inputs") or {})
            merged.update(inputs)
            self._write_risk_event(spec, rail, "veto", merged, float(veto.get("tape_ts") or 0.0))

        return hook

    def _make_rail_hook(self, spec: DeskSpec):
        """Non-veto firings — kill-switch trips, daily-loss breaches, cooldown
        starts, halt observations — the risk_events rows that explain how the
        rails GOT to a veto. The kill-switch trip additionally persists its
        latch: restarting the process must not be a risk reset
        (negative-control verdict 2026-11-28, defect 2), and this hook is the
        only write path the kernel firing has."""

        def hook(event: dict) -> None:
            self._write_risk_event(
                spec, event["rail"], event["decision"], event.get("inputs") or {}, float(event.get("ts") or 0.0)
            )
            if event["rail"] == "kill_switch_drawdown" and event["decision"] == "tripped":
                self._persist_kill_trip(spec, event)

        return hook

    def _persist_kill_trip(self, spec: DeskSpec, event: dict) -> None:
        """The trip's durability write: the per-bot latch plus the evidence
        the boot re-arm restores (the peak is what the veto arithmetic will
        explain itself with). Same failure discipline as paper.py's
        _trip_auto_kill: a failed write must not un-trip the in-memory latch
        — the kernel already latched, the log is the evidence, and a re-trip
        retries the write. Synchronous inside the kernel thread, like every
        provenance write here: one trip per process lifetime makes the cost
        exactly once."""
        import datetime as _dt

        from trading.models import set_state

        inputs = event.get("inputs") or {}
        session = self.session_factory()
        try:
            set_state(session, f"kill_tripped/{spec.bot}", True)
            meta = dict(inputs)
            meta["ts"] = _dt.datetime.fromtimestamp(float(event.get("ts") or 0.0), tz=_dt.UTC).isoformat()
            meta["bot"] = spec.bot
            set_state(session, f"kill_trip_meta/{spec.bot}", meta)
        except Exception:
            session.rollback()
            log.exception(
                "kill trip persist failed for %s — the latch holds in memory only; "
                "a restart would forget this kill until a re-trip retries the write",
                spec.bot,
            )
        finally:
            session.close()

    def _make_kill_latch_check(self, spec: DeskSpec):
        """The kernel's consult seam for the persisted latch (HarnessRunState
        documents the tri-state): consulted at entry cadence only while the
        in-memory latch says tripped, so reset_kill_state reaches the running
        rail without a restart. The row absent (None) answers 'never
        persisted' — crucially NOT a release: a trip whose persist write
        failed must not read as an operator reset."""
        from trading.models import get_state

        def check():
            session = self.session_factory()
            try:
                return get_state(session, f"kill_tripped/{spec.bot}")
            finally:
                session.close()

        return check

    def _rearm_kill_latches(self) -> None:
        """Boot half of defect 2's repair: every bot whose latch the kv store
        holds tripped comes up KILLED — restarting the process is not a risk
        reset. Fail-CLOSED like every other rail check here: a store that
        cannot be read is a store that may hold a trip, and a rail that
        cannot see its state says no. The running rail's release is never
        this function's job — that is reset_kill_state alone, observed at
        entry cadence."""
        from trading.models import get_state

        for spec in self.specs:
            state = self.states.get(spec.bot)
            rails = getattr(state, "rails", None) if state is not None else None
            if rails is None:
                continue
            session = self.session_factory()
            try:
                tripped = get_state(session, f"kill_tripped/{spec.bot}")
                meta = get_state(session, f"kill_trip_meta/{spec.bot}") if tripped else None
            except Exception:
                session.rollback()
                log.exception(
                    "kill latch unreadable for %s at boot — assuming TRIPPED (fail-closed); "
                    "reset_kill_state is the way back once the store recovers",
                    spec.bot,
                )
                tripped, meta = True, None
            finally:
                session.close()
            if tripped is not True:
                continue
            peak = None
            if isinstance(meta, dict) and isinstance(meta.get("peak_equity"), (int, float)):
                peak = float(meta["peak_equity"])
            rails.rearm_kill_trip(peak_floor=peak)
            log.error(
                "%s kill-switch latch persisted from a previous lifetime — booting KILLED "
                "(trip meta: %s). Entries vetoed until the operator reset (risk.reset_kill_state).",
                spec.bot, meta,
            )

    def _make_highwater_hook(self, spec: DeskSpec):
        """The kernel's peak-change seam, persisted: kv `rail_peak/<bot>`
        holds the highest marked equity the rails ever computed for this
        bot — the floor the boot reconstruction restores the RailBook's
        peak from, because a restart that forgets the peak measures the
        drawdown rail against a number the process invented. Fires only on
        change (the kernel compares), so the write cadence is new-high-water
        cadence, never bar cadence. Failure discipline as everywhere here:
        the kernel's in-memory peak is correct regardless; the boot floor
        additionally takes the ledger-derived realized maximum, so a lost
        write degrades toward realized-only continuity instead of nothing.

        The row carries its write wall time beside the value
        ({"peak", "wall_iso"}) — the boot reconstruction trusts the
        high-water across an operator reset only when the write postdates
        the reset, because a pre-reset high-water is the exact un-reset
        the 2026-11-29 repair exists to kill (soak window 1, defect D2).
        Bare-float rows predate the timestamping and are trusted only for
        books that never saw a reset."""
        import datetime as _dt

        from trading.models import set_state

        def hook(peak: float) -> None:
            session = self.session_factory()
            try:
                set_state(session, f"rail_peak/{spec.bot}", {
                    "peak": float(peak),
                    "wall_iso": _dt.datetime.now(_dt.UTC).isoformat(),
                })
            except Exception:
                session.rollback()
                log.exception("rail peak persist failed for %s — the boot floor degrades to the ledger-derived one", spec.bot)
            finally:
                session.close()

        return hook

    def _reconstruct_equity(self) -> None:
        """Boot half of the equity-reconstruction repair (2026-11-28; the
        reset-awareness and day-baseline repair 2026-11-29, soak window 1
        defects D1/D2): the ledger is the record, kernel state is derived —
        so the run's realized equity and the rails' peak resume from what
        the DB proves, never from initial_equity. Without this, a restart
        silently reset every bot's sizing input and every rail's drawdown
        arithmetic to the starting bankroll: the restart was a quiet risk
        reset even when the kill latch held.

        realized_net = initial + Σ pnl of this bot's kernel-written trades,
        summed in row-id order — the exact sequence the never-restarted run
        incremented, so the reconstruction is bit-identical, not approximate.
        A closed trade row's pnl includes its funding, so it IS the kernel's
        realized_net increment. Funding on a still-open position lands in no
        row until close; the funding hook persists it as kv
        `funding_open/<bot>` and the walk adds it back.

        The operator reset is part of the book's truth (defect D2): the
        peak floor is the maximum of the realized curve since the LAST
        reset, never the all-time maximum — an operator reset that a
        restart silently un-does is the legacy paper shape release_trip
        exists to kill. The watermark is tape time when the kernel
        observed the release (the `cleared` risk_event's tape_ts) and the
        reset act's wall time when the desk was stopped (the kv record
        `kill_reset/<bot>` reset_kill_state writes). floor base = the
        curve's own value at the watermark, so a reset watermark with no
        later trades still floors at the forgiven baseline, never at the
        initial bankroll. Without any reset the arithmetic is identical
        to the pre-repair shape: floor = max(initial, all-time realized
        maximum, persisted high-water). The high-water covers the marked
        curve's unrealized highs and is already reset-aware (the seam
        reports the downward re-baseline); the realized-curve maximum is
        the deterministic backstop for a lost high-water write. Both are
        floors, never decreases.

        The daily-loss rail resumes on the same evidence (defect D1):
        last_marked is realized equity until the first bar-close mark
        corrects it (settle semantics — nothing can be marked before the
        first bar), and the UTC-day baseline is the realized curve's value
        at today's wall-clock midnight — never the starting bankroll the
        boot-time snapshot would otherwise roll in. The daily breach latch
        reconstructs from today's closed-trade curve (loses intraday
        unrealized dips — a documented approximation, strictly less strict
        than the truth). Reconstruction deliberately does NOT touch the
        loss-streak state: replaying closes without their tape-time cadence
        would mis-time the cooldown window, and an undercounted streak is
        the honest direction (self-heals within max_losses closes).
        """
        import datetime as _dt

        import sqlalchemy as sa

        from trading.models import RiskEvent, Trade, get_state
        from trading.rails import _utc_day

        for spec in self.specs:
            state = self.states.get(spec.bot)
            rails = getattr(state, "rails", None) if state is not None else None
            if state is None or rails is None:
                continue
            session = self.session_factory()
            try:
                rows = session.execute(
                    sa.select(Trade.pnl, Trade.exit_time)
                    .where(Trade.bot == spec.bot, Trade.gate_source == "kernel")
                    .order_by(Trade.id)
                ).all()
                kv_peak = get_state(session, f"rail_peak/{spec.bot}")
                kv_reset = get_state(session, f"kill_reset/{spec.bot}")
                cleared = session.execute(
                    sa.select(RiskEvent.inputs_json, RiskEvent.tape_ts, RiskEvent.created_at)
                    .where(
                        RiskEvent.bot == spec.bot,
                        RiskEvent.rail == "kill_switch_drawdown",
                        RiskEvent.decision == "cleared",
                    )
                    .order_by(RiskEvent.id.desc())
                    .limit(1)
                ).first()
            except Exception:
                session.rollback()
                # a ledger that cannot be read must not invent a fresh book:
                # better the honest initial state (the old behavior) than a
                # half-reconstruction. The kill latch's fail-closed re-arm
                # still runs after this — the hard rail is never the thing
                # this fallback risks.
                log.exception("equity reconstruction unreadable for %s — booting from initial equity (pre-repair behavior)", spec.bot)
                continue
            finally:
                session.close()

            # --- the reset watermark -------------------------------------
            # kernel-observed release: the cleared row's tape_ts is the
            # watermark in tape time (the same clock trade exit_times live
            # on, so the comparison survives replayed and historical tapes)
            # and its created_at is the wall-time projection. desk-stopped
            # reset: the kv act record's wall clock serves both projections.
            # Latest wall-time candidate wins when both families exist.
            watermark_tape = None   # tape-clock filter for the trade walk
            watermark_wall = None   # wall-clock freshness test for the kv high-water
            watermark_kind = None
            candidates: list[tuple[_dt.datetime, _dt.datetime, str]] = []
            if cleared is not None and cleared.tape_ts and cleared.tape_ts > 0:
                tape_dt = _dt.datetime.fromtimestamp(float(cleared.tape_ts), tz=_dt.UTC)
                wall_dt = cleared.created_at
                if wall_dt is not None and wall_dt.tzinfo is None:
                    wall_dt = wall_dt.replace(tzinfo=_dt.UTC)
                if wall_dt is not None:
                    candidates.append((tape_dt, wall_dt, "cleared-row tape clock"))
            if isinstance(kv_reset, dict):
                iso = kv_reset.get("reset_wall_iso")
                if isinstance(iso, str):
                    try:
                        act_dt = _dt.datetime.fromisoformat(iso)
                        if act_dt.tzinfo is None:
                            act_dt = act_dt.replace(tzinfo=_dt.UTC)
                        candidates.append((act_dt, act_dt, "reset-act wall clock"))
                    except ValueError:
                        pass
            if candidates:
                watermark_tape, watermark_wall, watermark_kind = max(candidates, key=lambda c: c[1])

            # --- the walk -------------------------------------------------
            def _aware(ts):
                if ts is None:
                    return None
                return ts if ts.tzinfo is not None else ts.replace(tzinfo=_dt.UTC)

            initial = state.realized_net  # == self.initial_equity at boot
            running = initial
            midnight = _dt.datetime.now(_dt.UTC).replace(hour=0, minute=0, second=0, microsecond=0)
            day_start = initial   # the midnight equity, floor case: nothing closed before it
            max_since_reset = None  # the curve's max at-or-after the watermark; None until seeded
            for pnl, exit_time in rows:
                running += pnl
                exit_dt = _aware(exit_time)
                if exit_dt is None or exit_dt < midnight:
                    # the midnight baseline is the curve's value at the last
                    # close before midnight — or initial when nothing closed
                    # before it (a brand-new book's day starts at the bankroll)
                    day_start = running
                post = watermark_tape is None or exit_dt is None or exit_dt >= watermark_tape
                if post:
                    if max_since_reset is None:
                        # seed with the curve's value at the watermark
                        # itself: the forgiven baseline, so a reset with no
                        # later trades floors there, never at the bankroll
                        max_since_reset = running - pnl if watermark_tape is not None else initial
                    if running > max_since_reset:
                        max_since_reset = running

            # the daily-loss evidence walk: today's closes replayed against
            # the midnight baseline — close-to-close truth only, the
            # documented approximation (intraday unrealized dips are lost)
            day_breach = False
            if rows and day_start > 0:
                day_running = day_start
                for pnl, exit_time in rows:
                    exit_dt = _aware(exit_time)
                    if exit_dt is not None and exit_dt >= midnight:
                        day_running += pnl
                        if (day_start - day_running) >= day_start * rails.daily_loss_pct:
                            day_breach = True

            # open-position funding is already in the never-restarted run's
            # realized_net; its trade row carries it only at close
            for open_row in self.ledger.open_positions(spec.bot):
                kv = self._open_funding(spec, open_row.id)
                if kv is not None:
                    running += float(kv["funding_pnl"])
            state.realized_net = running
            # last_marked is realized until the first bar-close mark corrects
            # it — settle semantics. Without this the boot-time snapshot's
            # day roll evaluates against the starting bankroll (defect D1).
            rails.last_marked = running
            if rows:
                rails._day = _utc_day(midnight.timestamp())
                rails.day_start_equity = day_start
                if day_breach:
                    rails.daily_breached = True

            # the kv high-water counts only when it is not stale relative to
            # the reset: a pre-reset write is the exact un-reset the repair
            # exists to kill. Dict rows carry their write wall time; bare
            # floats predate the seam's timestamping and are trusted only
            # when no reset exists at all.
            kv_peak_value = None
            kv_fresh = False
            if isinstance(kv_peak, dict):
                peak_val = kv_peak.get("peak")
                iso = kv_peak.get("wall_iso")
                if isinstance(peak_val, (int, float)):
                    kv_peak_value = float(peak_val)
                    kv_wall = None
                    try:
                        kv_wall = _dt.datetime.fromisoformat(iso) if isinstance(iso, str) else None
                        if kv_wall is not None and kv_wall.tzinfo is None:
                            kv_wall = kv_wall.replace(tzinfo=_dt.UTC)
                    except ValueError:
                        kv_wall = None
                    kv_fresh = kv_wall is None or watermark_wall is None or kv_wall >= watermark_wall
            elif isinstance(kv_peak, (int, float)):
                kv_peak_value = float(kv_peak)
                kv_fresh = watermark_wall is None

            if max_since_reset is None:
                # no trade closed at-or-after the watermark: the floor is the
                # curve's end value — which for a watermark at-or-after the
                # last close IS the curve's value at the watermark. Only a
                # watermark in the trades' own past reaches here, and a
                # pre-first-trade watermark correctly floors at initial.
                base = running if watermark_tape is not None else initial
            else:
                base = max_since_reset
            floor = base if watermark_tape is not None else max(initial, base)
            if kv_peak_value is not None and kv_fresh and kv_peak_value > floor:
                floor = kv_peak_value
            rails.peak_equity = floor
            if rows or floor != rails.last_marked or kv_peak is not None:
                log.warning(
                    "%s equity reconstructed from the ledger: realized_net %.2f (%d closed trades, initial %.2f), peak floor %.2f%s%s%s",
                    spec.bot, state.realized_net, len(rows), self.initial_equity, floor,
                    " [persisted high-water]" if kv_peak_value is not None and kv_fresh and kv_peak_value == floor else "",
                    f" [reset-aware via {watermark_kind}]" if watermark_kind else "",
                    f" [day baseline {day_start:.2f}]" if rows else "",
                )


    def _make_signal_hook(self, spec: DeskSpec):
        """Every non-None emission the strategy produced — including every
        rejection — becomes a `signals` row (M3 acceptance). Same failure
        discipline as the position ledger: a failed write must not kill the
        bar loop; the kernel already decided, the row is its explanation."""
        ledger = self.ledger

        def hook(record: dict) -> None:
            try:
                ledger.signal_observed(
                    spec.bot,
                    {"symbol": spec.symbol, "timeframe": spec.timeframe},
                    record,
                )
            except Exception:
                log.exception("signal provenance write failed for %s — emission recorded in kernel memory only", spec.bot)

        return hook

    def _realized_total(self) -> float:
        if not self.states:
            # an empty roster has no desk equity beyond the initial stake —
            # and nothing ever calls this on one, but the honest answer must
            # exist anyway
            return self.initial_equity
        return sum(s.realized_net for s in self.states.values()) - self.initial_equity * (
            len(self.states) - 1
        )

    def build(self, exec_config=None, data_config=None, data_factories: dict | None = None, *, sandbox_fill_model=None):
        """Assemble the node. `exec_config`/`data_config` are the venue
        client configs; `data_factories` registers adapter factories BEFORE
        node.build (the live wiring passes the binance data factory here).
        Tests pass none of these and drive the sandbox alone."""
        from nautilus_trader.adapters.sandbox.config import SandboxExecutionClientConfig
        from nautilus_trader.adapters.sandbox.factory import SandboxLiveExecClientFactory
        from nautilus_trader.config import LoggingConfig, TradingNodeConfig
        from nautilus_trader.live.node import TradingNode

        # one ledger per desk; the bar interval is handed to every write by
        # the spec that produced the fill, so a mixed-TF roster keys each row
        # on its own bot's bars. Empty rosters are first-class (slice 4: zero
        # validated strategies is the gate working, and the desk that boots
        # empty must boot) — and now need no placeholder interval at all.
        self.ledger = DeskLedger(self.session_factory)

        exec_clients = exec_config or {
            self.venue: SandboxExecutionClientConfig(
                venue=self.venue,
                starting_balances=[f"{self.initial_equity:.2f} USDT"],
                base_currency="USDT",
                oms_type="NETTING",
                account_type="MARGIN",
            )
        }
        cfg = TradingNodeConfig(
            trader_id=self.trader_id,
            logging=LoggingConfig(log_level="WARNING"),
            exec_clients=exec_clients,
            data_clients=data_config or {},
        )
        node = TradingNode(cfg)
        node.add_exec_client_factory(self.venue, SandboxLiveExecClientFactory)
        for name, factory in (data_factories or {}).items():
            node.add_data_client_factory(name, factory)
        # The data client subscribes during node.build(), before the per-spec
        # cache loop below runs. Pre-register the same sim ids so a provider
        # outage cannot turn every subscription into "instrument not found".
        for spec in self.specs:
            if spec.bot in self.instrument_ids:
                instrument_id_str = self.instrument_ids[spec.bot]
                sim_symbol = instrument_id_str.removesuffix(f".{self.venue}").removesuffix("-PERP")
                instrument = make_sim_instrument(sim_symbol, venue=self.venue)
                node.kernel.cache.add_instrument(instrument)
                node.kernel.data_engine._cache.add_instrument(instrument)
        node.build()
        # The adapter can reset its provider cache during build; re-assert the
        # paper definitions before the data engine processes subscriptions.
        for spec in self.specs:
            if spec.bot in self.instrument_ids:
                instrument_id_str = self.instrument_ids[spec.bot]
                sim_symbol = instrument_id_str.removesuffix(f".{self.venue}").removesuffix("-PERP")
                instrument = make_sim_instrument(sim_symbol, venue=self.venue)
                node.kernel.cache.add_instrument(instrument)
                node.kernel.data_engine._cache.add_instrument(instrument)
        log.warning("desk cache after build: %d instruments", len(node.kernel.data_engine._cache.instruments()))

        # The vendor sandbox subscribes `data.*.{venue}.*`, which matches tick
        # topics (data.quotes.PAPER.BTCUSDT-PERP) but never bar topics
        # (data.bars.BTCUSDT-PERP.PAPER-4-HOUR-LAST-EXTERNAL) — the wildcard
        # would need the venue in position 2. The sandbox is a tick-era
        # design; for bar-driven venues the execution side simply never sees
        # the market. Bridging here is integration work, not a fork: the
        # sandbox's own on_data does the processing, we only repair the
        # delivery route.
        exec_engine = node.kernel.exec_engine
        for client in exec_engine._clients.values():
            if hasattr(client, "on_data") and type(client).__name__ == "SandboxExecutionClient":
                if sandbox_fill_model is not None:
                    client.exchange.set_fill_model(sandbox_fill_model)
                node.kernel.msgbus.subscribe(
                    f"data.bars.*.{self.venue}*",
                    handler=client.on_data,
                )
        for spec in self.specs:
            if spec.bot in self.instrument_ids:
                # Production wiring normally receives the real instrument from
                # the adapter. If that provider is unavailable during boot, a
                # matching paper instrument keeps the desk alive; the adapter
                # still supplies the real definition when it connects. The sim
                # symbol must include the -USD leg so its id matches the id the
                # data client subscribes to.
                instrument_id_str = self.instrument_ids[spec.bot]
                sim_symbol = instrument_id_str.removesuffix(f".{self.venue}").removesuffix("-PERP")
                instrument = make_sim_instrument(sim_symbol, venue=self.venue)
                node.cache.add_instrument(instrument)
            else:
                instrument = make_sim_instrument(spec.symbol, venue=self.venue)
                instrument_id_str = str(instrument.id)
                node.cache.add_instrument(instrument)
            self.instruments[spec.bot] = instrument
            self._instrument_id_strs[spec.bot] = instrument_id_str

            frame = IncrementalFrame(
                interval_ns=TIMEFRAME_NS[spec.timeframe],
                backfill=self.frame_backfills.get(spec.bot),
                enrich=self.frame_enrichments.get(spec.bot),
                flow_writer=self.flow_writers.get(spec.bot),
                flow_event_writer=self.flow_event_writers.get(spec.bot),
            )
            history = self.seed_history(self.venue_symbols.get(spec.bot, spec.symbol), spec.timeframe)
            if history:
                frame.seed(history)
            self.frames[spec.bot] = frame

            # ONE book per desk, handed to every strategy: the gross
            # exposure cap is desk-wide by construction (design §10,
            # multi-symbol), not a sum of per-bot blind spots.
            state = HarnessRunState(
                self.initial_equity,
                on_position_event=self._make_hook(spec),
                exposure_book=self._exposure_book,
                manual_halt_check=self._manual_halt_check,
                halt_sentinel_path=self.halt_sentinel_path,
            )
            state.on_veto = self._make_veto_hook(spec)
            if spec.risk_profile is not None:
                state.desk_budget = DESK_RISK_BUDGET
                state.desk_equity = self._realized_total
            state.kill_latch_check = self._make_kill_latch_check(spec)
            state.on_rail_highwater = self._make_highwater_hook(spec)
            state.on_rail_event = self._make_rail_hook(spec)
            state.on_signal = self._make_signal_hook(spec)
            timeout_s = self.feed_stale_after_s
            if timeout_s is None:
                timeout_s = max(120.0, 1.5 * TIMEFRAME_NS[spec.timeframe] / 1e9)
            health = FeedHealth(timeout_s=timeout_s)
            state.on_bar_processed = self._make_bar_watch(spec, health)
            if spec.bot in self.funding_feeds:
                state.funding_feed = self.funding_feeds[spec.bot](self._funding_start_ns(spec))
                state.on_funding = self._make_funding_hook(spec)
            self.feed_health[spec.bot] = health
            self.states[spec.bot] = state

            cfg_cls = make_harness_config()
            strat = _strategy_class()(
                cfg_cls(
                    instrument_id=instrument_id_str,
                    bar_spec=TIMEFRAME_BAR_SPEC[spec.timeframe],
                    harness_state=state,
                    frame_source=frame,
                    # the registered version's parameter set, proven to
                    # construct at registration time — params are part of what
                    # the lifecycle validated, never a runtime opinion
                    pure_strategy=spec.strategy_cls(**spec.strategy_params),
                    bt_config=spec.bt_config,
                )
            )
            node.trader.add_strategy(strat)

        self.node = node
        # boot-time state reconstruction lives INSIDE build, not beside it:
        # every boot path — runner, load harness, tests — calls build, and a
        # restart path that could forget it would be the silent risk reset
        # these repairs exist to kill. Ordering is load-bearing: equity first
        # (the RailBook's peak floor and the run's realized_net resume from
        # the ledger), then the kill latch — a tripped boot layers the latch
        # onto the reconstructed peak, so the trip meta's own peak can only
        # raise it further, never undo the reconstruction. Positions re-arm
        # separately because their repair needs bars flowing.
        self._reconstruct_equity()
        self._rearm_kill_latches()
        return node

    # ------------------------------------------------------------------ restart
    def rearm_open_positions(self) -> None:
        """Re-arm every open position found in the DB. Runs BEFORE bars flow:
        the kernel starts flat, so each re-arm is a market re-entry tagged
        'rearm' — invisible to trade economics — followed by the original
        protective levels as a fresh OCO bracket. The alternative (flatten on
        restart) would make every deploy a forced liquidation; this class of
        divergence is documented in docs/design/m3-paper-plan.md."""
        for spec in self.specs:
            rows = self.ledger.open_positions(spec.bot)
            if not rows:
                continue
            strat = self._strategy_for(spec.bot)
            for row in rows:
                log.warning(
                    "re-arming %s %s %.6f %s from DB after restart",
                    spec.bot, row.side, row.qty, spec.symbol,
                )
                # the entry fill's bar anchors both cost legs of the original
                # entry: price from the row, bar key from the row's fill time.
                # opened_at is floored to the fill bar's OPEN (fill_time's
                # keying) where the kernel's fills stamp the CLOSE — the cost
                # lookup subtracts one interval expecting a close stamp, so
                # the restored ts must add the interval back. Key space is
                # nanoseconds everywhere downstream.
                entry_ts = 0
                if row.opened_at is not None:
                    import pandas as pd
                    from trading.kernel import TIMEFRAME_NS
                    ts = pd.Timestamp(row.opened_at)
                    if ts.tzinfo is None:
                        ts = ts.tz_localize("UTC")
                    entry_ts = int(ts.value) + TIMEFRAME_NS[spec.timeframe]
                strat.rearm(
                    side=row.side,
                    qty=row.qty,
                    stop_loss=row.stop_loss,
                    take_profit=row.take_profit,
                    confidence=row.confidence,
                    # The signal precedes its fill; only legacy rows lack its timestamp.
                    signal_time=row.signal_time or row.opened_at,
                    ledger_row_id=row.id,
                    entry_price=row.entry_price,
                    entry_ts_event=entry_ts,
                    funding_pnl=float((self._open_funding(spec, row.id) or {}).get("funding_pnl", 0.0)),
                )

    def _strategy_for(self, bot: str):
        # strategies are added in spec order in build(); trader.strategies
        # preserves it
        idx = [s.bot for s in self.specs].index(bot)
        return self.node.trader.strategies()[idx]
