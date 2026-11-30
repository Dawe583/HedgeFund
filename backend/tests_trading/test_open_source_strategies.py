import json
import sys

import numpy as np
import pandas as pd
import pytest

from scripts import open_source_strategies as study


def _synthetic_ohlc(periods=320, seed=7):
    rng = np.random.default_rng(seed)
    dates = pd.bdate_range("2022-01-03", periods=periods)
    returns = rng.normal(0.0005, 0.012, size=(periods, len(study.ASSETS)))
    close = 100. * np.cumprod(1 + returns, axis=0)
    open_ = close * (1 + rng.normal(0, 0.002, size=close.shape))
    high = np.maximum(open_, close) * (1 + rng.uniform(0.001, 0.01, size=close.shape))
    low = np.minimum(open_, close) * (1 - rng.uniform(0.001, 0.01, size=close.shape))
    prices = np.stack([open_, high, low, close], axis=1)
    return dates, prices


@pytest.mark.parametrize("rule", study.RULES)
def test_all_strategies_are_strictly_causal_on_execution_bar(rule):
    dates, prices = _synthetic_ohlc()
    rebalance_idx = np.flatnonzero(~dates.to_period("M").duplicated())[-1]
    before = study.weights(prices, dates, rule)[:rebalance_idx + 1].copy()

    mutated = prices.copy()
    mutated[rebalance_idx:] *= 5.0
    # Also break bar-internal ratios (IBS) on the execution bar and after.
    mutated[rebalance_idx:, 1] *= 1.5
    mutated[rebalance_idx:, 3] = mutated[rebalance_idx:, 2]
    after = study.weights(mutated, dates, rule)[:rebalance_idx + 1]
    np.testing.assert_array_equal(after, before)


def test_vaa_rotates_defensively_when_any_offensive_asset_is_negative():
    dates = pd.bdate_range("2022-01-03", periods=300)
    close = np.tile(np.linspace(100., 150., 300)[:, None], (1, len(study.ASSETS)))
    close[:, 1] = np.linspace(100., 180., 300)  # QQQ strongest offensive
    prices = np.stack([close, close * 1.01, close * 0.99, close], axis=1)
    i = np.flatnonzero(~dates.to_period("M").duplicated())[-1]

    w_on = study.weights(prices, dates, "keller_vaa")[i]
    assert w_on.tolist() == [0., 1., 0., 0., 0., 0., 0.]

    # Make one offensive asset (GLD, index 5) negative -> must rotate to strongest defensive (TLT/XLU)
    prices[:, :, 5] = np.linspace(150., 100., 300)[:, None]
    prices[:, :, 6] = np.linspace(100., 160., 300)[:, None]  # TLT positive
    w_off = study.weights(prices, dates, "keller_vaa")[i]
    assert w_off.tolist() == [0., 0., 0., 0., 0., 0., 1.]

    # If defensive assets are also non-positive -> 100% cash
    prices[:, :, 4] = np.linspace(150., 100., 300)[:, None]
    prices[:, :, 6] = np.linspace(150., 100., 300)[:, None]
    w_cash = study.weights(prices, dates, "keller_vaa")[i]
    assert w_cash.tolist() == [0.] * len(study.ASSETS)


def test_ibs_trend_enters_on_low_ibs_uptrend_and_exits_on_high_ibs():
    dates = pd.bdate_range("2022-01-03", periods=260)
    close = np.tile(np.linspace(100., 140., 260)[:, None], (1, len(study.ASSETS)))
    high = close + 2.
    low = close - 2.
    # Day 220: low IBS (close near low) on SPY -> enter on day 221
    high[220, 0] = close[220, 0] + 10.
    low[220, 0] = close[220, 0] - 0.5
    # Day 222: high IBS (close near high) on SPY -> exit on day 223
    high[222, 0] = close[222, 0] + 0.5
    low[222, 0] = close[222, 0] - 10.
    prices = np.stack([close, high, low, close], axis=1)

    w = study.weights(prices, dates, "qc_ibs_trend")
    assert w[220, 0] == 0.
    assert w[221, 0] == pytest.approx(0.25)
    assert w[222, 0] == pytest.approx(0.25)
    assert w[223, 0] == 0.


@pytest.mark.parametrize("rule,max_gross", [
    ("pysystemtrade_ewmac", 1.0 + 1e-12),
    ("keller_vaa", 1.0 + 1e-12),
    ("quantjourney_vol_trend", 1.25 + 1e-12),
    ("tsmom_moskowitz", 1.0 + 1e-12),
    ("qc_ibs_trend", 1.0 + 1e-12),
])
def test_weights_respect_non_negativity_and_gross_caps(rule, max_gross):
    dates, prices = _synthetic_ohlc()
    w = study.weights(prices, dates, rule)
    valid = w[~np.isnan(w).all(axis=1)]
    assert len(valid) > 0
    assert (valid >= 0).all()
    assert (valid.sum(axis=1) <= max_gross).all()


def test_test_phase_checks_code_lock_before_downloading(monkeypatch, tmp_path):
    lock = tmp_path / "lock.json"
    lock.write_text(json.dumps({"code_sha256": "wrong"}))
    monkeypatch.setattr(study, "download", lambda *_: pytest.fail("download before lock check"))
    monkeypatch.setattr(sys, "argv", ["study", "test", "--lock", str(lock),
                                       "--save-input", str(tmp_path / "inputs.json")])
    with pytest.raises(SystemExit, match="2"):
        study.main()
