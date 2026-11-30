import json
import sys

import numpy as np
import pandas as pd
import pytest

from scripts import spy_calendar_dip_strategies as study


def _synthetic_ohlc(periods=320, seed=11):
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
    idx = 260
    before = study.weights(prices, dates, rule)[:idx + 1].copy()

    mutated = prices.copy()
    mutated[idx:] *= 5.0
    mutated[idx:, 1] *= 1.5
    mutated[idx:, 3] = mutated[idx:, 2]
    after = study.weights(mutated, dates, rule)[:idx + 1]
    np.testing.assert_array_equal(after, before)


def test_turn_of_month_holds_exact_four_session_window():
    dates = pd.bdate_range("2024-01-02", "2024-02-29")
    mask = study._tom_hold_mask(dates)
    jan = dates[dates.month == 1]
    feb = dates[dates.month == 2]
    # Last 2 sessions of Jan hold (enter at -2 close, stay long at -1 close)
    assert not mask[dates.get_loc(jan[-3])]
    assert mask[dates.get_loc(jan[-2])]
    assert mask[dates.get_loc(jan[-1])]
    # First 2 sessions of Feb hold, exit at close of 3rd session
    assert mask[dates.get_loc(feb[0])]
    assert mask[dates.get_loc(feb[1])]
    assert not mask[dates.get_loc(feb[2])]


def test_rsi2_dip_enters_in_uptrend_oversold_and_exits_above_sma5():
    dates = pd.bdate_range("2022-01-03", periods=250)
    close = np.tile(np.linspace(100., 160., 250)[:, None], (1, len(study.ASSETS)))
    # Sharp 2-day pullback on SPY while still above SMA(200)
    close[220, 0] = 148.
    close[221, 0] = 140.
    # Bounce above SMA(5) on day 223
    close[222, 0] = 141.
    close[223, 0] = 158.
    prices = np.stack([close, close * 1.01, close * 0.99, close], axis=1)

    w = study.weights(prices, dates, "spy_qqq_rsi2_dip")
    assert w[220, 0] == 0.
    assert w[221, 0] == pytest.approx(0.5)
    assert w[222, 0] == pytest.approx(0.5)
    assert w[223, 0] == pytest.approx(0.5)
    assert w[224, 0] == 0.


@pytest.mark.parametrize("rule,max_gross", [
    ("spy_tom_cash", 1.0 + 1e-12),
    ("spy_tom_overlay", 1.25 + 1e-12),
    ("spy_qqq_rsi2_dip", 1.0 + 1e-12),
    ("spy_qqq_dip_overlay", 1.25 + 1e-12),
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
