import json
import sys

import numpy as np
import pandas as pd
import pytest

from scripts import equity_factor_replay as study


def test_replay_only_scores_locked_factor_and_control_and_charges_both_sides():
    dates = pd.bdate_range("2024-01-02", periods=252)
    days = dates.strftime("%Y-%m-%d").tolist()
    window = (days[0], "2025-01-01", study.digest(days))
    fund = np.linspace(100., 110., len(days))
    ohlc = np.repeat(fund[:, None], 4, axis=1).tolist()
    rows = {"MTUM": [days, ohlc], "SPY": [days, ohlc],
            study.BENCHMARK: [days, fund[:, None].tolist()]}
    report = study.evaluate(rows, window, "MTUM")
    assert set(report["books"]) == {"MTUM", "SPY"}
    expected = 1.1 * (1 - .0015) / (1 + .0015) - 1
    assert report["books"]["MTUM"]["stress"]["net"] == pytest.approx(expected)
    assert report["books"]["MTUM"]["stress"]["financing_usd"] == 0.
    assert report["benchmark"]["net"] == pytest.approx(.1)
    # Same gross fund/index returns in every month, so equal-length samples differ only by a fixed fee.
    flat = np.full(len(days), 100.)
    curve = study.fixed_cost_curve(flat, dates, .0015)
    bounds = study.lower_bounds(curve, np.full(len(days), study.CAPITAL), dates, 1.)
    assert bounds == pytest.approx({str(b): (1 - .0015) / (1 + .0015) - 1 for b in (3, 6)})
    assert report["cleared_historical_screen"] is False
    rows["QUAL"] = [days, ohlc]
    with pytest.raises(ValueError, match="roster"):
        study.evaluate(rows, window, "MTUM")
    del rows["QUAL"]
    rows["MTUM"] = [days[1:], ohlc[1:]]
    with pytest.raises(ValueError, match="NYSE session"):
        study.evaluate(rows, window, "MTUM")


@pytest.mark.parametrize("valid", [False, True])
def test_test_cli_reads_only_locked_prices(monkeypatch, tmp_path, valid):
    lock = tmp_path / "selection.json"
    lock.write_text(json.dumps({
        "winner": "USMV", "development_eligible": True,
        "code_sha256": study.code_digest() if valid else "wrong",
    }))
    calls = []

    def history(symbol, start, end, columns):
        calls.append((symbol, start, end))
        return pd.DataFrame([[1.] * len(columns)], columns=columns,
                            index=pd.DatetimeIndex(["2019-01-02"]))

    monkeypatch.setattr(study, "history", history)
    monkeypatch.setattr(study, "evaluate", lambda *_: {})
    monkeypatch.setattr(sys, "argv", ["study", "test", "--lock", str(lock),
                                       "--save-input", str(tmp_path / "inputs.json")])
    if not valid:
        with pytest.raises(SystemExit, match="2"):
            study.main()
        assert calls == []
    else:
        study.main()
        assert calls == [(s, "2019-01-01", "2026-11-01") for s in ("USMV", "SPY", study.BENCHMARK)]
