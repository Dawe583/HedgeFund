"""Frame integrity — what a bar must be before it becomes frame truth.

`IncrementalFrame` is the shared live bar input for every desk (main Binance
BTC, the Hyperliquid crypto desks, the TradFlow bots) and its rows are handed
to the strategy as `frame.iloc[:i+1]` keyed by *global* bar index. Three
paths reach it: seeded history, REST gap backfill and the live bar stream.

A corrupt bar is not a smaller problem than a missing one: NaN propagates
through every EMA, rvol and vol_z downstream, and the positional contract
survives a missing slot but not a corrupt one. So the boundary is pinned
here — a bar that is not a valid price series is refused before its key is
committed, which lets the next bar's gap check recover the slot from REST
(existing machinery, no new counter), and nothing non-finite ever reaches
`build_features`.
"""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from trading.desk.frame import IncrementalFrame

H4 = pd.Timedelta(hours=4).value
STEP = pd.Timedelta(hours=4)
T0 = pd.Timestamp("2026-01-01", tz="UTC")
OHLCV = ["open", "high", "low", "close", "volume"]


def _candle(i: int, **over) -> dict:
    """One valid seed/backfill candle at grid slot i (OHLC envelope holds)."""
    row = {
        "open_time": T0 + i * STEP,
        "open": 100.0 + i,
        "high": 101.0 + i,
        "low": 99.0 + i,
        "close": 100.0 + i,
        "volume": 10.0 + i,
    }
    row.update(over)
    return row


def _bar(i: int, **over) -> SimpleNamespace:
    """The same candle as a closed kernel bar (ts_event at the open)."""
    candle = _candle(i, **over)
    return SimpleNamespace(
        ts_event=int(candle["open_time"].value),
        **{key: candle[key] for key in OHLCV},
    )


def _keys(frame: IncrementalFrame) -> list[pd.Timestamp]:
    return list(frame.frame().index)


def _seeded(n: int, **kwargs) -> IncrementalFrame:
    frame = IncrementalFrame(H4, **kwargs)
    frame.seed([_candle(i) for i in range(n)])
    return frame


def _ohlcv_finite(frame: IncrementalFrame) -> bool:
    return bool(np.isfinite(frame.frame()[OHLCV].to_numpy()).all())


def test_nonfinite_live_bar_is_refused_before_its_key_is_committed():
    frame = _seeded(3)
    before = frame.frame().copy()

    frame.on_bar_close(_bar(3, high=float("nan"), close=float("nan")))

    assert len(frame) == 3
    pd.testing.assert_frame_equal(frame.frame(), before)
    # the corrupt print never owned its key: the same bar re-delivered valid
    # is accepted instead of being dropped as a duplicate
    frame.on_bar_close(_bar(3))
    assert len(frame) == 4
    assert _keys(frame) == [T0 + i * STEP for i in range(4)]
    assert _ohlcv_finite(frame)


def test_refused_live_bar_is_recovered_by_the_gap_backfill():
    calls: list[tuple[int, int]] = []

    def backfill(after_ns: int, before_ns: int) -> list[dict]:
        calls.append((after_ns, before_ns))
        return [_candle(3)]

    frame = _seeded(3, backfill=backfill)
    frame.on_bar_close(_bar(3, low=float("inf")))
    frame.on_bar_close(_bar(4))

    assert calls == [(int((T0 + 2 * STEP).value), int((T0 + 4 * STEP).value))]
    assert _keys(frame) == [T0 + i * STEP for i in range(5)]
    assert frame.backfilled_bars == 1
    assert frame.missed_bars == 0
    assert _ohlcv_finite(frame)


def test_refused_live_bar_without_recovery_is_counted_as_missed():
    frame = _seeded(3)  # no backfill wired — the slot cannot be recovered
    frame.on_bar_close(_bar(3, close=float("nan")))
    frame.on_bar_close(_bar(4))

    assert frame.missed_bars == 1
    assert frame.backfilled_bars == 0
    assert _keys(frame) == [T0 + i * STEP for i in (0, 1, 2, 4)]
    assert _ohlcv_finite(frame)


def test_recovered_bar_leaves_the_decision_features_finite():
    """The point of the refusal: a corrupt print never reaches build_features,
    so the row the strategy decides on stays a number (warm-up included)."""
    frame = _seeded(100, backfill=lambda *_: [_candle(100)])
    frame.on_bar_close(_bar(100, close=float("nan")))
    frame.on_bar_close(_bar(101))

    last = frame.frame().iloc[-1]
    decision_inputs = ["open", "high", "low", "close", "ema_fast", "atr_pct", "rvol", "vol_z", "regime"]
    assert frame.backfilled_bars == 1
    assert frame.frame()["close"].notna().all()  # NaN here poisons every rolling window
    assert np.isfinite(last[decision_inputs].to_numpy(dtype=float)).all()


@pytest.mark.parametrize(
    "broken",
    [
        {"close": float("nan")},
        {"high": float("inf")},
        {"low": float("-inf")},
        {"volume": float("nan")},
        {"low": 110.0, "high": 90.0},  # inverted bar
        {"close": 105.0},  # close above the bar's high — range_pos would exceed 1
        {"open": 0.0},  # zero price
        {"volume": -1.0},
        {"open": None},  # field arrived empty
    ],
)
def test_bar_that_is_not_a_price_series_is_refused(broken):
    frame = _seeded(3)

    frame.on_bar_close(_bar(3, **broken))

    assert len(frame) == 3
    assert frame._last_open_ns == int((T0 + 2 * STEP).value)
    assert _ohlcv_finite(frame)


def test_bar_missing_a_field_is_refused_instead_of_raising():
    frame = _seeded(3)
    candle = _candle(3)
    bar = SimpleNamespace(
        ts_event=int(candle["open_time"].value),
        **{key: candle[key] for key in ("high", "low", "close", "volume")},
    )

    frame.on_bar_close(bar)

    assert len(frame) == 3
    assert frame._last_open_ns == int((T0 + 2 * STEP).value)


def test_seed_orders_history_and_refuses_keys_it_already_passed():
    frame = IncrementalFrame(H4)
    frame.seed([_candle(2), _candle(0), _candle(1)])

    assert frame.frame().index.is_monotonic_increasing
    assert _keys(frame) == [T0 + i * STEP for i in range(3)]
    assert frame.frame()["open"].tolist() == [100.0, 101.0, 102.0]
    assert frame._last_open_ns == int((T0 + 2 * STEP).value)

    frame.on_bar_close(_bar(2))  # already present — a duplicate, not a bar
    assert len(frame) == 3
    frame.on_bar_close(_bar(3))
    assert len(frame) == 4
    assert frame.frame().index.is_monotonic_increasing


def test_seed_refuses_invalid_history_rows():
    frame = IncrementalFrame(H4)
    frame.seed([_candle(0), _candle(1, close=float("nan")), _candle(2)])

    assert _keys(frame) == [T0, T0 + 2 * STEP]
    assert frame._last_open_ns == int((T0 + 2 * STEP).value)
    assert _ohlcv_finite(frame)
    # a refused history row leaves the same hole an unrecovered stream bar
    # does — the desk's missed-bars budget must see it, or the seed path is
    # the one entry path that loses bars silently
    assert frame.missed_bars == 1


def test_seed_counts_every_refused_row_and_no_duplicate():
    frame = IncrementalFrame(H4)
    frame.seed([_candle(0), _candle(1, low=float("inf")), _candle(2, volume=-1.0), _candle(3)])
    frame.seed([_candle(3)])  # already present: a duplicate is not a hole

    assert _keys(frame) == [T0, T0 + 3 * STEP]
    assert frame.missed_bars == 2


def test_backfill_that_returns_an_invalid_row_stays_counted_as_missed():
    frame = _seeded(3, backfill=lambda *_: [_candle(3, high=float("nan"))])
    frame.on_bar_close(_bar(4))

    assert frame.backfilled_bars == 0
    assert frame.missed_bars == 1
    assert T0 + 3 * STEP not in _keys(frame)
    assert _ohlcv_finite(frame)


def test_nonfinite_venue_baseline_does_not_replace_the_wire_volume():
    """The flow writer's baseline is the last write into a frame row; a NaN
    volume there would poison vol_z exactly like a NaN bar would."""
    frame = _seeded(3, flow_writer=lambda ts, row: (None, float("nan")))
    frame.add_quote_flow(int((T0 + 3 * STEP).value) + 1, 100.0, 101.0, 2.0, 3.0)

    frame.on_bar_close(_bar(3))

    assert frame.frame().iloc[-1]["volume"] == 13.0  # the wire candle's volume
    assert _ohlcv_finite(frame)


def test_duplicate_and_out_of_order_live_bars_never_grow_the_frame():
    frame = _seeded(3)
    frame.on_bar_close(_bar(3))
    frame.on_bar_close(_bar(3))
    frame.on_bar_close(_bar(1))

    assert len(frame) == 4
    assert frame.missed_bars == 0
    assert frame.backfilled_bars == 0
    assert _keys(frame) == [T0 + i * STEP for i in range(4)]

