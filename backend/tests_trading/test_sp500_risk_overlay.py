import json

import numpy as np
import pandas as pd
import pytest

from scripts import sp500_risk_overlay as model


def test_adjusted_ohlc_allows_roundoff_but_not_invalid_bounds(monkeypatch):
    raw = pd.DataFrame([[100., 105., 99., np.nextafter(105., np.inf)]],
                       index=pd.to_datetime(["2026-01-05"], utc=True), columns=model.OHLC)

    class Ticker:
        def __init__(self, symbol):
            assert symbol == "SPY"

        def history(self, **kwargs):
            assert kwargs["auto_adjust"]
            return raw

    monkeypatch.setattr(model.yf, "Ticker", Ticker)
    assert len(model.history("SPY", "2026-01-05", "2026-01-06", model.OHLC)) == 1
    raw.loc[:, "Close"] = 106.
    with pytest.raises(ValueError, match="inconsistent OHLC"):
        model.history("SPY", "2026-01-05", "2026-01-06", model.OHLC)


def test_signal_uses_last_session_strictly_before_fill(monkeypatch):
    monkeypatch.setattr(model, "LOOKBACK", 2)
    close = pd.Series([100, 120, 60, 200], index=pd.to_datetime(
        ["2026-11-04", "2026-11-05", "2026-11-06", "2026-11-09"]
    ))
    dates = pd.to_datetime(["2026-11-06", "2026-11-07", "2026-11-09", "2026-11-10"])
    assert model.exposures(close, dates).tolist() == [1., .5, .5, 1.]
    with pytest.raises(ValueError, match="stale"):
        model.exposures(close, pd.to_datetime(["2026-11-18"]))


def test_spy_pays_turnover_and_excludes_the_pre_entry_low():
    prices = np.array([[80, 100, 50, 100], [100, 120, 90, 110], [120, 120, 120, 120]])
    marks, worst, fees = model.cash_replay(prices, np.array([.5, 1., .5]), .01)
    entry = .5 * model.CAPITAL / 1.005
    before = model.CAPITAL + .1 * entry - .01 * entry
    second_position = (before + .01 * 1.1 * entry) / 1.01
    terminal = second_position * 120 / 110
    assert worst[0] == pytest.approx(model.CAPITAL - .01 * entry)
    assert worst[1] == pytest.approx(model.CAPITAL - .11 * entry)
    assert marks[-1, -1] == pytest.approx(.99 * terminal)
    assert fees == pytest.approx(.01 * (entry + second_position - 1.1 * entry + terminal))


def test_total_return_comparison_requires_identical_sessions(monkeypatch):
    monkeypatch.setattr(model, "LOOKBACK", 2)
    monkeypatch.setattr(model, "WINDOW", ("2026-01-01", "2026-01-06"))
    dates = pd.bdate_range("2025-12-29", "2026-01-05")
    monkeypatch.setattr(model, "HISTORICAL_SESSIONS", model.session_digest(dates))
    spy = pd.DataFrame(100., index=dates, columns=model.OHLC)
    benchmark = pd.DataFrame({"Close": [100., 104., 105.]}, index=dates[-3:])
    result = model.historical(spy, benchmark)
    assert result["benchmark"]["net"] == pytest.approx(.05)
    assert result["runs"]["stress"]["passive_spy"]["net"] == pytest.approx(.9985 / 1.0015 - 1)
    assert result["runs"]["stress"]["excess_cagr_pp"] == pytest.approx(100 * (
        result["runs"]["stress"]["overlay"]["cagr"] - result["benchmark"]["cagr"]
    ))
    assert not result["passes_stress_hurdle"]
    archived = json.loads(json.dumps({"SPY": model.price_rows(spy), "^SP500TR": model.price_rows(benchmark)}))
    replayed = model.run("historical", archived)
    assert {key: replayed[key] for key in result} == result
    with pytest.raises(ValueError, match="frozen NYSE calendar"):
        model.historical(spy, benchmark.iloc[1:])
    missing = benchmark.index[1]
    with pytest.raises(ValueError, match="frozen NYSE calendar"):
        model.historical(spy.drop(missing), benchmark.drop(missing))


def test_ruin_includes_the_initial_equity_peak():
    assert model.ruin_frequency(np.array([-.5]), 7, 252) == 1.
    assert model.ruin_frequency(np.array([.5]), 14, 365) == 0.


def test_archive_cannot_broadcast_one_row_onto_multiple_sessions():
    rows = [["2026-01-05", "2026-01-06"], [[100., 103., 99., 102.]]]
    with pytest.raises(ValueError, match="one complete price row per session"):
        model.frozen_prices(rows, "SPY", "2026-01-05", "2026-01-07", model.OHLC)
