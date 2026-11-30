import json
import sys
from datetime import UTC, datetime

import numpy as np
import pandas as pd
import pytest

from scripts import sp500_panel_holdout as study
from scripts.hyperliquid_leverage import BAR, ms


@pytest.mark.parametrize("args", [[], ["--read-input", "nonexistent.json"]])
def test_unfinished_holdout_reads_neither_network_nor_archive(monkeypatch, capsys, args):
    class Clock:
        @staticmethod
        def now(tz):
            return datetime(2027, 6, 6, 23, 59, 59, tzinfo=UTC).astimezone(tz)

    monkeypatch.setattr(study, "datetime", Clock)
    def unexpected_download(*args):
        pytest.fail("holdout downloaded before close")

    monkeypatch.setattr(study, "download_inputs", unexpected_download)
    monkeypatch.setattr(sys, "argv", ["study", *args])
    with pytest.raises(SystemExit, match="2"):
        study.main()
    assert "Window is sealed until 2027-06-07" in capsys.readouterr().err


def test_history_uses_only_the_older_window(monkeypatch):
    class Clock:
        @staticmethod
        def now(tz):
            return datetime(2026, 11, 30, tzinfo=UTC).astimezone(tz)

    selected = []
    monkeypatch.setattr(study, "datetime", Clock)
    monkeypatch.setattr(sys, "argv", ["study", "--history"])
    monkeypatch.setattr(study, "download_inputs", lambda window: selected.append(window) or {})
    monkeypatch.setattr(study, "evaluate", lambda inputs, window: {"window": window})
    study.main()
    assert selected == [study.HISTORICAL]
    assert study.HISTORICAL.end < study.PROSPECTIVE.start


def test_trials_use_only_their_own_frozen_feature_thresholds():
    panel = pd.DataFrame({
        "venue_funding_24h_bps": [np.nextafter(3., np.inf), 3.01, 1.],
        "venue_realized_vol_24h_pct": [np.nextafter(1., np.inf), .99, 1.01],
        "sp500_return_5_sessions_pct": [-1., 0., 1.],
        "vix_close": [20., 25., 21.],
    })
    assert {k: v.tolist() for k, v in study.exposures(panel).items()} == {
        "baseline": [1., 1., 1.],
        "funding": [1., .5, 1.],
        "volatility": [1., 1., .5],
        "cross_market": [.5, 1., 1.],
    }
    panel.iloc[0, 0] = np.nan
    with pytest.raises(ValueError, match="required feature missing"):
        study.exposures(panel)


def test_bootstrap_pairs_common_market_returns_and_keeps_both_blocks():
    index = np.linspace(-.03, .04, 26)
    weekly = {name: index.copy() for name in study.TRIALS}
    bounds = study.compare(weekly, index)
    assert all(result == {"2": 0., "4": 0.} for result in bounds.values())
    weekly["funding"] += .002
    bounds = study.compare(weekly, index)
    assert min(bounds["funding"].values()) > study.HURDLE
    assert bounds["volatility"] == {"2": 0., "4": 0.}


@pytest.mark.parametrize(("window", "closed", "mode", "decision"), [
    (study.PROSPECTIVE, {"2026-11-26", "2026-12-25", "2027-01-01", "2027-01-18",
                         "2027-02-15", "2027-03-26", "2027-05-31"},
     "prospective_holdout", "cleared_gate"),
    (study.HISTORICAL, {"2026-04-03", "2026-05-25", "2026-06-19", "2026-07-03",
                        "2026-09-07", "2026-11-26"},
     "historical_reused_data", "cleared_exploratory_screen"),
])
def test_frozen_runner_uses_funding_costs_weekly_benchmark_and_all_trials(
    window, closed, mode, decision,
):
    weekdays = pd.bdate_range(window.reference_start, window.end, inclusive="left").strftime("%Y-%m-%d")
    dates = [day for day in weekdays if day not in closed]
    times = list(range(ms(window.venue_start), ms(window.end), BAR))
    total_return = np.linspace(100., 108., len(dates))
    inputs = {
        "venue": [times, [[100., 100., 100., 100., 1.]] * len(times),
                  [[.00015] * 4] * len(times)],
        "sp500": [dates, [100.] * len(dates)],
        "vix": [dates, [19.] * len(dates)],
        "benchmark": [dates, total_return.tolist()],
    }
    result = study.evaluate(inputs, window)
    assert result["mode"] == mode
    assert json.loads(json.dumps(result, allow_nan=False)) == result
    initial = np.searchsorted(dates, window.start) - 1
    assert result["benchmark"]["net"] == pytest.approx(total_return[-1] / total_return[initial] - 1)
    for scenario in result["scenarios"].values():
        assert set(scenario) == {"baseline", *study.TRIALS}
        assert scenario["funding"]["reduced_exposure_days"] == (
            pd.Timestamp(window.end) - pd.Timestamp(window.start)
        ).days
        assert scenario["baseline"]["funding_usd"] < scenario["funding"]["funding_usd"] < 0
        assert scenario["volatility"]["reduced_exposure_days"] == 0
        assert scenario["volatility"]["net"] == scenario["baseline"]["net"]
    stress = result["scenarios"]["stress"]
    assert stress["baseline"]["net"] < result["scenarios"]["base"]["baseline"]["net"]
    for name in study.TRIALS:
        assert stress[name][decision] is False
        assert ({"cleared_gate", "cleared_exploratory_screen"} & stress[name].keys()) == {decision}
    inputs["benchmark"] = [dates[:1] + dates[2:], total_return[[0, *range(2, len(dates))]].tolist()]
    with pytest.raises(ValueError, match="benchmark.*calendar"):
        study.evaluate(inputs, window)
