import math

import pandas as pd
import pytest

from trading.backtest.engine import BTConfig, Signal
from trading.funding import attach_funding, funding_coverage_issue, funding_schedule
from trading.kernel import TIMEFRAME_NS, run_kernel_backtest
from trading.research import validate_core

_DAY = pd.Timedelta(days=1)
_HOUR = pd.Timedelta(hours=1)


def _candles(days):
    index = pd.date_range("2025-01-01", periods=days, freq="1D", tz="UTC").as_unit("us")
    return pd.DataFrame({"open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0,
                         "volume": 1000.0, "atr_pct": 0.01}, index=index)


def _attach(frame, events):
    tape = pd.DataFrame(events, columns=["funding_time", "rate", "mark_price"]).set_index("funding_time")
    return attach_funding(frame, tape, TIMEFRAME_NS["1d"])


def test_funding_coverage_checks_exact_events_in_the_measured_window():
    frame = _candles(3)
    frame.attrs["instrument_type"] = "perp"
    end = frame.index[-1] + _DAY
    # An exchange print may arrive a few milliseconds after a nominal slot.
    times = list(pd.date_range(frame.index[0] + 8 * _HOUR, end, freq="8h").as_unit("ns"))
    times[2] += pd.Timedelta(milliseconds=2)
    joined = _attach(frame, [(t, 0.001, 110.0) for t in times])
    schedule = funding_schedule(joined)
    assert [event[0] for event in schedule] == [t.value for t in times]
    assert funding_coverage_issue(joined, schedule, TIMEFRAME_NS["1d"]) is None
    late = _attach(frame, [(t, 0.001, 110.0) for t in times[3:]])
    missing = _attach(frame, [(t, 0.001, 110.0) for t in times if t != times[4]])
    assert funding_coverage_issue(late, funding_schedule(late), TIMEFRAME_NS["1d"])
    assert funding_coverage_issue(missing, funding_schedule(missing), TIMEFRAME_NS["1d"])


@pytest.mark.parametrize("side, sign", [("long", -1), ("short", 1)])
def test_funding_cash_at_settlement_and_trade_pnl_share_one_accounting(side, sign):
    class OneTrade:
        def signal(self, i, df):
            if i == 20:
                return Signal(side=side, confidence=0.9, stop_atr=10.0, tp_rr=10.0)
            if i == 23:
                return Signal(side="flat")
            return None

    frame = _candles(28)
    cfg = BTConfig(fee_pct=0.0)
    base = run_kernel_backtest(frame, OneTrade(), cfg, "1d")
    entry, = base.trades
    opened = entry["entry_time"] + _DAY
    closed = entry["exit_time"] + _DAY
    funded = _attach(frame, [
        (opened, 0.1, 100.0),  # exact tie: settle before the entry
        (opened + 8 * _HOUR, 0.001, 110.0),
        (opened + 16 * _HOUR, 0.002, 120.0),
        (closed, -0.001, 130.0),  # exact tie: settle before the exit
        (closed + 8 * _HOUR, 0.1, 100.0),
    ])
    result = run_kernel_backtest(funded, OneTrade(), cfg, "1d")
    trade, = result.trades
    early = sign * entry["qty"] * (0.001 * 110 + 0.002 * 120)
    total = early + sign * entry["qty"] * (-0.001 * 130)
    assert trade["funding_pnl"] == pytest.approx(total)
    assert trade["pnl"] - entry["pnl"] == pytest.approx(total)
    assert (result.equity - base.equity).iloc[entry["entry_bar"] + 1] == pytest.approx(early)
    assert result.equity.iloc[-1] == pytest.approx(cfg.initial_equity + trade["pnl"])
    assert math.isfinite(result.metrics["sharpe"])


def test_daily_stop_with_same_bar_settlement_is_not_certifiable():
    class EnterOnce:
        def signal(self, i, df):
            return Signal(side="long", confidence=0.9) if i == 20 else None

    frame = _candles(27)
    frame.attrs.update(instrument_type="perp", venue="binance-usdm")
    frame.loc[frame.index[23], "low"] = 85.0
    times = pd.date_range(frame.index[0] + 8 * _HOUR, frame.index[-1] + _DAY, freq="8h")
    funded = _attach(frame, [(t, 0.001, 100.0) for t in times])
    result = validate_core(EnterOnce(), "test", "BTCUSDT", "1d", "sqlite:///:memory:", df=funded)
    assert result["result"].trades[0]["reason"] == "stop"
    assert result["verdict"] == "untestable"
    assert result["validation_payload"]["funding"]["funding_ambiguous_exits"] == 1
