"""Distinct cross-asset lead-lag engine kernel and replay contracts."""

import numpy as np
import pandas as pd
import pytest

from trading.leadlag_engine import (
    LeadLagTapes,
    LeadLagValidationError,
    _reference_fit,
    _reference_replay,
    aggregate_four_hour,
    fit_leadlag,
    fit_leadlag_pair,
    replay_leadlag,
)

native = pytest.importorskip("hedgefund_native")


def synthetic_tapes(n=80, seed=4):
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2026-06-01", periods=n * 4, freq="1h", tz="UTC")
    frames = {}
    funding = {}
    closes = {}
    for asset_i, asset in enumerate(("BTC", "ETH", "SOL")):
        base = (100 + asset_i * 20) * np.exp(np.cumsum(rng.normal(0.0001, 0.002, len(idx))))
        open_ = base * (1 + rng.normal(0, 0.0002, len(idx)))
        close = base * (1 + rng.normal(0, 0.0002, len(idx)))
        high = np.maximum(open_, close) * 1.001
        low = np.minimum(open_, close) * 0.999
        frames[asset] = pd.DataFrame({"open": open_, "high": high, "low": low, "close": close, "volume": 1.0}, index=idx)
        funding[asset] = pd.Series(rng.normal(0.00001, 0.00002, len(idx)), index=idx)
        closes[asset] = close
    return aggregate_four_hour(frames, funding)


def test_native_fit_matches_python_reference():
    tapes = synthetic_tapes()
    got = native.leadlag_fit(tapes.close, 1.0)
    expected = _reference_fit(tapes.close, 1.0)
    np.testing.assert_allclose(np.asarray(got), expected, rtol=0, atol=1e-9)


def test_pair_fit_uses_only_the_two_named_markets_and_rust_replay_keeps_eth_flat():
    tapes = synthetic_tapes()
    coefficients = fit_leadlag_pair(tapes.close, ("BTC", "SOL"), ridge=1.0)

    assert np.isfinite(coefficients).all()
    np.testing.assert_allclose(coefficients[1], np.zeros(5), atol=0.0)
    # BTC's ETH slots and SOL's ETH slots stay zero; the cross-pair slots are fitted.
    assert coefficients[0, 1] == pytest.approx(0.0)
    assert coefficients[0, 2] == pytest.approx(0.0)
    assert coefficients[2, 3] == pytest.approx(0.0)
    assert coefficients[2, 4] == pytest.approx(0.0)
    assert abs(coefficients[0, 3]) + abs(coefficients[0, 4]) > 0
    assert abs(coefficients[2, 1]) + abs(coefficients[2, 2]) > 0

    result = replay_leadlag(tapes, coefficients)
    assert result.weights["ETH"].abs().max() == pytest.approx(0.0)


def test_pair_fit_rejects_an_asset_outside_the_fixed_universe():
    tapes = synthetic_tapes()
    with pytest.raises(LeadLagValidationError):
        fit_leadlag_pair(tapes.close, ("BTC", "XAU"), ridge=1.0)


def test_native_replay_matches_python_reference():
    tapes = synthetic_tapes()
    coefficients = fit_leadlag(tapes.close, ridge=1.0)
    args = (tapes.open, tapes.close, tapes.hourly_open, tapes.funding_rate, coefficients)
    got = native.leadlag_replay(*args, 20, 0.25, 0.60, 24.5)
    expected = _reference_replay(
        *args, vol_window=20, max_asset_weight=0.25, max_gross_weight=0.60, fee_bps=24.5,
    )
    for actual, exp in zip(got[:4], expected[:4], strict=True):
        np.testing.assert_allclose(np.asarray(actual), exp, rtol=0, atol=1e-9)
    assert got[4] == pytest.approx(expected[4], rel=1e-10)


def test_fixed_coefficient_replay_is_prefix_invariant_before_terminal_exit():
    tapes = synthetic_tapes(100, seed=8)
    coefficients = fit_leadlag(tapes.close[:60], ridge=1.0)
    full = replay_leadlag(tapes, coefficients)
    cut = 80
    part = replay_leadlag(
        LeadLagTapes(
            open=tapes.open[:cut], close=tapes.close[:cut],
            hourly_open=tapes.hourly_open[:cut * 4], funding_rate=tapes.funding_rate[:cut * 4],
            times=tapes.times[:cut],
        ),
        coefficients,
    )
    np.testing.assert_allclose(full.equity.iloc[:cut - 1], part.equity.iloc[:-1], rtol=0, atol=1e-10)


def test_positive_funding_costs_long_positions_and_negative_units_are_paid():
    tapes = synthetic_tapes(40, seed=9)
    tapes.funding_rate[:] = 0.001
    coefficients = np.ones((3, 5)) * 100
    result = replay_leadlag(tapes, coefficients, max_asset_weight=0.2, max_gross_weight=0.6)
    assert result.funding.iloc[-1] < 0
    coefficients[:, 0] = -100
    result = replay_leadlag(tapes, coefficients, max_asset_weight=0.2, max_gross_weight=0.6)
    assert result.weights.abs().max().max() > 0
    assert result.funding.iloc[-1] > 0


def test_zero_signal_has_no_costs_or_positions():
    tapes = synthetic_tapes(40, seed=10)
    result = replay_leadlag(tapes, np.zeros((3, 5)))
    assert result.equity.iloc[-1] == pytest.approx(1.0)
    assert result.costs.iloc[-1] == pytest.approx(0.0)
    assert result.turnover == pytest.approx(0.0)
    assert result.weights.abs().max().max() == pytest.approx(0.0)


def test_incomplete_alignment_fails_closed():
    tapes = synthetic_tapes(8, seed=11)
    bad = LeadLagTapes(
        open=tapes.open[:-1], close=tapes.close,
        hourly_open=tapes.hourly_open, funding_rate=tapes.funding_rate,
        times=tapes.times,
    )
    with pytest.raises((LeadLagValidationError, ValueError)):
        replay_leadlag(bad, np.zeros((3, 5)))
