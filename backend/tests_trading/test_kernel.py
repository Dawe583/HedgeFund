"""M2 acceptance tests for the nautilus kernel adapter.

The design's two hard requirements (hedge-fund-os.md §M2):
1. a deliberately lookahead-poisoned strategy gets no future data — the
   cheating strategy must produce zero trades through the kernel harness
2. the execution wrapper never fills before the bar after the signal — every
   trade's entry_bar is strictly greater than its signal_bar, computed from
   the kernel's own fill timestamps, not from the harness's bookkeeping

Plus the invariants the reconstruction stands on: determinism (same input,
same verdict input — seeded validation is meaningless otherwise), the net
equity arithmetic tying out, and SL/TP child orders never corrupting
positions after a manual close.
"""

import numpy as np
import pandas as pd
import pytest

from trading.backtest.engine import BTConfig, Signal
from trading.bots import ScalpTrend
from trading.features import build_features
from trading.funding import attach_funding
from trading.kernel import TIMEFRAME_NS, _frame_prefix, _narrow_signal_frame, run_kernel_backtest


def _ohlcv(n=700, drift=2.0, seed=11, freq="4h"):
    """OHLC-consistent synthetic series — kernel bars validate low <= open <= high,
    so the frame must be a plausible market, not noise around close."""
    rng = np.random.default_rng(seed)
    steps = np.cumsum(rng.normal(drift, 60, n)) + 40_000
    close = steps
    open_ = np.concatenate([[close[0]], close[:-1]])
    body_hi = np.maximum(open_, close)
    body_lo = np.minimum(open_, close)
    high = body_hi * (1 + np.abs(rng.normal(0, 0.002, n)))
    low = body_lo * (1 - np.abs(rng.normal(0, 0.002, n)))
    vol = np.abs(rng.normal(1000, 100, n))
    idx = pd.date_range("2025-01-01", periods=n, freq=freq, tz="UTC")
    return pd.DataFrame(
        {"open": open_, "high": high, "low": low, "close": close, "volume": vol},
        index=idx,
    )


class CheatingStrategy:
    """Emit a signal if the engine exposes even the immediately following bar."""

    def signal(self, i, df):
        assert len(df) == i + 1
        try:
            df["close"].iloc[i + 1]
        except IndexError:
            return None
        return Signal(side="long", confidence=0.9)


class AlwaysLong:
    def signal(self, i, df):
        if i < 96:
            return None
        return Signal(side="long", confidence=0.9, stop_atr=2.0, tp_rr=1.5)


class NarrowColumnsOnly:
    signal_columns = ("close", "ema_fast")

    def signal(self, i, df):
        if set(df.columns) != {"open", "high", "low", "close", "volume", "atr_pct", "ema_fast"}:
            return None
        if i >= 96:
            return Signal(side="long", confidence=0.9, stop_atr=2.0, tp_rr=1.5)
        return None


_CFG = BTConfig(confidence_min=0.5, max_bars_in_trade=10)


def test_cheating_strategy_gets_no_future_data_through_the_kernel():
    df = build_features(_ohlcv())
    res = run_kernel_backtest(df, CheatingStrategy(), BTConfig(fee_pct=0.0, slippage_bps=0.0, confidence_min=0.0), "4h")
    assert res.trades == []


def test_cheating_strategy_cannot_see_the_next_coarse_bar_with_fine_execution():
    signal = _flat_daily()
    execution = _hourly_exec(signal, dip_day=23, dip_hour=4)
    result = run_kernel_backtest(
        signal, CheatingStrategy(), _CFG, "1d", exec_df=execution, exec_timeframe="1h",
    )
    assert result.trades == []


def test_declared_signal_columns_narrow_the_frame_without_hiding_required_inputs():
    df = build_features(_ohlcv(n=700))
    cfg = BTConfig(fee_pct=0.0, slippage_bps=0.0, confidence_min=0.0)
    reference = run_kernel_backtest(df, AlwaysLong(), cfg, "4h")
    result = run_kernel_backtest(df, NarrowColumnsOnly(), cfg, "4h")
    assert result.trades == reference.trades
    assert result.equity.equals(reference.equity)


def test_frame_prefix_matches_iloc_rows_index_attrs_and_dtypes():
    df = build_features(_ohlcv(n=20))
    df["events"] = [() for _ in range(len(df))]
    df.attrs.update(venue="binance-usdm", instrument_type="perp")
    for count in (0, 1, 7, len(df), len(df) + 3):
        actual = _frame_prefix(df, count)
        expected = df.iloc[:count]
        assert actual.equals(expected)
        assert actual.index.equals(expected.index)
        assert actual.dtypes.equals(expected.dtypes)
        assert actual.attrs == expected.attrs


def test_optional_signal_columns_are_kept_only_when_present():
    class OptionalColumnStrategy:
        signal_columns = ("ema_fast",)
        optional_signal_columns = ("_ml_pred_z",)

    df = build_features(_ohlcv(n=10))
    assert "_ml_pred_z" not in _narrow_signal_frame(df, OptionalColumnStrategy()).columns
    df["_ml_pred_z"] = 0.0
    assert "_ml_pred_z" in _narrow_signal_frame(df, OptionalColumnStrategy()).columns


def test_no_fill_precedes_the_bar_after_its_signal():
    """The M2 execution-wrapper acceptance, verbatim: for every trade, the
    kernel fill happened no earlier than the bar after the signal bar.
    entry_bar/exit_bar are re-derived from raw kernel fill timestamps in the
    reconstruction — independent of the harness's own bookkeeping."""
    df = build_features(_ohlcv())
    res = run_kernel_backtest(df, ScalpTrend(), _CFG, "4h")
    assert len(res.trades) > 0, "the acceptance test is meaningless on a run without trades"
    for t in res.trades:
        assert t["entry_bar"] > t["signal_bar"], (
            f"entry fill at bar {t['entry_bar']} is not after signal bar {t['signal_bar']}"
        )
        # an exit may never precede the entry either — degenerate kernel states
        # would violate this even when timing is right
        assert t["exit_bar"] >= t["entry_bar"]


@pytest.mark.parametrize("atr", [np.nan, np.inf, 0.0, -0.01])
def test_unusable_atr_cannot_size_an_entry(atr):
    df = build_features(_ohlcv(n=150))
    df["atr_pct"] = atr
    assert not run_kernel_backtest(df, AlwaysLong(), _CFG, "4h").trades


def test_kernel_runs_are_deterministic():
    df = build_features(_ohlcv(n=400, seed=5))
    a = run_kernel_backtest(df, ScalpTrend(), _CFG, "4h")
    b = run_kernel_backtest(df, ScalpTrend(), _CFG, "4h")
    assert len(a.trades) == len(b.trades)
    for ta, tb in zip(a.trades, b.trades):
        assert ta["entry_price"] == tb["entry_price"]
        assert ta["exit_price"] == tb["exit_price"]
        assert ta["pnl"] == tb["pnl"]
        assert ta["entry_time"] == tb["entry_time"]
    assert a.equity.equals(b.equity)


def test_equity_curve_is_realized_only_and_ties_out():
    """The validated curve moves only at exit bars, by exactly the trade pnl,
    and ends at the sum of pnls over initial equity — the ported model's
    accounting identity, on kernel fills."""
    df = build_features(_ohlcv())
    cfg = _CFG
    res = run_kernel_backtest(df, ScalpTrend(), cfg, "4h")
    total_pnl = sum(t["pnl"] for t in res.trades)
    assert res.equity.iloc[-1] == pytest.approx(cfg.initial_equity + total_pnl, rel=1e-9)
    # realized-only: between consecutive exits the curve is flat
    exit_bars = sorted({t["exit_bar"] for t in res.trades})
    flat = res.equity.diff().fillna(0.0)
    moved = set(np.flatnonzero(flat.to_numpy() != 0.0).tolist())
    assert moved.issubset(set(exit_bars)), (
        f"equity moved at bars {sorted(moved - set(exit_bars))} where no trade exited"
    )


def test_fees_and_slippage_applied_in_reconstruction():
    """Zero-cost config must reproduce the raw kernel price relation: with no
    fee and no slippage a long's pnl is exactly (exit-entry)*qty — proof the
    reconstruction arithmetic is the thing being adjusted, nothing else."""
    df = build_features(_ohlcv())
    res = run_kernel_backtest(
        df, ScalpTrend(), BTConfig(confidence_min=0.5, fee_pct=0.0, slippage_bps=0.0), "4h"
    )
    assert len(res.trades) > 0
    for t in res.trades:
        direction = 1 if t["side"] == "long" else -1
        expected = (t["exit_price"] - t["entry_price"]) * t["qty"] * direction
        assert t["pnl"] == pytest.approx(expected, rel=1e-9)
        assert t["fees"] == 0.0


def test_resting_children_never_invert_a_flat_position():
    """After every manual close the OCO children are canceled (60/60 measured
    in verification); a reduce-only fill while flat would invert the kernel
    position silently. The reconstruction's evidence: every exit fill belongs
    to a position that was actually open — exit_bar >= entry_bar already
    covers ordering, this covers role sanity: sides never flip mid-trade."""
    df = build_features(_ohlcv())
    res = run_kernel_backtest(df, AlwaysLong(), _CFG, "4h")
    assert len(res.trades) > 0
    for t in res.trades:
        assert t["side"] == "long"
        # AlwaysLong never exits flat-signal; every close is stop/tp/timeout —
        # and stops/tps prove the resting-order path fired for real positions
        assert t["reason"] in ("stop", "take_profit", "timeout")


def test_honest_strategy_trades_through_the_kernel():
    """Smoke-level guard: ScalpTrend on the shared synthetic frame must produce
    trades at all — a regression that silently zeroes the pipeline is worse
    than a loud failure."""
    df = build_features(_ohlcv())
    res = run_kernel_backtest(df, ScalpTrend(), _CFG, "4h")
    assert len(res.trades) > 0
    assert "trades_n" in res.metrics
    assert len(res.equity) == len(df)

_DAY = pd.Timedelta(days=1)
_HOUR = pd.Timedelta(hours=1)


def _flat_daily(days=27):
    """Flat, feature-complete daily frame — the shape test_funding certifies:
    atr_pct present so the harness can size, zero drift so only the stop
    decides the trade. The perp/binance attrs are load-bearing: without
    them funding_coverage_issue abstains and the tests would measure the
    ambiguity channel against a vacuously-clean coverage check."""
    index = pd.date_range("2025-01-01", periods=days, freq="1D", tz="UTC").as_unit("us")
    df = pd.DataFrame({"open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0,
                       "volume": 1000.0, "atr_pct": 0.01}, index=index)
    df.attrs.update(instrument_type="perp", venue="binance-usdm")
    return df


def _hourly_exec(daily, dip_day, dip_hour):
    """The fine execution tape consistent with `_flat_daily`: hourly bars
    spanning the exact daily window, every hour quiet except one engineered
    dip to 85 inside `dip_day` at `dip_hour` — deep enough to cross the
    protective stop a daily bar hides inside its range."""
    start = daily.index[0]
    hours = len(daily) * 24
    index = pd.date_range(start, periods=hours, freq="1h", tz="UTC").as_unit("us")
    df = pd.DataFrame({"open": 100.0, "high": 100.5, "low": 99.5, "close": 100.0,
                       "volume": 40.0}, index=index)
    dip_open = start + dip_day * _DAY + dip_hour * _HOUR
    df.loc[dip_open, "low"] = 85.0
    return df


class EnterOnce:
    def signal(self, i, df):
        return Signal(side="long", confidence=0.9) if i == 20 else None


def _funded_daily(daily):
    """8h-cadence settlements covering the whole window, attached to the
    daily frame — the exact-instants tape fine execution is built to order."""
    times = pd.date_range(daily.index[0] + 8 * _HOUR, daily.index[-1] + _DAY, freq="8h")
    tape = pd.DataFrame(
        [(t, 0.001, 100.0) for t in times],
        columns=["funding_time", "rate", "mark_price"],
    ).set_index("funding_time")
    return attach_funding(daily, tape, TIMEFRAME_NS["1d"])


def test_fine_execution_resolves_intrabar_exit_ordering():
    """The audit's blocker, end to end: a stop and settlements share the same
    DAY. On daily bars the exit's intrabar instant is unknowable, so the
    protective-exit ambiguity check must flag the run. On the hourly stream
    the same exit happens in a settlement-free hour and is exactly ordered —
    while the signal cadence, entry timing and trade granularity keep the
    coarse contract byte for byte."""
    daily = _flat_daily()
    # the dip must exist in BOTH tapes — the coarse bar's range is what
    # triggers the stop in the single-stream run, and the hourly tape is
    # its consistent refinement; the fine stream is an execution lens,
    # never a different market
    daily.loc[daily.index[23], "low"] = 85.0
    daily = _funded_daily(daily)
    cfg = BTConfig(fee_pct=0.0)
    coarse = run_kernel_backtest(daily, EnterOnce(), cfg, "1d")
    trade, = coarse.trades
    assert trade["reason"] == "stop"
    assert coarse.metrics["funding_ambiguous_exits"] == 1

    # the dip lives in hour 11 of day 23 — inside the daily bar whose range
    # claims it, but in an hour with no settlement anywhere near
    hourly = _hourly_exec(daily, dip_day=23, dip_hour=11)
    fine = run_kernel_backtest(daily, EnterOnce(), cfg, "1d", exec_df=hourly, exec_timeframe="1h")
    ftrade, = fine.trades
    assert ftrade["reason"] == "stop"
    assert fine.metrics["funding_ambiguous_exits"] == 0
    assert fine.metrics["funding_issue"] is None

    # signal timing preserved: same signal bar, same coarse entry bar, same
    # coarse exit bar — the fine stream changes resolution, never cadence
    assert ftrade["signal_bar"] == trade["signal_bar"] == 20
    assert ftrade["entry_bar"] == trade["entry_bar"]
    assert ftrade["exit_bar"] == trade["exit_bar"]
    # the fill-timing evidence proves the resolution change: the coarse exit
    # is stamped at the day's close, the fine exit inside the day — the hour
    # whose close follows the dip hour — strictly earlier, same coarse bar.
    # Instants compared as timestamps: fill fields are kernel nanoseconds and
    # pandas unit resolution is not the test's business.
    fill_coarse = pd.Timestamp(trade["exit_fill_ts_event"], unit="ns", tz="UTC")
    fill_fine = pd.Timestamp(ftrade["exit_fill_ts_event"], unit="ns", tz="UTC")
    assert fill_fine < fill_coarse
    assert fill_coarse == daily.index[23] + _DAY
    assert fill_fine == daily.index[23] + 12 * _HOUR
    # the equity curve keeps the coarse shape every consumer reads
    assert len(fine.equity) == len(daily)
    stream = fine.metrics["execution_stream"]
    assert stream["timeframe"] == "1h" and stream["gaps"] == 0
    assert stream["late_signal_reveals"] == 0 and stream["unmappable_fill_bars"] == 0


def test_fine_execution_keeps_the_ambiguity_check_fail_closed():
    """The check is preserved, not relaxed: dip in hour 15 of day 23 and the
    exit stamps at 16:00 — exactly when a settlement prints. Within the
    exit's fine hour the settlement's order against the fill is unknowable,
    so the run must still read untestable, now with full coverage."""
    daily = _flat_daily()
    daily.loc[daily.index[23], "low"] = 85.0
    daily = _funded_daily(daily)
    cfg = BTConfig(fee_pct=0.0)
    hourly = _hourly_exec(daily, dip_day=23, dip_hour=15)
    fine = run_kernel_backtest(daily, EnterOnce(), cfg, "1d", exec_df=hourly, exec_timeframe="1h")
    trade, = fine.trades
    assert trade["reason"] == "stop"
    assert fine.metrics["funding_ambiguous_exits"] == 1
    assert fine.metrics["funding_issue"] is not None


def test_fine_execution_rejects_incoherent_frame_pairs():
    daily = _flat_daily()
    hourly = _hourly_exec(daily, dip_day=23, dip_hour=11)
    cfg = BTConfig(fee_pct=0.0)
    # exec not strictly finer than the signal stream
    with pytest.raises(ValueError, match="strictly finer"):
        run_kernel_backtest(daily, EnterOnce(), cfg, "1d", exec_df=hourly, exec_timeframe="1d")
    # exec grid shifted off the signal grid — coarse closes are never fine
    # closes. The tape is padded one row EARLIER so the coverage checks pass
    # and the alignment check is what actually fires: a bare +30 minute shift
    # would fail the starts-after check first and test nothing about grids.
    shifted = hourly.copy()
    shifted.index = shifted.index + pd.Timedelta(minutes=30)
    pad = hourly.iloc[[0]].copy()
    pad.index = pd.DatetimeIndex([shifted.index[0] - _HOUR])
    shifted = pd.concat([pad, shifted])
    with pytest.raises(ValueError, match="aligned"):
        run_kernel_backtest(daily, EnterOnce(), cfg, "1d", exec_df=shifted, exec_timeframe="1h")
    # exec tape ending early leaves positions unable to exit the window
    with pytest.raises(ValueError, match="ends before"):
        run_kernel_backtest(daily, EnterOnce(), cfg, "1d", exec_df=hourly.iloc[:-48], exec_timeframe="1h")
    # exec tape starting late cannot span the first coarse bar
    with pytest.raises(ValueError, match="starts after"):
        run_kernel_backtest(daily, EnterOnce(), cfg, "1d", exec_df=hourly.iloc[48:], exec_timeframe="1h")
    # the pair is a pair — half of it is a programming error, not a default
    with pytest.raises(ValueError, match="pair"):
        run_kernel_backtest(daily, EnterOnce(), cfg, "1d", exec_timeframe="1h")


def _execution_ticks(daily, dip_day, dip_hour, dip_minute=30):
    """Hourly spaced real-trade evidence consistent with `_flat_daily`.

    Ordinary ticks mark price discovery at half past each hour; the engineered
    dip is one real trade at 85. These rows stand in for forward-collected
    venue executions and are deliberately not synthetic OHLC candles.
    """
    start = daily.index[0]
    rows = []
    for hour in range(len(daily) * 24):
        ts = start + hour * _HOUR + pd.Timedelta(minutes=30)
        price = 100.0
        if hour == dip_day * 24 + dip_hour:
            ts = start + hour * _HOUR + pd.Timedelta(minutes=dip_minute)
            price = 85.0
        rows.append({
            "ts_event": int(ts.value),
            "price": price,
            "size": 1.0,
            "side": "seller",
        })
    return pd.DataFrame(rows).sort_values("ts_event").reset_index(drop=True)


def test_certified_tick_execution_resolves_intrabar_exit_ordering():
    """Exact executions order the protective stop against hourly funding.

    Coarse daily OHLC knows only that the stop and an 8h settlement share a
    day. The certified trade tape says the fill happened at 11:30, before the
    16:00 settlement, so exact validation clears that ambiguity without
    changing the fail-closed equality rule.
    """
    daily = _flat_daily()
    daily.loc[daily.index[23], "low"] = 85.0
    daily = _funded_daily(daily)
    cfg = BTConfig(fee_pct=0.0)
    coarse = run_kernel_backtest(daily, EnterOnce(), cfg, "1d")
    assert coarse.metrics["funding_ambiguous_exits"] == 1

    ticks = _execution_ticks(daily, dip_day=23, dip_hour=11)
    exact = run_kernel_backtest(daily, EnterOnce(), cfg, "1d", exec_ticks=ticks)
    trade, = exact.trades
    assert trade["reason"] == "stop"
    assert exact.metrics["funding_ambiguous_exits"] == 0
    assert exact.metrics["funding_issue"] is None
    assert pd.Timestamp(trade["exit_fill_ts_event"], unit="ns", tz="UTC") == daily.index[23] + 11 * _HOUR + pd.Timedelta(minutes=30)
    stream = exact.metrics["execution_stream"]
    assert stream["mode"] == "certified_ticks"
    assert stream["trade_ticks"] == len(ticks)
    assert trade["signal_bar"] == coarse.trades[0]["signal_bar"] == 20
    assert trade["entry_bar"] == coarse.trades[0]["entry_bar"]
    assert trade["exit_bar"] == coarse.trades[0]["exit_bar"]
    assert len(exact.equity) == len(daily)


def test_certified_tick_execution_keeps_exact_settlement_ties_fail_closed():
    """A tick timestamp equal to a settlement still has no venue ordering.

    Forward collection supplies exact times, not exchange matching/funding
    sequence numbers. Equality therefore remains untestable: the certification
    path improves resolution but must never relax the ambiguity gate.
    """
    daily = _flat_daily()
    daily.loc[daily.index[23], "low"] = 85.0
    daily = _funded_daily(daily)
    cfg = BTConfig(fee_pct=0.0)
    ticks = _execution_ticks(daily, dip_day=23, dip_hour=16, dip_minute=0)
    exact = run_kernel_backtest(daily, EnterOnce(), cfg, "1d", exec_ticks=ticks)
    trade, = exact.trades
    assert trade["reason"] == "stop"
    assert pd.Timestamp(trade["exit_fill_ts_event"], unit="ns", tz="UTC") == daily.index[23] + 16 * _HOUR
    assert exact.metrics["funding_ambiguous_exits"] == 1
    assert exact.metrics["funding_issue"] is not None
