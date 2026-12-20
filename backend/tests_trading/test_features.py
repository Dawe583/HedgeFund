import numpy as np
import pandas as pd
import pytest

from trading import features
from trading.features import atr, build_features, candles_to_df, make_labels, rsi


@pytest.fixture
def ohlcv():
    rng = np.random.default_rng(42)
    n = 500
    close = np.cumsum(rng.normal(0, 5, n)) + 50_000
    high = close * (1 + np.abs(rng.normal(0, 0.002, n)))
    low = close * (1 - np.abs(rng.normal(0, 0.002, n)))
    open_ = np.concatenate([[close[0]], close[:-1]])
    vol = np.abs(rng.normal(1000, 200, n))
    idx = pd.date_range("2026-01-01", periods=n, freq="4h", tz="UTC")
    return pd.DataFrame(
        {"open": open_, "high": high, "low": low, "close": close, "volume": vol},
        index=idx,
    )


def test_rsi_bounds(ohlcv):
    r = rsi(ohlcv["close"], 14).dropna()
    assert ((r >= 0) & (r <= 100)).all()


def test_rsi_monotone_rising_is_hundred():
    rising = pd.Series(np.arange(100.0, 140.0, 1.0))
    assert rsi(rising, 14).iloc[-1] == pytest.approx(100.0)
    flat = pd.Series([100.0] * 40)
    assert rsi(flat, 14).iloc[-1] == pytest.approx(50.0)


def test_atr_positive(ohlcv):
    assert (atr(ohlcv, 14).dropna() > 0).all()


def test_build_features_columns(ohlcv):
    feats = build_features(ohlcv)
    for col in ("ema_sep", "rsi", "atr_pct", "rvol", "regime", "range_pos"):
        assert col in feats.columns


def test_labels_shape(ohlcv):
    labels = make_labels(ohlcv, horizon=6)
    assert len(labels) == len(ohlcv)
    assert set(labels.unique()) <= {-1, 0, 1}


def test_labels_keep_upper_priority_and_require_full_forward_window(monkeypatch):
    bars = pd.DataFrame({
        "close": [100.0] * 7,
        "high": [100.0, np.nan, 110.0, 100.0, 100.0, 100.0, 100.0],
        "low": [100.0, 90.0, 90.0, 90.0, 100.0, 100.0, 90.0],
    })
    monkeypatch.setattr(features, "atr", lambda df, n: pd.Series(10.0, index=df.index))
    assert make_labels(bars, horizon=2, rr=1.0).tolist() == [1, 1, -1, 0, -1, 0, 0]


def test_native_labels_match_fallback(monkeypatch, ohlcv):
    native = pytest.importorskip("hedgefund_native").barrier_labels
    assert features._native_barrier_labels is native
    calls = []

    def traced(*args):
        calls.append(args[-2])
        return native(*args)

    monkeypatch.setattr(features, "_native_barrier_labels", traced)
    ohlcv.iloc[80, ohlcv.columns.get_loc("close")] = np.nan
    ohlcv.iloc[97, ohlcv.columns.get_loc("high")] = np.nan
    ohlcv.iloc[99, ohlcv.columns.get_loc("low")] = np.nan
    for bars in (ohlcv, ohlcv.iloc[::-2]):
        for horizon in (1, 6, 24, len(bars), len(bars) + 1):
            actual = make_labels(bars, horizon=horizon)
            with monkeypatch.context() as patch:
                patch.setattr(features, "_native_barrier_labels", None)
                expected = make_labels(bars, horizon=horizon)
            pd.testing.assert_series_equal(actual, expected)
    assert calls == [1, 6, 24] * 2


def test_labels_keep_fallback_for_other_dtypes(monkeypatch, ohlcv):
    bars = ohlcv.astype(np.float32)
    monkeypatch.setattr(features, "_native_barrier_labels", None)
    expected = make_labels(bars)

    def unexpected(*args):
        pytest.fail("float32 prices must not be widened for the native path")

    monkeypatch.setattr(features, "_native_barrier_labels", unexpected)
    pd.testing.assert_series_equal(make_labels(bars), expected)


def test_candles_roundtrip(ohlcv):
    rows = [
        {
            "open_time": idx,
            "open": r.open,
            "high": r.high,
            "low": r.low,
            "close": r.close,
            "volume": r.volume,
        }
        for idx, r in ohlcv.iterrows()
    ]
    df = candles_to_df(rows)
    assert len(df) == len(ohlcv)
