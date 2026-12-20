"""Nautilus kernel adapter — backtests on the kernel, the economics of the
ported engine reconstructed on its fills.

Why the adapter exists (measured, not assumed — probes in
`docs/research/probes/probe_execution.py` / `probe2_brackets.py`, 2026-11-25):

1.  Bar-only data in nautilus 1.231.0 cannot fill an order at the next bar's
    OPEN. Synthetic OHLC updates for bar k all land at ts_init(k) — the close
    of the interval — and any order submitted from on_bar(k) settles against
    the book state at close(k). Aggressive limits already crossing the market
    fill immediately like market orders; resting ones fill at their own limit
    price, not the open. The upstream docs say it plainly: there is no native
    next-bar-open fill mode. The harness therefore runs on the model that IS
    executable live and is unambiguous on bars: the signal for bar k-1 is
    computed when bar k completes and the order fills at close(k). Every fill
    is strictly after every bar the strategy saw — the acceptance test
    asserts exactly that. The divergence from the ported engine's open(i)
    fills is documented in docs/research/kernel-diff-*.md.

2.  The ported engine's economics (slippage-adjusted fills, percentage fees,
    realized-only equity curve, risk-budget sizing) are validation semantics,
    not kernel semantics. The kernel venue is configured zero-fee and
    near-zero-margin so nothing in the kernel distorts them; this module
    reconstructs trades, pnl and the equity curve from kernel fills following
    `backtest/engine.py`'s arithmetic — one economics definition, two
    engines, and the reference diff quantifies what changed.

3.  pandas 3 copy-on-write makes frame.values read-only, which kills the
    BarDataWrangler memoryview path. Bars are constructed object by object;
    the documented timestamp convention is kept: ts_event at the bar open,
    ts_init at the close, so no bar is visible before it formed.

Anti-lookahead is structural, exactly as in `trading/harness.py`: the frame
the strategy receives is truncated at the bar it is asked about, so indexing
past it raises inside the strategy's own guard. The kernel additionally
guarantees only closed bars reach on_bar at all.

Fine execution stream (2026-11-28, quantitative-audit item 1): the audit
requires daily strategy signals to run on a finer execution/event stream
because a stop and a settlement can occur in the same daily bar, and an
OHLC timestamp cannot establish their order. `run_kernel_backtest`
therefore accepts an optional `exec_df`/`exec_timeframe` pair: the kernel
then streams ONLY the fine bars, protective stops and take-profits fill
at fine resolution intrabar, funding settles at fine-close cadence, and
the protective-exit ambiguity window shrinks to the fine interval. What
does not change: signals are still evaluated on the coarse frame, one bar
behind, at coarse completions only (FineExecutionFrame reveals a coarse
row the first time a fine close proves its bar complete — causality is
structural, never a promise); entries and signal/timeout exits still fill
at coarse-completion closes, which the grid alignment requirement makes
fine closes too; the reported equity curve stays coarse-indexed so every
downstream consumer (gate statistics, walk-forward, entries-null) reads
the same shape it always did; and every protective ambiguity check is
preserved byte-for-byte — a settlement sharing the exit's fine hour still
flags the run untestable. Passing no exec pair reproduces the historical
single-stream behavior exactly: same frames, same fill instants, same
economics.

Certified tick execution (2026-12-06) is the stricter execution lens:
`exec_ticks` carries forward-collected venue trades after research storage
has reconciled their count, volume and price range against every official
candle in the validation window. Bars still define signal causality, but
`bar_execution` is disabled and protective orders execute only on real
prints. That makes a protective fill's exchange time exact, so settlement
ordering is ambiguous only when the fill and settlement timestamps tie —
the venue still publishes no matching/funding priority inside that instant.
The kernel trusts an already certified tape; research validation is the
gatekeeper and falls back to the coarser fail-closed paths whenever the
tape does not reconcile completely.

Order failures are a risk fact (P0, 2026-12-12). A rearm the venue rejected
or denied, a protective leg it refused, or a rearm that could not even build
its order because the instrument cache had not loaded: each leaves the
harness believing in a position the venue does not have, and the pre-repair
shape recorded none of them. They now land on the existing rail-event tape
as rail `order_failure` (decisions `rejected` / `denied` /
`instrument_missing`, the desk's risk_events row rides the same hook) plus
an error line, and they fail closed: an abandoned rearm drops its phantom
pending position and latches entries until the next boot re-arms, a refused
protective leg flags the open position `protective_failed` and reports its
level. Nothing is retried and no order is invented — the trading economics
of a run are exactly what they were.
"""

from __future__ import annotations

import math
from bisect import bisect_left, bisect_right
from decimal import Decimal
from pathlib import Path

import pandas as pd

from trading.backtest.engine import BTConfig, BTResult, BarsPerYear, _metrics
from trading.bots.base import frame_scalar
from trading.funding import Settlement, funding_coverage_issue, funding_schedule

# pandas 3 keeps datetime64 in its creation unit (µs for date_range) instead
# of coercing everything to ns — every timestamp this module hands the kernel
# is nanoseconds, so conversions multiply, never assume.
_UNIT_TO_NS = {"ns": 1, "us": 1_000, "ms": 1_000_000, "s": 1_000_000_000}

TIMEFRAME_NS = {
    "1m": 60_000_000_000,
    "5m": 300_000_000_000,
    "15m": 900_000_000_000,
    "1h": 3_600_000_000_000,
    "4h": 14_400_000_000_000,
    "1d": 86_400_000_000_000,
}

TIMEFRAME_BAR_SPEC = {
    "1m": "1-MINUTE",
    "5m": "5-MINUTE",
    "15m": "15-MINUTE",
    "1h": "1-HOUR",
    "4h": "4-HOUR",
    "1d": "1-DAY",
}


def make_sim_instrument(symbol: str = "BTCUSDT", venue: str = "SIM", price_precision: int = 1, size_precision: int = 3):
    """Zero-fee perpetual on the SIM venue, margins near zero.

    Fees and slippage live in the reconstruction — a kernel that also charged
    them would double-count. Near-zero margin means the validation sizing
    (risk budget / stop distance) is never silently rejected for leverage,
    exactly as the ported engine assumes; leverage realism is a mandate
    property, not a validation parameter (design §2).
    """
    from nautilus_trader.model.currencies import BTC, USDT
    from nautilus_trader.model.identifiers import InstrumentId, Symbol, Venue
    from nautilus_trader.model.instruments import CryptoPerpetual
    from nautilus_trader.model.objects import Money, Price, Quantity

    return CryptoPerpetual(
        instrument_id=InstrumentId(symbol=Symbol(f"{symbol}-PERP"), venue=Venue(venue)),
        raw_symbol=Symbol(symbol),
        base_currency=BTC,
        quote_currency=USDT,
        settlement_currency=USDT,
        is_inverse=False,
        price_precision=price_precision,
        price_increment=Price.from_str("0." + "0" * (price_precision - 1) + "1"),
        size_precision=size_precision,
        size_increment=Quantity.from_str("0." + "0" * (size_precision - 1) + "1"),
        max_quantity=Quantity.from_str("10000.000"),
        min_quantity=Quantity.from_str("0.001"),
        max_notional=None,
        min_notional=Money(1.00, USDT),
        max_price=Price.from_str("10000000.0"),
        min_price=Price.from_str("1.0"),
        margin_init=Decimal("0.0001"),
        margin_maint=Decimal("0.00005"),
        maker_fee=Decimal(0),
        taker_fee=Decimal(0),
        ts_event=0,
        ts_init=0,
    )


def build_bars(df: pd.DataFrame, instrument, timeframe: str) -> list:
    """One Bar per frame row, direct construction (pandas 3 kills the wrangler,
    see module docstring). ts_event at the open, ts_init at the close."""
    import numpy as np
    from nautilus_trader.model.data import Bar, BarType
    from nautilus_trader.model.objects import Price, Quantity

    interval_ns = TIMEFRAME_NS[timeframe]
    spec = TIMEFRAME_BAR_SPEC[timeframe]
    bar_type = BarType.from_str(f"{instrument.id}-{spec}-LAST-EXTERNAL")
    idx_ns = df.index.asi8 * _UNIT_TO_NS[df.index.unit]  # UTC by the ingestion contract; pandas 3 resolves datetime64 in µs — asi8 is NOT nanoseconds there
    opens = df["open"].to_numpy(dtype=np.float64, copy=True)
    highs = df["high"].to_numpy(dtype=np.float64, copy=True)
    lows = df["low"].to_numpy(dtype=np.float64, copy=True)
    closes = df["close"].to_numpy(dtype=np.float64, copy=True)
    volumes = (
        df["volume"].to_numpy(dtype=np.float64, copy=True)
        if "volume" in df
        else np.ones(len(df))
    )
    pp = instrument.price_precision
    sp = instrument.size_precision
    bars = []
    for j in range(len(df)):
        ts_event = int(idx_ns[j])
        bars.append(
            Bar(
                bar_type=bar_type,
                open=Price(float(opens[j]), pp),
                high=Price(float(highs[j]), pp),
                low=Price(float(lows[j]), pp),
                close=Price(float(closes[j]), pp),
                volume=Quantity(float(max(volumes[j], 1e-9)), sp),
                ts_event=ts_event,
                ts_init=ts_event + interval_ns,
            )
        )
    return bars


def build_trade_ticks(events: pd.DataFrame, instrument) -> list:
    """Nautilus trade ticks from the certified forward-collected tape.

    The tape is already certified against venue candle counts/volumes before
    it reaches the kernel. Event order is exchange-time order; `ts_init` equals
    `ts_event` because the evidence describes when the trade happened, and the
    append-only store's collection latency is irrelevant to historical ordering.
    """
    from nautilus_trader.model.data import TradeTick
    from nautilus_trader.model.enums import AggressorSide
    from nautilus_trader.model.identifiers import TradeId

    ticks = []
    for i, row in enumerate(events.itertuples(index=False), 1):
        side = getattr(row, "side", None)
        aggressor = AggressorSide.NO_AGGRESSOR
        if side == "buyer":
            aggressor = AggressorSide.BUYER
        elif side == "seller":
            aggressor = AggressorSide.SELLER
        ts = int(getattr(row, "ts_event"))
        venue_key = getattr(row, "event_key", None)
        trade_id = str(venue_key) if venue_key else f"TICK-{i:012d}"
        if len(trade_id) > 36:
            import hashlib

            trade_id = "T" + hashlib.sha256(trade_id.encode()).hexdigest()[:35]
        ticks.append(
            TradeTick(
                instrument.id,
                instrument.make_price(float(getattr(row, "price"))),
                instrument.make_qty(float(getattr(row, "size"))),
                aggressor,
                TradeId(trade_id),
                ts,
                ts,
            )
        )
    return ticks


class ExposureBook:
    """Desk-wide open notional per instrument, updated at entry/close fill
    time — the shared fact the gross exposure cap reads. A backtest run owns
    its own instance; the desk hands ONE instance to every strategy's run
    state, which is what makes the gross cap desk-wide by construction
    (multi-symbol, design §10). Entries are keyed by client order id inside
    an instrument bucket so several bots on the same instrument net
    correctly: the cap compares TOTALS, netting is a venue concern."""

    def __init__(self):
        self._by_instrument: dict[str, dict[str, float]] = {}

    def add(self, instrument_id: str, order_id: str, notional: float) -> None:
        self._by_instrument.setdefault(instrument_id, {})[order_id] = notional

    def remove(self, instrument_id: str, order_id: str) -> None:
        bucket = self._by_instrument.get(instrument_id)
        if bucket is not None:
            bucket.pop(order_id, None)

    def instrument_notional(self, instrument_id: str) -> float:
        return sum(self._by_instrument.get(instrument_id, {}).values())

    def gross_notional(self) -> float:
        return sum(sum(bucket.values()) for bucket in self._by_instrument.values())

    def open_instruments(self) -> list[str]:
        return [instrument_id for instrument_id, bucket in self._by_instrument.items()
                if any(value > 0 for value in bucket.values())]

    def asset_class_notional(self, asset_class: str) -> float:
        from trading.risk_policy import classify_asset_class

        return sum(
            sum(bucket.values())
            for instrument_id, bucket in self._by_instrument.items()
            if classify_asset_class(instrument_id) == asset_class
        )


class HarnessRunState:
    """Everything the run records for reconstruction. One instance per run —
    two engines never share it. `realized_net` is the validation's own
    accounting: it starts at initial equity and moves by the reconstructed
    net pnl of each close, so sizing inside the kernel run uses exactly the
    equity the ported engine would have used at that moment."""

    def __init__(self, initial_equity: float, on_position_event=None, exposure_book=None,
                 manual_halt_check=None, halt_sentinel_path: str | None = None, kill_latch_check=None):
        self.fills: list[dict] = []
        self.order_meta: dict[str, dict] = {}
        self.positions: list[dict] = []
        self.realized_net = float(initial_equity)
        self.funding_schedule: list[Settlement] = []
        self.funding_cursor = 0
        self.funding_cash: list[tuple[int, float]] = []
        self.funding_ambiguous_exits = 0
        self.bar_interval_ns = 0
        # True only when the matching engine is driven by a certified complete
        # trade tape: a protective fill timestamp is then an exchange-observed
        # instant, not the close of the OHLC bar that merely contains it.
        self.exact_execution_tape = False
        # live funding (desk only): funding_feed(through_ns) returns settlements
        # newer than any it returned before; on_funding(pos, ts_ns, cash) persists
        # each booked payment. Backtests pass neither and attach the tape upfront.
        self.funding_feed = None
        self.on_funding = None
        # the veto tape: every entry the exposure caps refuse lands here with
        # its numbers — a cap that cannot explain itself is removed, not
        # trusted (design §6). Visible in run state, and the desk's veto
        # hook surfaces it further.
        self.vetoes: list[dict] = []
        self.on_veto = None
        # shared across the desk's strategies; a backtest runs its own
        self.exposure_book = exposure_book if exposure_book is not None else ExposureBook()
        # desk-wide asset-class budget (risk_policy.DeskRiskBudget) and the
        # desk equity it is measured against; the desk wires both for bots
        # with a declared risk profile, backtests pass neither
        self.desk_budget = None
        self.desk_equity = None
        # desk provenance hook: fn(event, pos_dict) called synchronously when
        # a position's entry fills ("entry") and when it settles ("close").
        # Backtests pass nothing — the reconstruction reads state wholesale.
        self.on_position_event = on_position_event
        # feed-health hook: fn() called once per bar close, before any
        # evaluation. The desk uses it for wall-clock staleness detection;
        # backtests pass nothing — every bar arrives by construction.
        self.on_bar_processed = None
        # command-execution evidence for replay pacing: every order the
        # harness submits has its client id in order_meta before submission;
        # the event hooks (fill, accept, reject, cancel, expire) move each id
        # to adjudicated. Cancels target orders whose ids are ALREADY
        # adjudicated (resting protective brackets), so they are tracked
        # separately in pending_cancel_ids from submission until the
        # canceled/rejected event lands — otherwise the cancel traveling the
        # async chain is invisible to the gate and the resting order can
        # still fill intrabar while its cancel is in flight.
        self.adjudicated_order_ids: set[str] = set()
        self.pending_cancel_ids: set[str] = set()
        # Layer-0 external halts (design §6, trading/rails.py): the persisted
        # manual kill-switch row and the Layer-4 halt sentinel file. Both are
        # checked at entry-evaluation cadence (the sentinel also at rearm
        # submission); None means the check does not exist — backtests pass
        # nothing, the desk wires the database row and the sentinel path.
        self.manual_halt_check = manual_halt_check
        self.halt_sentinel_path = halt_sentinel_path
        self.entry_freeze_path: Path | None = None
        # the persisted per-bot drawdown-kill latch (kv `kill_tripped/<bot>`,
        # desk-wired; negative-control defect 2, 2026-11-28): consulted at
        # entry cadence ONLY while the in-memory latch says tripped, so the
        # operator's reset_kill_state releases the running rail without a
        # restart — paper.py:756's discipline on the kernel path. Tri-state:
        # True/False answers the latch; None (row absent) means no trip was
        # ever persisted and never releases — a failed persist must not read
        # as a reset. Fail-closed: a check that errors cannot unlatch.
        self.kill_latch_check = kill_latch_check
        # rail firing tape: non-veto firings (trip, breach, cooldown start,
        # halt observations) land here; entry-blocking firings land in
        # `vetoes` alongside the sizing vetoes so one tape explains every
        self.rail_events: list[dict] = []
        self.on_rail_event = None
        # signal recording hook (M3 acceptance: every signal recorded
        # including rejections): fn(record_dict) called synchronously for
        # every non-None emission the strategy produced, AFTER the bar's
        # action logic, with the outcome and — for entered/vetoed emissions —
        # the sizing chain. The desk persists a `signals` row; backtests pass
        # nothing — the reconstruction does not need per-bar emission tapes.
        self.on_signal = None
        # rail high-water seam (2026-11-28, desk equity reconstruction): the
        # RailBook's peak moves INSIDE mark()/settle() arithmetic with no
        # event of its own, but the peak is rail truth a restart must
        # reconstruct — without it the rebooted book measures drawdown from
        # a peak the process invented, and the restart is again a quiet risk
        # reset. fn(peak) fires synchronously exactly when the peak CHANGES
        # (including downward re-baselines at an operator reset); the desk
        # persists it, backtests pass nothing.
        self.on_rail_highwater = None
        # the run's RailBook, built by the strategy class at init — attached
        # here so the desk can snapshot rail state per bot
        self.rails = None
    def order_chain_drained(self) -> bool:
        """Every submitted order has reached a terminal-ish state — fill,
        acceptance, rejection or cancel — and no cancel command is still
        traveling the async chain."""
        return not self.pending_cancel_ids and all(oid in self.adjudicated_order_ids for oid in self.order_meta)


def _narrow_signal_frame(df: pd.DataFrame, strategy) -> pd.DataFrame:
    columns = getattr(strategy, "signal_columns", None)
    if columns is None:
        return df
    required = list(dict.fromkeys(("open", "high", "low", "close", "volume", "atr_pct", *columns)))
    missing = [column for column in required if column not in df.columns]
    if missing:
        raise ValueError(f"{getattr(strategy, 'name', type(strategy).__name__)} signal columns missing from the frame: {missing}")
    wanted = set(required)
    wanted.update(column for column in getattr(strategy, "optional_signal_columns", ()) if column in df.columns)
    out = df.loc[:, [column for column in df.columns if column in wanted]]
    out.attrs.update(df.attrs)
    return out


def _frame_prefix(df: pd.DataFrame, count: int) -> pd.DataFrame:
    """Return the causal row prefix with the same data-sharing semantics as iloc.

    The kernel pays this slice once per signal bar. pandas' public path spends
    a large fraction of it deep-copying metadata rather than describing the
    row view; the block-manager path below produces the same rows/index and
    the same read-only shared blocks, then copies the attrs mapping shallowly
    (the frame carries immutable provenance strings by contract). Any pandas
    internals surprise falls back to the exact public implementation.
    """
    try:
        mgr = df._mgr.get_slice(slice(0, count), axis=1)
        out = df._constructor_from_mgr(mgr, axes=mgr.axes)
        out.attrs.update(df.attrs)
        return out
    except (AttributeError, TypeError, ValueError, IndexError):
        return df.iloc[:count]


class StaticFrame:
    """Frame source for backtests — behaves incrementally, exactly like the
    desk's IncrementalFrame: each closed bar uncovers one more row of the
    precomputed feature frame, never the whole thing. A backtest is therefore
    a fast-forward of the live tape, not a different data shape, and the
    strategy's evaluation logic is identical in both contexts by construction
    (design: same wrapper, both contexts).

    Rows arrive keyed by the bar's ts_event (bar-open stamp, the harness
    convention from build_bars) so position i of the visible frame is global
    bar i — the contract the signal cutoff relies on.
    """

    def __init__(self, df: pd.DataFrame):
        self._full = df
        self._open_ns = list(df.index.asi8 * _UNIT_TO_NS[df.index.unit])
        self._n = 0

    def on_bar_close(self, bar) -> None:
        if self._n < len(self._full) and int(bar.ts_event) == self._open_ns[self._n]:
            self._n += 1
        # a bar that doesn't match the next expected open is not ours to
        # reveal — silently skipping is correct for the backtest's single,
        # ordered stream and never masks a live-feed gap, which is the
        # desk's concern, not this class's

    def frame_upto(self, count: int) -> pd.DataFrame:
        return _frame_prefix(self._full, count)

    def frame(self) -> pd.DataFrame:
        return self.frame_upto(self._n)

    def __len__(self) -> int:
        return self._n

class FineExecutionFrame:
    """Dual-stream frame source: coarse SIGNAL rows revealed by the fine
    EXECUTION tape — the fine stream is the only one the kernel streams,
    so a coarse row can never be visible before a fine close has proven
    its bar complete.

    Reveal rule: coarse row n closes at coarse_open[n] + signal_interval;
    it becomes visible at the first fine close at or after that instant.
    With exact grid alignment (validated below) and a gapless fine tape
    the revealing close IS the coarse close — entries fill at exactly the
    instant the single-stream harness would have filled them. Fine gaps
    defer the reveal to the next existing close: later than truth, never
    earlier, and each deferred row is counted in `late_reveals` because a
    late signal is a degraded validation the audit must see. Rows the fine
    stream jumps past in one bar reveal together; the evaluation then
    reads the latest one, exactly the freeze a single-stream gap produces.

    The fine side is a plain StaticFrame — same exact-open-match reveal,
    same freeze-after-gap as the single-stream backtest — and it exists
    for the cost curve only: `_bar_slip_bps` needs the fine bar's own
    range, and reading it off the coarse frame would price fine fills
    with coarse stress. Signals never see it; `frame()` returns the
    coarse frame in both modes, one definition.

    Validation is input-misuse strictness, not data certification: the
    caller owns slicing, and a frame pair that cannot express the model
    (exec not strictly finer, grids misaligned, exec tape not covering
    the signal window) is a programming error — it raises here rather
    than degrade a validation silently. Coverage violations are ValueError
    for the same reason the shape errors are: unlike a missing funding
    tape (a property of the world, certified fail-closed), an exec tape
    that stops short is a wiring mistake the caller can always fix.
    """

    def __init__(self, signal_df: pd.DataFrame, exec_df: pd.DataFrame,
                 signal_timeframe: str, exec_timeframe: str):
        import numpy as np

        if exec_timeframe not in TIMEFRAME_NS:
            raise ValueError(f"unknown exec timeframe {exec_timeframe!r}")
        self._signal_interval = TIMEFRAME_NS[signal_timeframe]
        self._exec_interval = TIMEFRAME_NS[exec_timeframe]
        if self._exec_interval >= self._signal_interval:
            raise ValueError(
                "exec timeframe must be strictly finer than the signal "
                f"timeframe — {exec_timeframe} is not finer than {signal_timeframe}"
            )
        if signal_df.empty or exec_df.empty:
            raise ValueError("exec and signal frames must both be non-empty")
        missing = [c for c in ("open", "high", "low", "close") if c not in exec_df.columns]
        if missing:
            raise ValueError(f"exec frame lacks OHLC columns: {missing}")
        for key in ("venue", "instrument_type"):
            sig_val, exec_val = signal_df.attrs.get(key), exec_df.attrs.get(key)
            if sig_val is not None and exec_val is not None and sig_val != exec_val:
                raise ValueError(
                    f"exec frame {key} {exec_val!r} does not match the signal "
                    f"frame's {sig_val!r} — execution prices must be the same tape"
                )
        sig_opens = signal_df.index.asi8 * _UNIT_TO_NS[signal_df.index.unit]
        exec_opens = exec_df.index.asi8 * _UNIT_TO_NS[exec_df.index.unit]
        if (np.diff(sig_opens) <= 0).any() or (np.diff(exec_opens) <= 0).any():
            raise ValueError("signal and exec frames need strictly increasing indexes")
        if int(exec_opens[0]) > int(sig_opens[0]):
            raise ValueError(
                "exec tape starts after the signal window's first open — "
                "the model fills entries at coarse closes, so the exec tape "
                "must span every coarse bar in the window; slice the pair "
                "from the same origin"
            )
        if int(exec_opens[-1]) + self._exec_interval < int(sig_opens[-1]) + self._signal_interval:
            raise ValueError(
                "exec tape ends before the signal window's last close — "
                "positions could never exit there and the final coarse bar "
                "would never reveal; slice the pair coherently"
            )
        # grid alignment: every signal open must sit exactly on the exec
        # grid anchored at the first exec open — the property that makes a
        # coarse close coincide with a fine close, so coarse-completion
        # fills keep the single-stream instants instead of drifting late
        if ((sig_opens - int(exec_opens[0])) % self._exec_interval != 0).any():
            raise ValueError(
                "signal bar opens are not aligned to the exec grid — coarse "
                "closes would never be fine closes and every entry would "
                "fill late by construction"
            )
        self.exec_gaps = int((np.diff(exec_opens) != self._exec_interval).sum())
        self._full = signal_df
        self._closes = [int(o) + self._signal_interval for o in sig_opens]
        self._n = 0
        self.late_reveals = 0
        self.signal_bar_revealed = False
        self._exec_source = StaticFrame(exec_df)

    def on_bar_close(self, bar) -> None:
        close_ns = max(int(bar.ts_event), int(bar.ts_init))
        self._exec_source.on_bar_close(bar)
        revealed = False
        while self._n < len(self._closes) and self._closes[self._n] <= close_ns:
            if self._closes[self._n] < close_ns:
                self.late_reveals += 1
            self._n += 1
            revealed = True
        self.signal_bar_revealed = revealed

    def frame_upto(self, count: int) -> pd.DataFrame:
        return _frame_prefix(self._full, count)

    def frame(self) -> pd.DataFrame:
        return self.frame_upto(self._n)

    def __len__(self) -> int:
        return self._n

    def cost_frame(self) -> pd.DataFrame:
        return self._exec_source.frame()

def _make_strategy_class():
    """The nautilus Strategy subclass — built once per process because the
    kernel imports cost 1-2 s, never per bar."""
    from nautilus_trader.trading.strategy import Strategy

    class KernelHarnessStrategy(Strategy):
        """Evaluates the pure strategy one bar behind the just-closed
        bar and executes the reconstruction's model:

        - on_bar for bar k evaluates signal(k-1) on the frame truncated at
          k-1 — structural anti-lookahead, the same guarantee the pandas
          harness gives the ported engine
        - entries and flat/timeout exits are market orders filling at
          close(k) — the kernel's only unambiguous bar fill, strictly after
          every bar the strategy saw
        - protective stop/tp are an OCO bracket resting from the entry's
          submission, filled intrabar by the kernel at exact stop/tp prices,
          or at the open when a bar gaps through (measured in probe2)
        - the timeout mirrors the ported engine's counting: a position
          signaled at bar k is force-closed at close of bar k + max_bars
        - sizing uses the reconstruction's net realized equity, tracked
          inside the run, not kernel cash — the kernel is zero-fee, the
          validation's equity is not
        """

        def __init__(self, config):
            super().__init__(config)
            from nautilus_trader.model.identifiers import InstrumentId

            self.instrument_id = InstrumentId.from_str(config.instrument_id)
            self._k = -1
            self._state: HarnessRunState = config.harness_state
            self._frame_source = config.frame_source
            self._strategy = config.pure_strategy
            self._cfg: BTConfig = config.bt_config
            self._open_pos: dict | None = None
            self._last_close = 0.0
            self._last_bar_volume = 0.0
            # epoch seconds of the last bar CLOSE (test bars stamp ts_event at
            # the open, binance bars at the close — max() is the close in both,
            # see _on_bar); the rails measure cooldowns and UTC days on it, so
            # backtests and paper run the identical clock: the tape's, never
            # the wall's
            self._last_bar_close_s = 0.0
            self._rearm_halt_notified = False
            # the fail-closed latch for a rearm the venue never accepted (see
            # _abandon_rearm): entries stop while the kernel's position state
            # is unknown, and the firing that set it is the explanation
            self._order_failure = None
            from trading.rails import RailBook

            self._rails = RailBook(
                config.bt_config.initial_equity,
                killswitch_dd_pct=config.bt_config.killswitch_dd_pct,
                daily_loss_pct=config.bt_config.daily_loss_pct,
                loss_streak_max=config.bt_config.loss_streak_max,
                cooldown_hours=config.bt_config.cooldown_hours,
                flatten_on_kill=config.bt_config.flatten_on_kill,
            )
            self._state.rails = self._rails

        def on_start(self):
            from nautilus_trader.model.data import BarType

            spec = self.config.bar_spec
            self.subscribe_bars(BarType.from_str(f"{self.instrument_id}-{spec}-LAST-EXTERNAL"))

        def on_bar(self, bar):
            # _k counts COMPLETED bars, never started ones: the replay gate
            # reads _k to decide emission, and incrementing at the top here
            # opens the gate while the signal evaluation below is still
            # running — the next bar's quote then reaches the book before the
            # orders this bar submits clear the async command chain, filling
            # them one bar late (measured 2026-11-25 in the live-node parity
            # runs: entry fills at close(k+1) instead of close(k)).
            try:
                self._on_bar(bar)
            finally:
                self._k += 1

        def _on_bar(self, bar):
            # a rearm left unsubmitted at boot goes out now: the market exists
            # (a bar closed), so the order is no longer rejected on sight
            pending_rearm = getattr(self, "_pending_rearm", None)
            if pending_rearm is not None:
                # the halt sentinel outranks even restart repair: re-arming is
                # a market entry, and entries do not happen while the file
                # exists. The position stays pending and retries every bar —
                # protective repair is deferred, never cancelled.
                if self._halt_sentinel_present():
                    if not self._rearm_halt_notified:
                        self._rearm_halt_notified = True
                        self._emit_rail_event(
                            "halt_sentinel",
                            "rearm_deferred",
                            {"path": self._state.halt_sentinel_path, "ledger_row_id": pending_rearm["pos"].get("ledger_row_id")},
                            max(int(bar.ts_event), int(bar.ts_init)) / 1e9,
                        )
                        self.log.error("halt sentinel present — re-arm deferred until it clears")
                else:
                    from nautilus_trader.model.enums import TimeInForce

                    instrument = self.cache.instrument(self.instrument_id)
                    if instrument is None:
                        # the provider answered too late (or never): no order
                        # can be built, and the old shape raised on the None
                        # instrument inside on_bar — a dead bar handler with
                        # no evidence. Fail closed and say so instead.
                        self._abandon_rearm(
                            "instrument_missing",
                            {
                                "ledger_row_id": pending_rearm["pos"].get("ledger_row_id"),
                                "side": pending_rearm["meta"]["side"],
                                "qty": pending_rearm["qty"],
                                "instrument": str(self.instrument_id),
                            },
                        )
                    else:
                        order = self.order_factory.market(
                            self.instrument_id,
                            pending_rearm["order_side"],
                            instrument.make_qty(pending_rearm["qty"]),
                            time_in_force=TimeInForce.GTC,
                        )
                        self._state.order_meta[str(order.client_order_id)] = pending_rearm["meta"]
                        pending_rearm["pos"]["entry_order_id"] = str(order.client_order_id)
                        self._pending_rearm = None
                        self._rearm_halt_notified = False
                        self.submit_order(order)
            # the bar that closed is pushed into the frame source BEFORE any
            # evaluation — ordering is structural, never subscription luck
            accepted = self._frame_source.on_bar_close(bar)
            if accepted is False:
                return
            if self._state.on_bar_processed is not None:
                self._state.on_bar_processed()
            # close of the just-closed bar, kept for bracket anchoring — in
            # the backtest this equals the frame row's close because bars
            # derive from the frame; in paper it is the live close. One
            # definition, both contexts.
            bar_close = float(bar.close)
            bar_volume = float(bar.volume)
            if not math.isfinite(bar_close) or bar_close <= 0:
                return
            self._last_close = bar_close
            self._last_bar_volume = bar_volume if math.isfinite(bar_volume) and bar_volume >= 0 else 0.0
            # bar-close epoch seconds: test/replay bars stamp ts_event at the
            # open and ts_init at the close, binance kline bars stamp both at
            # the close — max() is the close in every context, one clock for
            # the rails in backtest and paper alike
            close_ns = max(int(bar.ts_event), int(bar.ts_init))
            self._last_bar_close_s = close_ns / 1e9
            if self._state.funding_schedule or self._state.funding_feed is not None:
                self._advance_funding(close_ns)
            cfg = self._cfg
            # the universal bar index: the just-closed bar's POSITION in the
            # visible frame. Identical arithmetic in both contexts — in the
            # backtest the frame grows one row per bar exactly like the live
            # tape, so k is the same number here and in production.
            k = len(self._frame_source) - 1
            if k < 1:
                return  # nothing precedes the first bar; no signal can exist

            # dual-stream cadence (fine execution, 2026-11-28): most fine
            # bars reveal no coarse row, and the signal clock — rails
            # marking, exits, entries, the emission tape — ticks at coarse
            # completions only. The flag lives on the frame source; the
            # single-stream sources (StaticFrame, the desk's
            # IncrementalFrame) lack it and default True, which reproduces
            # the historical every-bar cadence exactly. What never gates on
            # the clock: the funding advance above and the kill-flatten
            # guard — protection the market is owed does not wait for a
            # coarse bar to complete.
            if not getattr(self._frame_source, "signal_bar_revealed", True):
                self._kill_flatten_guard()
                return

            # mark-to-market rails (F-4, 2026-11-27): the open position is
            # valued at THIS bar's close and the rails evaluate the marked
            # equity before any exit/entry decision below. Unrealized uses
            # the raw entry-fill price (fees are settle-time reconstruction
            # — an approximation of bps against the truth that an underwater
            # position must move the rails, and the same quantity paper
            # measures). A trip event with flattened: true means the harness
            # owes the market a flatten: the position is force-closed at this
            # same bar close, timeout fill semantics. The guard runs whenever
            # the kill is tripped — not only on the tripping bar — because a
            # close that failed to fill owes the next bar the same flatten.
            unrealized = 0.0
            pos_open = self._open_pos is not None and not self._open_pos.get("pending") and self._open_pos.get("entry_fill") is not None
            if pos_open:
                entry_raw = self._open_pos["entry_fill"]["price"]
                direction = 1 if self._open_pos["side"] == "long" else -1
                unrealized = (self._last_close - entry_raw) * self._open_pos["qty"] * direction
            for event in self._rails.mark(self._last_bar_close_s, self._state.realized_net, unrealized, pos_open):
                self._emit_rail_event(event["rail"], event["decision"], event["inputs"], event["ts"])
                self.log.warning(f"rail {event['decision']}: {event['rail']} {event['inputs']}")
            self._kill_flatten_guard()
            self._report_rail_highwater()

            sig_bar = k - 1
            # Keep the fill bar outside the strategy frame in paper and replay.
            signal_frame = self._frame_source.frame_upto(sig_bar + 1)
            sig = self._strategy.signal(sig_bar, signal_frame)

            # outcome bookkeeping for the signal recording seam: one closed
            # vocabulary (trading/models.py SignalRecord documents the words);
            # details carries the sizing chain for entered/vetoed emissions
            outcome = None
            details: dict = {}

            # exits beat entries, as in the ported loop: flat signal first,
            # then timeout, never both in one bar
            if self._open_pos is not None and not self._open_pos.get("pending"):
                if sig is not None and sig.side == "flat":
                    self._close_market("signal_exit")
                    outcome = "exited"
                elif (
                    cfg.max_bars_in_trade
                    and k - self._open_pos["signal_bar"] >= cfg.max_bars_in_trade
                ):
                    self._close_market("timeout")

            if sig is not None and sig.side in ("long", "short"):
                # the outcome vocabulary is closed and every branch is one of
                # its words — a signal that becomes nothing is recorded as
                # WHY it became nothing, which is the rejection the M3
                # acceptance line demands visible
                if self._open_pos is not None:
                    outcome = "in_position"
                elif sig.confidence < cfg.confidence_min:
                    outcome = "below_confidence"
                else:
                    atr_pct = float(frame_scalar(signal_frame, "atr_pct", sig_bar))
                    atr_abs = atr_pct * float(frame_scalar(signal_frame, "close", sig_bar))
                    if not math.isfinite(atr_abs) or atr_pct <= 0 or atr_abs <= 0:
                        outcome = "no_atr"
                    else:
                        entry = self._enter(sig.side, sig.confidence, sig.stop_atr, sig.tp_rr, sig_bar, atr_abs)
                        outcome = entry["outcome"]
                        details = entry["details"]
            elif sig is not None and sig.side == "flat" and outcome is None:
                # a flat emission with nothing to close: still a signal, and
                # its no-op-ness is the honest outcome, never invisibility
                outcome = "flat_noop"

            if sig is not None and outcome is not None and self._state.on_signal is not None:
                record = {
                    "bar_time": signal_frame.index[sig_bar].to_pydatetime() if len(signal_frame) > sig_bar >= 0 else None,
                    "side": sig.side,
                    "confidence": float(sig.confidence),
                    "outcome": outcome,
                    "details": details,
                }
                try:
                    self._state.on_signal(record)
                except Exception:
                    self.log.exception("signal hook failed — the emission stays in kernel memory only")
        def _kill_flatten_guard(self) -> None:
            """The flatten the kill-switch owes the market. Runs whenever the
            kill is tripped — not only on the tripping bar — because a close
            that failed to fill owes the next bar the same flatten, and in a
            dual-stream run the next bar is a FINE bar: protection does not
            wait for a coarse completion. Fill semantics are timeout's — a
            market order at the current bar close."""
            if (
                self._rails.flatten_on_kill
                and self._rails.kill_tripped
                and self._open_pos is not None
                and not self._open_pos.get("pending")
                and self._open_pos.get("exit_order_id") is None
            ):
                self.log.error("kill-switch flatten — force-closing at bar close")
                self._close_market("kill_flatten")
        def rearm(
            self,
            *,
            side: str,
            qty: float,
            stop_loss: float,
            take_profit: float,
            confidence: float,
            signal_time,
            ledger_row_id: int,
            entry_price: float = 0.0,
            entry_ts_event: int = 0,
            funding_pnl: float = 0.0,
        ) -> None:
            """Re-arm an open position the DB says survived a restart. The
            kernel starts flat, so this is a market re-entry tagged 'rearm' —
            excluded from trade economics, which keep the ORIGINAL entry —
            followed by the original protective levels as a fresh OCO pair.

            signal_bar is re-derived from the frame: the bar whose timestamp
            is the signal bar's own. If the seeded history doesn't reach back
            that far, the position times out at the first opportunity — an
            honestly unknowable age, never a silently reset clock.

            Resolve the instrument at submission: the provider may still be
            seeding its cache during boot.
            """
            from nautilus_trader.model.enums import OrderSide

            order_side = OrderSide.BUY if side == "long" else OrderSide.SELL
            meta = {
                "side": side,
                "signal_bar": -1,  # resolved when the rearm fills
                "qty": qty,
                "confidence": confidence,
                "role": "rearm",
            }
            pos = {
                **{k: meta[k] for k in ("side", "qty", "confidence")},
                "signal_bar": -1,
                "signal_time": signal_time,
                "stop_loss": stop_loss,
                "take_profit": take_profit,
                "ledger_row_id": ledger_row_id,
                "pending": True,
                "rearmed": True,
                "child_order_ids": [],
                # economics anchor: the ORIGINAL entry, not the rearm print —
                # written when the rearm fills, from the DB row the worker kept
                "original_entry_price": entry_price,
                # the cost lookup keys on the fill's own bar — that bar is the
                # ORIGINAL entry's, so the original fill time rides alongside
                # the original price; the rearm print's bar never enters cost
                "original_entry_ts_event": entry_ts_event,
                # funding already booked before the restart; the trade row owes it
                "funding_pnl": funding_pnl,
            }
            # the rearm order is NOT submitted here: rearm runs at boot,
            # before the first quote exists, and every venue rejects a market
            # order into a marketless book. The order goes out on the first
            # bar close, when the market measurably exists — same entry class
            # as every other market order this harness ever submits.
            self._pending_rearm = {
                "order_side": order_side,
                "qty": qty,
                "meta": meta,
                "pos": pos,
            }
            self._open_pos = pos

        # -- rails (design §6 layer 0) --------------------------------------

        def _halt_sentinel_present(self) -> bool:
            """Layer 4: the sentinel file's EXISTENCE is the halt — content is
            never read, so a corrupt file halts exactly like a sound one."""
            import os

            path = self._state.halt_sentinel_path
            return bool(path) and os.path.exists(path)

        def _emit_rail_event(self, rail: str, decision: str, inputs: dict, ts: float) -> None:
            event = {"rail": rail, "decision": decision, "inputs": inputs, "ts": ts}
            self._state.rail_events.append(event)
            if self._state.on_rail_event is not None:
                try:
                    self._state.on_rail_event(event)
                except Exception:
                    self.log.exception("rail event hook failed — event kept in run state")

        def _report_order_failure(self, decision: str, inputs: dict) -> dict:
            """An order the venue never accepted is a risk fact, not a no-op
            (P0, 2026-12-12). The firing rides the existing risk-event tape
            (rail `order_failure`, so the desk writes its risk_events row with
            no new write path), and the error line is the operator's visible
            diagnostic where no desk hook exists — a backtest."""
            self._emit_rail_event("order_failure", decision, inputs, self._last_bar_close_s)
            self.log.error(f"order {decision} — {inputs}")
            return {"decision": decision, **inputs}

        def _abandon_rearm(self, decision: str, inputs: dict) -> None:
            """A rearm that never became exposure. Fail closed: the kernel is
            flat while the desk's ledger row is unreconciled, so a new entry
            here would stack exposure on a position this process cannot see —
            the latch vetoes every entry until the next boot re-arms (a
            restart, not a retry; nothing is resubmitted here). The phantom
            pending position is dropped because the kernel never opened it,
            and no trade is invented: the rearm's economics never existed."""
            self._order_failure = self._report_order_failure(decision, inputs)
            self._pending_rearm = None
            self._open_pos = None

        def _report_rail_highwater(self) -> None:
            """The rail peak is rail truth a restart must reconstruct
            (HarnessRunState.on_rail_highwater documents why), and it moves
            silently inside the RailBook arithmetic — this is the one place
            the movement becomes visible. Fires on CHANGE only, so a flat
            market costs nothing, a rising one pays one cheap hook call per
            new high-water, and an operator reset's downward re-baseline
            reports exactly like a rise (the persisted peak must follow the
            reset or the next boot would silently un-reset the budget).
            Hook failure discipline like every seam here: the kernel's truth
            is in memory and correct; the log is the evidence."""
            hook = self._state.on_rail_highwater
            if hook is None:
                return
            peak = self._rails.peak_equity
            if peak == getattr(self, "_hw_reported", None):
                return
            self._hw_reported = peak
            try:
                hook(peak)
            except Exception:
                self.log.exception("rail high-water hook failed — restart reconstruction loses this peak move")

        def _veto_entry(self, veto: dict) -> None:
            """One tape for every refused entry: sizing vetoes (slice 3) and
            rail vetoes share the veto stream, so 'why didn't it trade' has
            exactly one answer surface. The desk's on_veto hook persists a
            risk_events row with the inputs — the explanation IS the row."""
            veto.setdefault("tape_ts", self._last_bar_close_s)
            self._state.vetoes.append(veto)
            self.log.warning(f"entry vetoed: {veto.get('reason')} {veto}")
            if self._state.on_veto is not None:
                self._state.on_veto(veto)

        def entry_freeze(self) -> str | None:
            path = self._state.entry_freeze_path
            if path is None:
                return None
            try:
                path.lstat()
            except FileNotFoundError:
                return None
            except OSError:
                return "entry_freeze_unreadable"
            return "entry_freeze"

        def _rail_entry_verdict(self, side_str: str, sig_bar: int) -> dict | None:
            """Layer-0 external halts + the RailBook verdict, evaluated BEFORE
            any sizing arithmetic (design §6: rails precede the order's
            existence). Returns the veto payload, or None when entries flow.
            Ordering: sentinel, manual kill-switch, then the in-run rails —
            the most external and most terminal rails explain themselves
            first."""
            iid = str(self.instrument_id)
            base = {"instrument": iid, "side": side_str, "signal_bar": sig_bar,
                    "equity": self._rails.last_marked}
            if self._halt_sentinel_present():
                return {**base, "rail": "halt_sentinel", "reason": "halt_sentinel",
                        "inputs": {"path": self._state.halt_sentinel_path}}
            if reason := self.entry_freeze():
                return {**base, "rail": "entry_freeze", "reason": reason, "inputs": {}}
            check = self._state.manual_halt_check
            if check is not None:
                # fail-CLOSED: a manual kill-switch whose state cannot be read
                # is a kill-switch that says no — the alternative is trading
                # blind against a switch the operator may have thrown
                try:
                    tripped = bool(check())
                    error = None
                except Exception as exc:  # noqa: BLE001 — the failure IS the verdict
                    tripped, error = True, repr(exc)
                if tripped:
                    inputs = {"source": "persisted __killswitch row"}
                    if error is not None:
                        inputs["check_error"] = error
                    return {**base, "rail": "manual_killswitch", "reason": "manual_killswitch",
                            "inputs": inputs}
            latch = self._state.kill_latch_check
            if latch is not None and self._rails.kill_tripped:
                # the operator's un-kill, observed in-process at entry
                # cadence: the persisted latch cleared, so the rail releases
                # and re-baselines (rails.py release_trip documents why the
                # re-baseline is part of the reset's meaning). Only an
                # explicit False releases — a missing row (None: no persist
                # ever landed) or a read error leave the latch tripped,
                # because a trip whose persistence failed must never read as
                # a reset. One consult per attempted entry while tripped —
                # microseconds of SQLite against the alternative (entries
                # staying blocked until a restart the operator never ordered).
                try:
                    persisted = latch()
                except Exception:  # noqa: BLE001 — cannot read is cannot release
                    persisted = True
                if persisted is False:
                    inputs = self._rails.release_trip()
                    self.log.error(f"kill-switch latch cleared by operator reset — rail released, peak re-baselined to {inputs['peak_equity']}")
                    self._emit_rail_event("kill_switch_drawdown", "cleared", inputs, self._last_bar_close_s)
                    self._report_rail_highwater()
            verdict = self._rails.entry_verdict(self._last_bar_close_s)
            if verdict is not None:
                return {**base, **verdict}
            return None

        # -- execution ------------------------------------------------------

        def _enter(
            self,
            side_str: str,
            confidence: float,
            stop_atr: float,
            tp_rr: float,
            sig_bar: int,
            atr_abs: float,
        ):
            from nautilus_trader.model.enums import ContingencyType, OrderSide, TimeInForce

            # an unresolved order failure outranks the rails (P0, 2026-12-12):
            # the kernel's position state is unknown — a rearm the venue never
            # accepted, or an instrument the cache has not loaded — and a rail
            # can only judge a book it can see. The veto rides the existing
            # tape, so "why didn't it trade" keeps one answer surface.
            failure = self._order_failure
            if failure is not None:
                veto = {
                    "rail": "order_failure",
                    "reason": failure["decision"],
                    "inputs": dict(failure),
                    "instrument": str(self.instrument_id),
                    "side": side_str,
                    "signal_bar": sig_bar,
                }
                self._veto_entry(veto)
                return {"outcome": "veto:order_failure", "details": veto}

            # Layer 0 before sizing (design §6): the rails speak first — an
            # entry a rail refuses never becomes a quantity at all, and the
            # veto carries the rail's inputs as its explanation.
            rail_veto = self._rail_entry_verdict(side_str, sig_bar)
            if rail_veto is not None:
                self._veto_entry(rail_veto)
                return {"outcome": "veto:" + str(rail_veto.get("rail", rail_veto.get("reason", "rail"))), "details": rail_veto}

            close_k = self._last_close
            stop_dist = stop_atr * atr_abs
            # three logged sizing stages (design D10), arithmetic only:
            #  1. risk budget: realized validation equity x risk_per_trade —
            #     the only leverage-free risk input
            #  2. approved leverage: a CONSTANT per-strategy multiplier (the
            #     mandate property). Confidence NEVER appears here — it is a
            #     gate (confidence_min), not a size input.
            #  3. hard caps: per-symbol and gross exposure vs equity. A
            #     breach VETOES the entry with a recorded reason — caps are
            #     hard, never a quiet resize.
            risk_amount = self._state.realized_net * self._cfg.risk_per_trade
            qty_raw = self._cfg.leverage * risk_amount / stop_dist
            liquidity_cap = None
            if self._cfg.max_participation > 0 and self._last_bar_volume > 0 and close_k > 0:
                cap_notional = close_k * self._last_bar_volume * self._cfg.max_participation
                liquidity_cap = cap_notional
                qty_raw = min(qty_raw, cap_notional / close_k)
            instrument = self.cache.instrument(self.instrument_id)
            if instrument is None:
                veto = {"reason": "instrument_missing", "instrument": str(self.instrument_id)}
                self._veto_entry(veto)
                return {"outcome": "veto:instrument_missing", "details": veto}
            try:
                qty = float(instrument.make_qty(qty_raw).as_decimal())
            except ValueError:
                # nautilus raises when rounding collapses the quantity to
                # zero — that is the qty_zero outcome, not a crash: the
                # vocabulary is closed and every entry answers in its words
                qty = 0.0
            if qty <= 0:
                return {"outcome": "qty_zero", "details": {"qty_raw": qty_raw, "risk_amount": risk_amount,
                                                             "stop_dist": stop_dist, "liquidity_cap": liquidity_cap}}

            equity = self._state.realized_net
            notional = qty * close_k
            book = self._state.exposure_book
            iid = str(self.instrument_id)
            cap_breach = None
            if equity <= 0:
                cap_breach = "equity_nonpositive"
            elif notional + book.instrument_notional(iid) > equity * self._cfg.max_symbol_exposure:
                cap_breach = "symbol_exposure_cap"
            elif notional + book.gross_notional() > equity * self._cfg.max_gross_exposure:
                cap_breach = "gross_exposure_cap"
            if cap_breach is not None:
                veto = {
                    "reason": cap_breach,
                    "instrument": iid,
                    "side": side_str,
                    "notional": notional,
                    "equity": equity,
                    "symbol_notional_open": book.instrument_notional(iid),
                    "gross_notional_open": book.gross_notional(),
                    "symbol_cap": self._cfg.max_symbol_exposure,
                    "gross_cap": self._cfg.max_gross_exposure,
                    "signal_bar": sig_bar,
                }
                self._veto_entry(veto)
                return {"outcome": "veto:" + cap_breach, "details": veto}
            desk_budget = self._state.desk_budget
            if desk_budget is not None:
                desk_equity = self._state.desk_equity() if self._state.desk_equity else equity
                veto = desk_budget.verdict(book, iid, notional, desk_equity)
                if veto is not None:
                    veto.update(side=side_str, signal_bar=sig_bar)
                    self._veto_entry(veto)
                    return {"outcome": "veto:" + veto["reason"], "details": veto}

            if side_str == "long":
                stop_price = close_k - stop_dist
                tp_price = close_k + stop_dist * tp_rr
                side = OrderSide.BUY
            else:
                stop_price = close_k + stop_dist
                tp_price = close_k - stop_dist * tp_rr
                side = OrderSide.SELL

            q = instrument.make_qty(qty)
            # The entry goes alone; the stop/take-profit pair is submitted in
            # on_order_filled once the venue position exists. Three reasons,
            # all measured:
            #  1. order_factory.bracket hardcodes reduce_only=True on the
            #     children — on a live execution path the children process
            #     BEFORE the entry fill is applied to the cache, see no
            #     position, and reject (the backtest's synchronous cascade
            #     hides this entirely).
            #  2. Submitting protective orders after the entry fill is what
            #     the production venue flow does anyway — the backtest/live
            #     parity this file exists for demands one behavior, and the
            #     live one is the honest reference.
            #  3. The OCO sibling discipline is manual in
            #     _cancel_sibling_protective either way.
            entry_order = self.order_factory.market(
                self.instrument_id,
                side,
                q,
                time_in_force=TimeInForce.GTC,
            )
            meta = {
                "side": side_str,
                "signal_bar": sig_bar,
                "qty": qty,
                "confidence": confidence,
            }
            pos = {
                **meta,
                "pending": True,
                # the signal bar's own timestamp — restart bookkeeping re-
                # derives bar indices from it across processes, never from
                # frame positions, which are meaningless once the process dies
                "signal_time": self._frame_source.frame().index[sig_bar].to_pydatetime()
                if len(self._frame_source.frame()) > sig_bar >= 0
                else None,
                "stop_loss": stop_price,
                "take_profit": tp_price,
                "entry_order_id": str(entry_order.client_order_id),
                "child_order_ids": [],
            }
            self._state.order_meta[str(entry_order.client_order_id)] = {**meta, "role": "entry"}
            # Record exposure and pending position BEFORE submit_order so a
            # synchronous denial sees the state it must roll back.
            self._state.exposure_book.add(str(self.instrument_id), str(entry_order.client_order_id), notional)
            self._open_pos = pos
            self.submit_order(entry_order)
            # the sizing chain the signal row carries (design D10's three
            # stages, made visible): risk budget in, raw quantity out, the
            # caps it passed — the drill-down trade → intent → sizing reads
            return {"outcome": "entered", "details": {
                "risk_amount": risk_amount,
                "stop_dist": stop_dist,
                "qty_raw": qty_raw,
                "qty": qty,
                "notional": notional,
                "equity": equity,
                "leverage": self._cfg.leverage,
                "risk_per_trade": self._cfg.risk_per_trade,
                "stop_price": stop_price,
                "tp_price": tp_price,
                "symbol_cap": self._cfg.max_symbol_exposure,
                "gross_cap": self._cfg.max_gross_exposure,
            }}

        def _close_market(self, reason: str):
            from nautilus_trader.model.enums import OrderSide, TimeInForce

            pos = self._open_pos
            if pos is None:
                return
            instrument = self.cache.instrument(self.instrument_id)
            qty = instrument.make_qty(pos["qty"])
            side = OrderSide.SELL if pos["side"] == "long" else OrderSide.BUY
            order = self.order_factory.market(
                self.instrument_id,
                side,
                qty,
                time_in_force=TimeInForce.GTC,
                reduce_only=True,
            )
            self._state.order_meta[str(order.client_order_id)] = {
                "side": pos["side"],
                "signal_bar": pos["signal_bar"],
                "qty": pos["qty"],
                "confidence": pos["confidence"],
                "role": reason,
            }
            pos["exit_order_id"] = str(order.client_order_id)
            self.submit_order(order)

        def _cancel_resting(self, order) -> None:
            """Cancel a resting order with quiescence evidence: the id is
            already adjudicated (it was accepted), so order_meta alone can
            never see this command — track it in pending_cancel_ids until the
            canceled/rejected event lands. A tape that ignores in-flight
            cancels feeds the next bar while the order is still live, and a
            protective leg can then fill intrabar against a position the
            harness already believes closed. A cancel already traveling is
            not re-sent: PENDING_CANCEL reads as is_open in the kernel, so
            the close path and the sibling-cancel path would otherwise
            double-cancel every bracket exit (measured 2026-11-25)."""
            oid = str(order.client_order_id)
            if oid in self._state.pending_cancel_ids:
                return
            self._state.pending_cancel_ids.add(oid)
            self.cancel_order(order)

        def client_order_id_of(self, oid_str: str):
            from nautilus_trader.model.identifiers import ClientOrderId

            return ClientOrderId(oid_str)

        # -- bookkeeping ----------------------------------------------------

        def _advance_funding(self, through_ns: int, pull: bool = True) -> None:
            # Settle before a fill at the same modeled timestamp. This is
            # a replay tie convention, not a claim about exchange priority.
            state = self._state
            cursor = state.funding_cursor
            tape = state.funding_schedule
            pos = self._open_pos
            if pull and state.funding_feed is not None and pos is not None:
                tape.extend(state.funding_feed(through_ns))
            if pos is not None and pos.get("pending") and pos.get("original_entry_ts_event"):
                # a re-arm still pending owes the downtime settlements once it fills
                return
            entry = pos.get("entry_fill") if pos is not None and not pos.get("pending") else None
            while cursor < len(tape) and tape[cursor][0] <= through_ns:
                ts, rate, mark = tape[cursor]
                cursor += 1
                if entry is None or ts <= entry["ts_event"] or rate == 0:
                    continue
                direction = 1 if pos["side"] == "long" else -1
                cash = -direction * entry["qty"] * mark * rate
                unrealized = direction * entry["qty"] * (mark - entry["price"])
                self._rails.begin_cash_flow(ts / 1e9, state.realized_net + unrealized, cash)
                state.realized_net += cash
                pos["funding_pnl"] = pos.get("funding_pnl", 0.0) + cash
                state.funding_cash.append((ts, cash))
                if state.on_funding is not None:
                    state.on_funding(pos, ts, cash)
            state.funding_cursor = cursor

        def on_order_filled(self, event):
            self._protective_status(event, "fill_observed")
            oid = str(event.client_order_id)
            self._state.adjudicated_order_ids.add(oid)
            # a filled order is terminal — any cancel still traveling the
            # chain is dead on arrival whether or not the rejection is seen
            self._state.pending_cancel_ids.discard(oid)
            meta = self._state.order_meta.get(oid)
            if meta is None:
                return
            fill = {
                "order_id": oid,
                "role": meta["role"],
                "price": float(event.last_px.as_decimal()),
                "qty": float(event.last_qty.as_decimal()),
                "ts_event": int(event.ts_event),
                "side": meta["side"],
                "signal_bar": meta["signal_bar"],
                "confidence": meta.get("confidence", 0.0),
            }
            if self._state.funding_schedule or self._state.funding_feed is not None:
                # an entry owes no earlier settlement; fetching would delay its protective orders
                self._advance_funding(fill["ts_event"], pull=meta["role"] not in ("entry", "rearm"))
            self._state.fills.append(fill)
            pos = self._open_pos
            if pos is None:
                return
            if meta["role"] == "rearm" and oid == pos.get("entry_order_id"):
                self._on_rearm_filled(pos, fill)
                # the rearmed position is real exposure — the cap must see it
                self._book_exposure(oid, fill)
            elif meta["role"] == "entry" and oid == pos["entry_order_id"]:
                pos["pending"] = False
                pos["entry_fill"] = fill
                self._book_exposure(oid, fill)
                self._place_protective(pos)
                if self._state.on_position_event is not None:
                    self._state.on_position_event("entry", pos)
            elif meta["role"] in ("stop", "take_profit", "signal_exit", "timeout", "restart_unrecoverable", "kill_flatten"):
                if pos.get("entry_fill") is not None and not pos.get("closed"):
                    if meta["role"] in ("stop", "take_profit") and self._state.funding_schedule:
                        ts = fill["ts_event"]
                        tape = self._state.funding_schedule
                        if self._state.exact_execution_tape:
                            # A certified tick tape orders the fill against every
                            # settlement except an exact timestamp tie. The exchange
                            # does not publish priority inside the same millisecond,
                            # so the tie remains fail-closed evidence ambiguity.
                            j = bisect_left(tape, ts, key=lambda settlement: settlement[0])
                            if j < len(tape) and tape[j][0] == ts:
                                self._state.funding_ambiguous_exits += 1
                        else:
                            # OHLC fills carry the bar's close timestamp, not the
                            # instant the level was crossed within the bar.
                            start = max(pos["entry_fill"]["ts_event"], ts - self._state.bar_interval_ns)
                            j = bisect_right(tape, start, key=lambda settlement: settlement[0])
                            if j < len(tape) and tape[j][0] <= ts:
                                self._state.funding_ambiguous_exits += 1
                    pos["exit_fill"] = fill
                    pos["closed"] = True
                    self._settle(pos)
                    self._state.positions.append(pos)
                    self._state.exposure_book.remove(str(self.instrument_id), pos.get("entry_order_id", ""))
                    if self._state.on_position_event is not None:
                        self._state.on_position_event("close", pos)
                    self._cancel_sibling_protective(pos, meta["role"])
                    self._open_pos = None

        def _book_exposure(self, oid: str, fill: dict) -> None:
            """Exposure enters the book at the fill fact, never the estimate
            the cap checked — they differ by gaps, and the book is the record
            of what is OPEN."""
            self._state.exposure_book.add(str(self.instrument_id), oid, fill["price"] * fill["qty"])

        def _on_rearm_filled(self, pos: dict, fill: dict) -> None:
            """Rearm entry filled — reconstruct the position bookkeeping and
            place the original protective levels. The economics anchor to the
            original entry (the rearm print never enters pnl); the rearm fill
            itself is kept as the kernel fact so the audit sees the restart
            cost."""
            df = self._frame_source.frame()
            signal_bar = -1
            st = pos.get("signal_time")
            if st is not None and len(df):
                target = pd.Timestamp(st)
                if target.tzinfo is None:
                    target = target.tz_localize("UTC")
                matches = [i for i, ts in enumerate(df.index) if ts == target]
                if matches:
                    signal_bar = matches[0]
            pos["signal_bar"] = signal_bar
            # entry_fill carries the ORIGINAL economics; the rearm print is
            # audit-only in pos["rearm_fill"]
            pos["entry_fill"] = {
                **fill,
                "price": pos.get("original_entry_price") or fill["price"],
                "ts_event": pos.get("original_entry_ts_event") or fill["ts_event"],
                "role": "entry",
            }
            pos["rearm_fill"] = fill
            pos["pending"] = False
            if signal_bar < 0:
                # the seeded history doesn't reach the signal bar — the
                # position's age is unknowable. Honest fallback: close at
                # market right away, never a silently reset clock.
                self._close_market("restart_unrecoverable")
                return
            self._place_protective(pos)

        def _place_protective(self, pos: dict) -> None:
            """Standalone stop/take-profit pair for a rearmed position —
            reduce-only GTC orders, sibling-cancelled manually on fill (the
            verified kernel behaviour for bracket children applies here too)."""
            from nautilus_trader.model.enums import OrderSide, TimeInForce

            instrument = self.cache.instrument(self.instrument_id)
            if instrument is None:
                # no instrument, no protective order: the position is real
                # exposure running naked, and it must say so rather than raise
                # on the None instrument (the old shape killed on_bar here)
                pos["protective_failed"] = self._report_order_failure(
                    "instrument_missing",
                    {
                        "role": "protective",
                        "ledger_row_id": pos.get("ledger_row_id"),
                        "side": pos["side"],
                        "qty": pos["qty"],
                        "instrument": str(self.instrument_id),
                    },
                )
                return
            qty = instrument.make_qty(pos["qty"])
            close_side = OrderSide.SELL if pos["side"] == "long" else OrderSide.BUY
            meta_base = {
                "side": pos["side"],
                "signal_bar": pos["signal_bar"],
                "qty": pos["qty"],
                "confidence": pos["confidence"],
            }
            pos["child_order_ids"] = []
            pos["protective_orders"] = {}
            for role, price, is_stop in (
                ("stop", pos["stop_loss"], True),
                ("take_profit", pos["take_profit"], False),
            ):
                if is_stop:
                    # TriggerType.LAST_PRICE, never the DEFAULT bid/ask: the
                    # harness's stop is defined against what the market
                    # TRADES, and the bar auction produces trade ticks in
                    # every context — backtest, replay, live. A bid/ask
                    # trigger would fire on the replay's close-quote only,
                    # making the stop blind to intra-bar lows that the
                    # backtest fill model does see.
                    from nautilus_trader.model.enums import TriggerType

                    order = self.order_factory.stop_market(
                        self.instrument_id,
                        close_side,
                        qty,
                        instrument.make_price(price),
                        trigger_type=TriggerType.LAST_PRICE,
                        time_in_force=TimeInForce.GTC,
                        reduce_only=True,
                    )
                else:
                    order = self.order_factory.limit(
                        self.instrument_id,
                        close_side,
                        qty,
                        instrument.make_price(price),
                        time_in_force=TimeInForce.GTC,
                        reduce_only=True,
                    )
                self._state.order_meta[str(order.client_order_id)] = {**meta_base, "role": role}
                # A denial can arrive synchronously inside submit_order.
                pos["child_order_ids"].append(str(order.client_order_id))
                pos["protective_orders"][role] = {
                    "id": str(order.client_order_id), "status": "submitted", "ts_event": None,
                }
                self.submit_order(order)

        def _protective_status(self, event, status: str) -> None:
            pos = self._open_pos
            if pos is None:
                return
            oid = str(event.client_order_id)
            for leg in pos.get("protective_orders", {}).values():
                if leg["id"] == oid:
                    # A duplicate acceptance must never resurrect a terminal leg.
                    if status == "accepted" and leg["status"] not in ("submitted", "accepted"):
                        return
                    leg.update(status=status, ts_event=int(event.ts_event))

        def _cancel_sibling_protective(self, pos: dict, filled_role: str) -> None:
            """After any exit fills, cancel surviving protective legs so a
            failed market exit never leaves the position naked."""
            for oid in pos.get("child_order_ids", []):
                cached = self.cache.order(self.client_order_id_of(oid))
                if cached is not None and cached.is_open:
                    self._cancel_resting(cached)

        def _bar_slip_bps(self, ts_event_ns: int, role: str) -> float:
            """Slippage fraction for a fill stamped at ts_event, cost-curved
            over the stress proxy the fill could honestly know.

            Visibility is the constraint that shapes the rule: an intrabar
            protective fill (stop/take-profit) happens INSIDE a bar neither
            the strategy nor any frame has seen close yet — the fill bar's
            own range is unknowable at fill time in every context, live or
            backtest. Using it anyway (the backtest's _full frame could)
            would price live and backtest differently for the same fill —
            a divergence by construction. The uniform rule instead:

            - intrabar fills (stop, take_profit): the PREVIOUS closed bar's
              range is the stress proxy — the best pre-fill evidence the
              tape offers, identical in live and replay, parity by
              construction. Stress is autocorrelated; the approximation is
              documented, never hidden.
            - close fills (entries, timeout/signal/kill exits): the fill IS
              the bar close, so the fill bar is complete information at fill
              time — its own range prices the fill exactly.

            Falls back to the flat floor when no bar resolves — a cost model
            degrades to the assumption it replaces, never invents precision."""
            from trading.costs import bar_slippage_bps
            flat = self._cfg.slippage_bps / 10_000
            try:
                # the stress frame is the EXECUTION stream: in a dual-stream
                # run a fine fill is priced by the fine bar's range, never
                # the coarse bar the signal read — pricing a fine print with
                # coarse stress would invent a cost the tape does not
                # support. The bar interval below is the streamed (exec)
                # interval in both modes because the kernel only ever
                # streams one bar type, so the config's spec is correct in
                # both. Single-stream sources expose no cost_frame and the
                # signal frame serves — same object, same rows, unchanged.
                df = getattr(self._frame_source, "cost_frame", self._frame_source.frame)()
                if df is None or not len(df):
                    return flat
                spec_to_tf = {v: k for k, v in TIMEFRAME_BAR_SPEC.items()}
                interval = TIMEFRAME_NS[spec_to_tf[self.config.bar_spec]]
                open_ns = ts_event_ns - interval
                if role in ("stop", "take_profit"):
                    # step one bar further back: the fill bar is unknowable
                    # before it closes, everywhere, by construction
                    open_ns -= interval
                idx_ns = df.index.asi8 * _UNIT_TO_NS[df.index.unit]
                hits = (idx_ns == open_ns).nonzero()[0]
                if not len(hits):
                    return flat
                row = df.iloc[int(hits[0])]
                return bar_slippage_bps(row["high"], row["low"], row["close"], self._cfg.slippage_bps) / 10_000
            except Exception:  # a cost lookup never kills a settle — the flat floor is the honest fallback
                return flat

        def _settle(self, pos: dict):
            """Net realized pnl in the ported arithmetic, credited to the
            run's validation equity the moment the close fills — later sizing
            decisions in the same run see exactly what the ported engine
            would have seen."""
            cfg = self._cfg
            fee = cfg.fee_pct / 100
            side = pos["side"]
            entry_raw = pos["entry_fill"]["price"]
            exit_raw = pos["exit_fill"]["price"]
            qty = pos["qty"]
            # cost curve v1 (trading/costs.py): the fill's own bar decides
            # what the fill cost — a panic exit in a wide bar pays what a
            # panic costs, a quiet entry pays the floor. Flat slippage was
            # never a measurement, it was an average nobody verified.
            entry_slip = self._bar_slip_bps(pos["entry_fill"]["ts_event"], pos["entry_fill"]["role"])
            exit_slip = self._bar_slip_bps(pos["exit_fill"]["ts_event"], pos["exit_fill"]["role"])
            entry_px = entry_raw * (1 + entry_slip) if side == "long" else entry_raw * (1 - entry_slip)
            exit_px = exit_raw * (1 - exit_slip) if side == "long" else exit_raw * (1 + exit_slip)
            gross = (exit_px - entry_px) * qty * (1 if side == "long" else -1)
            fees = (entry_px + exit_px) * qty * fee
            pnl = gross - fees
            self._state.realized_net += pnl
            pos["pnl"] = pnl + pos.get("funding_pnl", 0.0)
            pos["fees"] = fees
            pos["entry_price_net"] = entry_px
            pos["exit_price_net"] = exit_px
            # the rails learn every close at the close's own kernel timestamp —
            # the streak increments, the daily loss accrues, the drawdown is
            # measured, all on the same clock in backtest and paper
            settle_ts = pos["exit_fill"]["ts_event"] / 1e9
            for event in self._rails.settle(pos["pnl"], settle_ts, self._state.realized_net, cash_delta=pnl):
                self._emit_rail_event(event["rail"], event["decision"], event["inputs"], event["ts"])
                self.log.warning(f"rail {event['decision']}: {event['rail']} {event['inputs']}")
            self._report_rail_highwater()

        def on_order_accepted(self, event):
            # quiescence evidence for replay pacing: an accepted order is
            # adjudicated — the venue has it resting or is done with it
            self._state.adjudicated_order_ids.add(str(event.client_order_id))
            self._protective_status(event, "accepted")

        def on_order_rejected(self, event):
            self._protective_status(event, "rejected")
            oid = str(event.client_order_id)
            self._state.adjudicated_order_ids.add(oid)
            # a rejected order is terminal — any cancel still traveling the
            # chain is dead on arrival whether or not its rejection is seen
            self._state.pending_cancel_ids.discard(oid)
            self._on_order_failure(oid, "rejected", event)

        def on_order_denied(self, event):
            # a denied order never reached the venue — terminal all the same,
            # and it must adjudicate: an unadjudicated id stalls
            # order_chain_drained() forever, which hangs the desk's replay gate
            oid = str(event.client_order_id)
            self._state.adjudicated_order_ids.add(oid)
            self._protective_status(event, "denied")
            self._on_order_failure(oid, "denied", event)

        def _on_order_failure(self, oid: str, decision: str, event) -> None:
            """Classify a rejected or denied order by the role it was
            submitted for — the pre-repair shape only adjudicated the id, so
            two live hazards were invisible:

            - a REARM entry the venue refused left a phantom pending
              position: no trade ever, no veto ever, every later signal
              answered "in_position" while the desk's ledger still showed the
              position. The rearm is abandoned and entries latch (fail closed,
              never retried).
            - a STOP/TAKE-PROFIT leg the venue refused left the position
              open with no protective order at that level while the harness
              recorded it as protected. The position is flagged unprotected
              and the firing names the level; nothing is resubmitted, because
              an invented replacement order would be a trading decision the
              operator never made.

            Every other role (entries, signal/timeout/kill exits) is reported
            only: the position state stays whatever it is, which is the honest
            record, and the firing is the evidence it was never silent."""
            meta = self._state.order_meta.get(oid)
            if meta is None:
                return
            pos = self._open_pos
            role = meta.get("role")
            inputs = {
                "role": role,
                "client_order_id": oid,
                "reason": str(getattr(event, "reason", "") or ""),
                "side": meta.get("side"),
                "qty": meta.get("qty"),
                "ledger_row_id": (pos or {}).get("ledger_row_id"),
            }
            if role == "rearm":
                if pos is not None and pos.get("entry_order_id") == oid:
                    self._abandon_rearm(decision, inputs)
                else:
                    self._report_order_failure(decision, inputs)
            elif role == "entry":
                if pos is not None and pos.get("entry_order_id") == oid and pos.get("entry_fill") is None:
                    self._state.exposure_book.remove(str(self.instrument_id), oid)
                    self._open_pos = None
                self._report_order_failure(decision, inputs)
            elif role in ("signal_exit", "timeout", "restart_unrecoverable", "kill_flatten"):
                if pos is not None and pos.get("exit_order_id") == oid:
                    pos["exit_order_id"] = None
                self._report_order_failure(decision, inputs)
            elif role in ("stop", "take_profit") and pos is not None and oid in pos["child_order_ids"]:
                inputs["level"] = pos.get("stop_loss" if role == "stop" else "take_profit")
                pos["protective_failed"] = self._report_order_failure(decision, inputs)
            else:
                self._report_order_failure(decision, inputs)

        def on_order_canceled(self, event):
            self._protective_status(event, "canceled")
            oid = str(event.client_order_id)
            self._state.adjudicated_order_ids.add(oid)
            self._state.pending_cancel_ids.discard(oid)

        def on_order_cancel_rejected(self, event):
            # the venue refused the cancel (the order filled or expired
            # first) — the cancel is dead either way, and the terminal event
            # that caused the refusal carries the adjudication
            self._state.pending_cancel_ids.discard(str(event.client_order_id))

        def on_order_expired(self, event):
            self._protective_status(event, "expired")
            self._state.adjudicated_order_ids.add(str(event.client_order_id))

        def on_stop(self):
            # a position still open when the data ends never becomes a trade —
            # same as the ported engine, whose open position simply never
            # closes. Recorded as-is so the audit sees it existed.
            if self._open_pos is not None and self._open_pos.get("entry_fill") is not None:
                self._open_pos["closed"] = False
                self._state.positions.append(self._open_pos)
                self._open_pos = None

    return KernelHarnessStrategy


_STRATEGY_CLASS = None


def _strategy_class():
    global _STRATEGY_CLASS
    if _STRATEGY_CLASS is None:
        _STRATEGY_CLASS = _make_strategy_class()
    return _STRATEGY_CLASS


def run_kernel_backtest(
    df: pd.DataFrame,
    strategy,
    cfg: BTConfig | None = None,
    timeframe: str = "1h",
    symbol: str = "BTCUSDT",
    exposure_book=None,
    manual_halt_check=None,
    halt_sentinel_path: str | None = None,
    kill_latch_check=None,
    exec_df: pd.DataFrame | None = None,
    exec_timeframe: str | None = None,
    exec_ticks: pd.DataFrame | None = None,
) -> BTResult:
    """Backtest on the nautilus kernel with the ported engine's economics
    reconstructed from its fills. Same contract as `run_backtest` — df is the
    feature frame, BTResult carries reconstructed trades, the realized-only
    equity curve and the same metrics. The shared kernel strategy truncates
    the frame before dispatching each signal, just as it does in paper.

    F-4 provenance (2026-11-27): the rails inside the run measure MARKED
    equity (bar-close mark-to-market), so the veto tape and rail events can
    diverge from what realized-only rails would have done. What does NOT
    change is the REPORTED equity series: result.equity is the realized
    curve it always was — mark-to-market changes which entries the rails
    veto, never what the equity series means. Phase-A sweeps run the rails
    off (search.py sets killswitch_dd_pct=99.9 — a drawdown no
    curve can reach), so screening evidence is untouched.

    exposure_book: optional pre-existing ExposureBook — the multi-strategy
    seam. The desk shares one book across strategies; a test can seed one
    to exercise the gross cap as a desk-wide rail.

    exec_df / exec_timeframe: the fine execution stream (2026-11-28,
    quantitative-audit item 1). Raw OHLCV bars strictly finer than the
    signal timeframe — they need no feature columns; the strategy never
    sees them. The kernel streams only these bars: protective orders fill
    at fine resolution, funding settles at fine-close cadence, and the
    ambiguity window of a protective exit shrinks to the fine interval.
    Signals, rails marking, entries, signal/timeout exits and the reported
    equity curve keep the coarse cadence and shape. The pair must cover
    the signal window on an aligned grid or FineExecutionFrame raises —
    pass both or neither.

    exec_ticks: forward-collected trade rows (`ts_event`, `price`, `size`,
    optional aggressor `side`) already certified complete for this signal
    window by the research store. Ticks replace OHLC execution while bars
    keep signal causality; do not pass uncertified ticks directly.

    """
    tick_execution = exec_ticks is not None and not exec_ticks.empty
    if exec_ticks is not None and not tick_execution:
        raise ValueError("exec_ticks must contain at least one event when passed")
    if tick_execution:
        missing = [c for c in ("ts_event", "price", "size") if c not in exec_ticks.columns]
        if missing:
            raise ValueError(f"exec_ticks missing columns: {missing}")
        times = exec_ticks["ts_event"].to_numpy(dtype="int64")
        invalid_rows = (
            (times[1:] < times[:-1]).any()
            or (exec_ticks["price"].to_numpy(dtype=float) <= 0).any()
            or (exec_ticks["size"].to_numpy(dtype=float) <= 0).any()
        )
        if invalid_rows:
            raise ValueError("exec_ticks must be time-ordered with positive prices and sizes")
    cfg = cfg or BTConfig()
    from nautilus_trader.backtest.config import BacktestEngineConfig
    from nautilus_trader.backtest.engine import BacktestEngine
    from nautilus_trader.config import LoggingConfig, StrategyConfig
    from nautilus_trader.model.enums import AccountType, OmsType
    from nautilus_trader.model.identifiers import TraderId, Venue
    from nautilus_trader.model.objects import Money

    # Exact evidence must not be rounded into the coarse research instrument's
    # 0.1-price / 0.001-size lattice; tick mode uses the finest practical lattice
    # while the historical default stays byte-compatible for OHLC runs.
    instrument = make_sim_instrument(symbol, price_precision=8, size_precision=8) if exec_ticks is not None else make_sim_instrument(symbol)
    state = HarnessRunState(
        cfg.initial_equity,
        exposure_book=exposure_book,
        manual_halt_check=manual_halt_check,
        halt_sentinel_path=halt_sentinel_path,
        kill_latch_check=kill_latch_check,
    )
    if (exec_df is None) != (exec_timeframe is None):
        raise ValueError("exec_df and exec_timeframe are a pair — pass both or neither")
    dual = exec_df is not None
    signal_df = _narrow_signal_frame(df, strategy)
    if dual:
        frame_source = FineExecutionFrame(signal_df, exec_df, timeframe, exec_timeframe)
        stream_tf = exec_timeframe
    else:
        frame_source = StaticFrame(signal_df)
        stream_tf = timeframe
    # the ambiguity window of a protective exit is the EXECUTION interval —
    # the unknowable intrabar span of the bar whose close stamps the fill.
    # The coverage certification still measures the SIGNAL frame's cadence:
    # it is the evaluation window whose funding exposure is being certified.
    state.bar_interval_ns = TIMEFRAME_NS[stream_tf]
    state.exact_execution_tape = tick_execution
    state.funding_schedule = funding_schedule(df)
    coverage_issue = funding_coverage_issue(df, state.funding_schedule, TIMEFRAME_NS[timeframe])

    config = BacktestEngineConfig(
        trader_id=TraderId("KERNEL-BT-001"),
        logging=LoggingConfig(log_level="ERROR"),
    )
    engine = BacktestEngine(config)
    engine.add_venue(
        venue=Venue("SIM"),
        oms_type=OmsType.NETTING,
        account_type=AccountType.MARGIN,
        starting_balances=[Money.from_str(f"{cfg.initial_equity} USDT")],
        bar_execution=not tick_execution,
    )
    engine.add_instrument(instrument)
    bars = build_bars(exec_df if dual else df, instrument, stream_tf)
    if tick_execution:
        # Ticks first keeps a same-nanosecond print inside the candle it
        # belongs to; exact settlement ties still fail closed in the fill hook.
        engine.add_data(build_trade_ticks(exec_ticks, instrument) + bars)
    else:
        engine.add_data(bars)

    class HarnessConfig(StrategyConfig, frozen=True):
        instrument_id: str
        bar_spec: str
        harness_state: object
        frame_source: object
        pure_strategy: object
        bt_config: object

    strat = _strategy_class()(
        HarnessConfig(
            instrument_id=str(instrument.id),
            bar_spec=TIMEFRAME_BAR_SPEC[stream_tf],
            harness_state=state,
            frame_source=frame_source,
            pure_strategy=strategy,
            bt_config=cfg,
        )
    )
    engine.add_strategy(strat)
    engine.run()

    trades, equity, recon = _reconstruct(df, state, cfg, timeframe)
    metrics = _metrics(trades, equity, BarsPerYear.get(timeframe, 8_760))
    metrics["funding_pnl"] = sum(cash for _, cash in state.funding_cash)
    metrics["funding_events"] = len(state.funding_schedule)
    metrics["funding_ambiguous_exits"] = state.funding_ambiguous_exits
    issues = [coverage_issue] if coverage_issue else []
    if state.funding_ambiguous_exits:
        issues.append(f"{state.funding_ambiguous_exits} protective exits share a bar with a settlement")
    metrics["funding_issue"] = "; ".join(issues) or None
    if dual:
        # the fine stream's own integrity, visible on every validation row:
        # gaps defer coarse reveals (counted, causal, never early) and thin
        # the exec tape; post-window unmappable exits are the trailing-
        # extension overflow the coarse-indexed curve cannot book — a row
        # with either is degraded evidence, honestly labeled, not silent
        metrics["execution_stream"] = {
            "timeframe": exec_timeframe,
            "bars": len(exec_df),
            "gaps": frame_source.exec_gaps,
            "late_signal_reveals": frame_source.late_reveals,
            "unmappable_fill_bars": recon["unmappable_entries"] + recon["post_window_exits"],
            "post_window_exits": recon["post_window_exits"],
        }
    if tick_execution:
        metrics["execution_stream"] = {
            **(metrics.get("execution_stream") or {"timeframe": stream_tf, "bars": len(exec_df if dual else df)}),
            "mode": "certified_ticks",
            "trade_ticks": len(exec_ticks),
        }
    # the veto tape rides inside metrics — sizing provenance (design D10)
    # belongs to every validation row, and a BTResult is the audit object
    metrics["vetoes"] = [dict(v) for v in state.vetoes]
    # non-veto rail firings (trip, breach, cooldown start) — the veto tape
    # explains refused entries, this tape explains how the rails got there
    metrics["rail_events"] = [dict(e) for e in state.rail_events]
    metrics["rail_state"] = state.rails.snapshot(strat._last_bar_close_s) if state.rails is not None else None
    engine.dispose()
    return BTResult(trades, equity, metrics)


def _reconstruct(df: pd.DataFrame, state: HarnessRunState, cfg: BTConfig, timeframe: str):
    """Rebuild the BTResult shape from the run's positions.

    Prices, fees and pnl are already net in each position (`_settle` applied
    the ported arithmetic at fill time, because sizing needed it then); what
    remains is the trade records, the realized-only equity curve with a step
    at each exit bar, and the audit extras — signal/entry/exit bar indices,
    which are the fill-timing evidence the acceptance test reads.

    Bar indices are coarse positions by close-containment, not open-stamp
    subtraction: a fill stamped ts belongs to the coarse bar whose close is
    the first at or after ts. Single-stream fills are always exact closes,
    so containment degenerates to the historical open-stamp arithmetic
    unchanged; fine-stream fills inside the coarse window land in the coarse
    bar they happened in, which keeps signal_bar / entry_bar / exit_bar /
    bars_held in ONE unit — the coarse bar — so the acceptance arithmetic
    and every downstream consumer (the entries-null control reads entry_bar
    and bars_held against the signal frame) keep their meaning. Exact fill
    instants ride alongside in the raw nanosecond fields for the audit.

    A fill stamped past the last coarse close (a trailing fine extension
    letting a late position die honestly instead of open) maps to no bar:
    the trade is recorded, its cash is NOT booked into the window curve —
    the curve is the evaluation window, and inventing a step inside it for
    money realized outside it would corrupt the shape the statistics read.
    The count lands in the metrics, where degraded evidence belongs.
    """
    interval_ns = TIMEFRAME_NS[timeframe]
    idx_ns = list(df.index.asi8 * _UNIT_TO_NS[df.index.unit])
    closes = [stamp + interval_ns for stamp in idx_ns]

    def bar_index_of(ts_event_ns: int) -> int:
        i = bisect_left(closes, ts_event_ns)
        return i if i < len(closes) else -1

    unmappable_entries = 0
    post_window_exits = 0

    trades: list[dict] = []
    steps: dict[int, float] = {}
    if state.funding_cash:
        for timestamp, cash in state.funding_cash:
            i = bisect_left(closes, timestamp)
            steps[i] = steps.get(i, 0.0) + cash
    for pos in state.positions:
        if not pos.get("closed"):
            continue  # never exited within the data — no trade exists
        entry_i = bar_index_of(pos["entry_fill"]["ts_event"])
        exit_i = bar_index_of(pos["exit_fill"]["ts_event"])
        unmappable_entries += int(entry_i < 0)
        post_window_exits += int(exit_i < 0)
        entry_ts = df.index[entry_i] if entry_i >= 0 else df.index[0]
        exit_ts = df.index[exit_i] if exit_i >= 0 else df.index[-1]
        trades.append(
            {
                "side": pos["side"],
                "qty": pos["qty"],
                "entry_price": pos["entry_price_net"],
                "exit_price": pos["exit_price_net"],
                "entry_time": entry_ts,
                "exit_time": exit_ts,
                "pnl": pos["pnl"],
                "funding_pnl": pos.get("funding_pnl", 0.0),
                "fees": pos["fees"],
                "confidence": pos["confidence"],
                "bars_held": exit_i - entry_i if exit_i >= 0 and entry_i >= 0 else 0,
                "reason": pos["exit_fill"]["role"],
                # fill-timing evidence for the acceptance test and the audit:
                # the kernel facts, not the adjusted economics
                "signal_bar": pos["signal_bar"],
                "entry_bar": entry_i,
                "exit_bar": exit_i,
                "entry_fill_raw": pos["entry_fill"]["price"],
                "exit_fill_raw": pos["exit_fill"]["price"],
                # exact kernel fill instants in nanoseconds — the coarse
                # indices above are positional evidence for the acceptance
                # arithmetic, these are the times themselves: in a
                # fine-execution run they are what proves an exit happened
                # inside the day, not at its close
                "entry_fill_ts_event": pos["entry_fill"]["ts_event"],
                "exit_fill_ts_event": pos["exit_fill"]["ts_event"],
            }
        )
        if exit_i >= 0:
            steps[exit_i] = steps.get(exit_i, 0.0) + pos["pnl"] - pos.get("funding_pnl", 0.0)

    eq = float(cfg.initial_equity)
    curve = []
    for i in range(len(df)):
        eq += steps.get(i, 0.0)
        curve.append(eq)
    recon = {"unmappable_entries": unmappable_entries, "post_window_exits": post_window_exits}
    return trades, pd.Series(curve, index=df.index, name="equity"), recon
