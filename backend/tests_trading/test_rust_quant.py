"""Q-family Rust engine contract: causality, determinism, bot wiring."""

import numpy as np
import pandas as pd
import pytest

from trading.bots.rust_quant_bot import RustQuantEnsemble

native = pytest.importorskip("hedgefund_native")


@pytest.fixture
def frame():
    rng = np.random.default_rng(7)
    n = 900
    close = 100 * np.exp(np.cumsum(rng.normal(0, 0.01, n)))
    idx = pd.date_range("2024-01-01", periods=n, freq="4h", tz="UTC")
    return pd.DataFrame({"close": close, "atr_pct": np.full(n, 0.01)}, index=idx)


def _native_args(close, atr):
    return (close, atr, [84, 168, 336], 42, 1.0, 0.0, 1.0, 0.5, 0.2, 8.0)


def test_causality_prefix_invariance(frame):
    """The series computed on a truncation must agree with the full-frame
    series at every shared index — the engine is a pure function of the
    causal prefix, never of the future."""
    close = frame["close"].values
    atr = frame["atr_pct"].values
    full = native.quant_ensemble_signals(*_native_args(close, atr))
    for cut in (400, 600, 899):
        part = native.quant_ensemble_signals(*_native_args(close[:cut], atr[:cut]))
        assert (full[:cut] == part).all()


def test_output_codes_and_determinism(frame):
    close = frame["close"].values
    atr = frame["atr_pct"].values
    a = native.quant_ensemble_signals(*_native_args(close, atr))
    b = native.quant_ensemble_signals(*_native_args(close, atr))
    assert (a == b).all()
    assert set(np.unique(a)) <= {0, 1, 2, 3}


def test_constant_tape_no_trades():
    n = 600
    close = np.full(n, 100.0)
    atr = np.full(n, 0.01)
    out = native.quant_ensemble_signals(*_native_args(close, atr))
    # zero momentum and zero deviation can never fire an entry
    assert not (out == 1).any() and not (out == 2).any()


def test_strong_uptrend_go_long():
    n = 600
    close = 100 * np.exp(np.cumsum(np.full(n, 0.002)))
    atr = np.full(n, 0.005)
    out = native.quant_ensemble_signals(*_native_args(close, atr))
    assert (out[400:] == 1).any()
    assert not (out == 2).any()


def test_inject_frame_carries_the_causal_series(frame):
    bot = RustQuantEnsemble()
    injected = bot.inject_frame(frame, "BTCUSDT")
    close = frame["close"].values
    atr = frame["atr_pct"].values
    expected = native.quant_ensemble_signals(*_native_args(close, atr))
    assert bot.series_column in injected
    assert (injected[bot.series_column].to_numpy() == expected).all()
    for cut in (400, 600, 899):
        sig = bot.signal(cut, injected.iloc[: cut + 1])
        code = int(expected[cut])
        if code in (1, 2, 3):
            assert sig is not None
        else:
            assert sig is None


def test_bot_maps_codes_to_signals(frame):
    bot = RustQuantEnsemble()
    close = frame["close"].values
    atr = frame["atr_pct"].values
    series = native.quant_ensemble_signals(*_native_args(close, atr))
    sides = {1: "long", 2: "short", 3: "flat"}
    checked = 0
    for i in range(len(frame)):
        code = int(series[i])
        sig = bot.signal(i, frame.iloc[: i + 1])
        if code in sides:
            assert sig is not None and sig.side == sides[code]
            checked += 1
        else:
            assert sig is None
    assert checked > 0


def test_bot_vol_floor_blocks_dead_market():
    bot = RustQuantEnsemble()
    n = 600
    close = 100 * np.exp(np.cumsum(np.full(n, 0.0005)))
    idx = pd.date_range("2024-01-01", periods=n, freq="4h", tz="UTC")
    df = pd.DataFrame({"close": close, "atr_pct": np.full(n, 0.001)}, index=idx)  # 0.1% < floor 0.2%
    for i in (400, 500, 599):
        assert bot.signal(i, df.iloc[: i + 1]) is None
