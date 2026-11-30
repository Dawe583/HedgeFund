import json
import sys

import numpy as np
import pandas as pd
import pytest

from scripts import multi_asset_replay as study


def test_reference_uses_two_past_sessions_and_does_not_hide_staleness():
    sessions = pd.bdate_range("2024-01-05", periods=10)
    rows = [["2024-01-05", "2024-01-07", "2024-01-10"], [10., 20., 30.]]
    lagged = study.lagged_reference(rows, sessions, "2024-01-01", "2024-02-01", "VIX")
    assert lagged.iloc[:2].isna().all()
    assert lagged.iloc[2:6].tolist() == [10., 20., 20., 30.]
    assert lagged.iloc[-2] == 30.
    assert pd.isna(lagged.iloc[-1])


def test_monthly_weights_cannot_use_the_execution_close():
    dates = pd.bdate_range("2022-01-01", periods=300)
    prices = np.repeat(np.arange(100., 400.)[:, None], len(study.ASSETS), axis=1)
    features = pd.DataFrame({"VIX": 20., "yield_change": 0., "BAA10Y": 1.}, index=dates)
    i = np.flatnonzero(~dates.to_period("M").duplicated())[-1]
    before = study.weights(prices, features, "macro_126_levered")[i]
    prices[i, -1] *= 10
    np.testing.assert_array_equal(study.weights(prices, features, "macro_126_levered")[i], before)
    assert before.tolist() == [1.25 / 3] * 3 + [0.] * 4
    features.iloc[i, features.columns.get_loc("BAA10Y")] = 3.
    np.testing.assert_array_equal(
        study.weights(prices, features, "macro_126_levered")[i], before / 2,
    )


def test_replay_pays_two_sided_turnover_and_weekend_borrow_and_models_wipe():
    dates = pd.DatetimeIndex(["2024-01-05", "2024-01-08"])
    prices = np.ones((2, 4, len(study.ASSETS)))
    targets = np.zeros((2, len(study.ASSETS)))
    targets[0, 0] = 1.25
    fee = .0015
    curve, risk = study.replay(prices, targets, dates, [5., 50.], fee, .045)
    principal = study.CAPITAL / (1 + 1.25 * fee)
    fees = 2 * principal * 1.25 * fee
    interest = .25 * principal * (.05 + .045) * 3 / 365
    assert risk["fees_usd"] == pytest.approx(fees)
    assert risk["financing_usd"] == pytest.approx(interest)
    assert curve[-1] == pytest.approx(study.CAPITAL - fees - interest)
    prices[-1, 2, 0] = .1
    curve, risk = study.replay(prices, targets, dates, [5., 50.], fee, .045)
    assert risk["wiped"] and risk["adverse_drawdown"] == 1. and curve[-1] == 0.


def test_paired_bootstrap_identical_curves_have_zero_excess():
    dates = pd.bdate_range("2023-01-01", periods=252)
    curve = np.linspace(study.CAPITAL, study.CAPITAL * 1.1, len(dates))
    assert study.lower_bounds(curve, curve, dates, 1.) == {"3": 0., "6": 0.}


def test_missing_fund_session_is_not_filled():
    dates = ["2024-01-02", "2024-01-03"]
    rows = {s: [dates, [[1.] * 4] * 2] for s in study.ASSETS}
    rows[study.BENCHMARK] = [dates, [[1.], [1.]]]
    rows.update({s: [dates, [1., 1.]] for s in study.REFERENCES})
    rows["GLD"] = [dates[:1], [[1.] * 4]]
    with pytest.raises(ValueError, match="fund calendar"):
        study.inputs(rows, ("2024-01-01", dates[0], "2024-02-01", study.digest(dates)))


def test_selection_excludes_drawdown_breach_despite_higher_cagr():
    result = {"books": {
        "valid": {"stress": {"wiped": False, "adverse_drawdown": .25, "cagr": .06}},
        "breach": {"stress": {"wiped": False, "adverse_drawdown": .31, "cagr": .12}},
    }}
    assert study.select(result) == ("valid", True)
    result["books"]["valid"]["stress"]["adverse_drawdown"] = .30
    assert study.select(result) == ("valid", False)


def test_short_warmup_cannot_silently_start_a_candidate_in_cash(monkeypatch):
    dates = pd.bdate_range(end="2007-01-03", periods=253)
    benchmark = pd.Series(100., index=dates)
    prices = np.ones((len(dates), 4, len(study.ASSETS)))
    macro = pd.DataFrame({"VIX": 20., "yield_change": 0., "BAA10Y": 1.}, index=dates)
    monkeypatch.setattr(study, "inputs", lambda *_: (benchmark, prices, macro, dates >= dates[-2]))
    with pytest.raises(ValueError, match="momentum_252: insufficient warm-up"):
        study.evaluate({}, study.WINDOWS["develop"], "momentum_252")


def test_test_phase_checks_code_lock_before_downloading(monkeypatch, tmp_path):
    lock = tmp_path / "lock.json"
    lock.write_text(json.dumps({"code_sha256": "wrong"}))
    monkeypatch.setattr(study, "download", lambda *_: pytest.fail("download before lock check"))
    monkeypatch.setattr(sys, "argv", ["study", "test", "--lock", str(lock),
                                       "--save-input", str(tmp_path / "inputs.json")])
    with pytest.raises(SystemExit, match="2"):
        study.main()
