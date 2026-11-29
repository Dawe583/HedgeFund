import json

import numpy as np
import pandas as pd
import pytest
from sqlalchemy.orm import Session

from trading import alpha_bench
from trading.models import Candle, make_engine
from trading.researcher_agent import bench_results


def test_rank_ic_uses_only_jointly_observed_assets_and_keeps_missing_bars():
    alpha = pd.DataFrame([[1, 2, 4, 5, 0, np.nan], [1, 2, 3, np.inf, 0, np.nan]])
    fwd = pd.DataFrame([[1, 2, 3, 4, np.nan, 2.5], [1, 2, 3, 4, np.nan, 2.5]])

    ic = alpha_bench.rank_ic_series(alpha, fwd)

    assert ic.index.equals(fwd.index)
    assert ic.iloc[0] == pytest.approx(1.0)
    assert np.isnan(ic.iloc[1])


def test_hac_softens_significance_of_correlated_ic_and_preserves_bar_gaps():
    values = np.repeat([0.35, -0.32, 0.42, -0.24, 0.37, -0.29] * 2, 8)
    ic = pd.Series(values)
    contiguous = alpha_bench._measure_ic(ic, horizon=8)
    spaced = alpha_bench._measure_ic(pd.Series(values, index=ic.index * 10).reindex(range(951)), horizon=8)

    assert contiguous["hac_lags"] == 7
    assert contiguous["mean_ic"] == pytest.approx(values.mean())
    assert spaced["mean_ic"] == pytest.approx(contiguous["mean_ic"])
    assert contiguous["p_value"] > spaced["p_value"]


@pytest.mark.parametrize("values,horizon", [(np.full(60, 0.4), 6), (np.linspace(-1, 1, 59), 12)])
def test_degenerate_or_short_ic_is_untestable(values, horizon):
    assert alpha_bench._measure_ic(pd.Series(values), horizon)["verdict"] == "untestable"


def test_holm_counts_complete_family_before_applying_practical_filters(monkeypatch):
    times = pd.date_range("2025-01-01", periods=2, freq="4h")
    frame = pd.DataFrame({s: [1.0, 2.0] for s in "abcd"}, index=times)
    venues = dict.fromkeys("abcd", "binance-usdm")
    frame.attrs["venues"] = venues
    monkeypatch.setattr(alpha_bench, "load_panel", lambda *args, **kwargs: {"close": frame})
    factors = [
        ("strong", lambda panel: frame, {}),
        ("marginal", lambda panel: frame, {}),
        ("inverse", lambda panel: frame, {}),
        ("mostly_zero", lambda panel: frame, {}),
        ("unavailable", lambda panel: None, {}),
    ]
    scores = iter([
        {"p_value": 0.001, "mean_ic": 0.08, "positive_share": 0.60, "negative_share": 0.40},
        {"p_value": 0.03, "mean_ic": 0.08, "positive_share": 0.60, "negative_share": 0.40},
        {"p_value": 0.001, "mean_ic": -0.08, "positive_share": 0.40, "negative_share": 0.60},
        {"p_value": 0.001, "mean_ic": -0.08, "positive_share": 0.10, "negative_share": 0.20},
    ])
    monkeypatch.setattr(alpha_bench, "iter_zoo", lambda: iter(factors))
    monkeypatch.setattr(alpha_bench, "_measure_ic", lambda *args: next(scores))

    rows = alpha_bench.run_bench("db", list("abcd"), "4h")
    strong, marginal, inverse, mostly_zero, unavailable = rows

    assert strong["verdict"] == "alive"
    assert marginal["p_value_adjusted"] == pytest.approx(0.06)
    assert marginal["verdict"] == "dead"
    assert inverse["verdict"] == "reversed"
    assert mostly_zero["verdict"] == "dead"
    assert unavailable["verdict"] == "untestable"
    assert all(row["family_size"] == 5 for row in rows)
    assert unavailable["tape"] == {
        "timeframe": "4h", "symbols": list("abcd"), "venues": venues,
        "first_bar": "2025-01-01 00:00:00", "last_bar": "2025-01-01 04:00:00",
        "phase": "A",
    }


def test_bench_refuses_to_silently_shrink_the_declared_universe(monkeypatch):
    frame = pd.DataFrame({s: [1.0, 2.0] for s in "abc"})
    monkeypatch.setattr(alpha_bench, "iter_zoo", lambda: iter([]))

    def load_panel(*args, venue, open_before):
        assert venue == "test-venue"
        return {"close": frame}

    monkeypatch.setattr(alpha_bench, "load_panel", load_panel)
    with pytest.raises(ValueError, match="unavailable symbols.*'d'"):
        alpha_bench.run_bench("db", list("abcd"), "4h", venue="test-venue")


def test_bench_rejects_a_gap_shared_by_all_continuous_tapes(monkeypatch):
    times = pd.date_range("2025-01-01", periods=4, freq="4h").delete(2)
    frame = pd.DataFrame(1.0, index=times, columns=list("abcd"))
    frame.attrs["instrument_types"] = dict.fromkeys("abcd", "perp")
    monkeypatch.setattr(alpha_bench, "load_panel", lambda *args, **kwargs: {"close": frame})
    monkeypatch.setattr(alpha_bench, "iter_zoo", lambda: iter([]))

    with pytest.raises(ValueError, match="missing or misaligned bars on continuous 4h tape"):
        alpha_bench.run_bench("db", list("abcd"), "4h", venue="binance-usdm")


@pytest.mark.parametrize("venue,timeframe,symbols,times", [
    ("binance-usdm", "4h", list("abcd"), pd.date_range("2025-10-31 04:00", periods=8, freq="4h", tz="UTC")),
    ("yahoo", "1d", ["SPY", "QQQ", "DIA", "GLD"], pd.to_datetime([
        "2025-10-28 04:00", "2025-10-29 04:00", "2025-10-30 04:00", "2025-10-31 04:00", "2025-11-03 05:00",
    ], utc=True)),
])
def test_bench_keeps_factor_inputs_and_forward_returns_inside_phase_a(
    tmp_path, monkeypatch, venue, timeframe, symbols, times,
):
    url = f"sqlite:///{tmp_path / 'research.db'}"
    engine = make_engine(url)
    Candle.__table__.create(engine)
    with Session(engine) as session:
        session.add_all([
            Candle(symbol=s, venue=venue, timeframe=timeframe, instrument_type="equity" if venue == "yahoo" else "perp",
                   open_time=t.to_pydatetime(), open=n, high=n, low=n, close=n, volume=1)
            for s in symbols for n, t in enumerate(times, start=1)
        ])
        session.commit()
    engine.dispose()
    seen = []
    forward = []
    original_ic = alpha_bench.rank_ic_series

    def factor(panel):
        seen.extend(panel["close"].index)
        return panel["close"]

    def rank_ic(alpha, fwd):
        forward.append(fwd)
        return original_ic(alpha, fwd)

    monkeypatch.setattr(alpha_bench, "iter_zoo", lambda: iter([("test", factor, {})]))
    monkeypatch.setattr(alpha_bench, "rank_ic_series", rank_ic)
    rows = alpha_bench.run_bench(url, symbols, timeframe, venue=venue)
    assert pd.to_datetime(seen, utc=True).equals(times[:4])
    assert pd.to_datetime(rows[0]["tape"]["last_bar"], utc=True) == times[3]
    assert forward[0].iloc[:-1, 0].tolist() == pytest.approx([1, 0.5, 1 / 3])
    assert forward[0].iloc[-1].isna().all()
    assert rows[0]["tape"]["phase"] == "A"
    path = tmp_path / "alpha-bench.json"
    path.write_text(json.dumps(rows))
    assert alpha_bench.METHODOLOGY in bench_results(path)


def test_researcher_reads_an_explicit_bench_artifact(tmp_path):
    path = tmp_path / "alpha-bench.json"
    path.write_text(json.dumps([{
        "alpha": "example", "verdict": "alive", "mean_ic": 0.08,
        "methodology": alpha_bench.METHODOLOGY, "p_value_adjusted": 0.012,
        "tape": {
            "phase": "A", "timeframe": "4h", "last_bar": "2025-10-31 16:00:00",
            "venues": {"BTCUSDT": "binance-usdm"}, "symbols": ["BTCUSDT"],
        },
    }]))

    evidence = bench_results(path)
    assert alpha_bench.METHODOLOGY in evidence
    assert "example | alive | mean_ic 0.0800 | adjusted p 0.012" in evidence


@pytest.mark.parametrize("tape", [
    {},
    {"phase": "A", "timeframe": "4h", "last_bar": "2025-10-31 20:00:00",
     "venues": {"BTCUSDT": "binance-usdm"}, "symbols": ["BTCUSDT"]},
    {"phase": "A", "timeframe": 4, "last_bar": "2025-10-31 16:00:00",
     "venues": {"BTCUSDT": "binance-usdm"}, "symbols": ["BTCUSDT"]},
])
def test_researcher_ignores_unbounded_alpha_artifacts(tmp_path, tape):
    path = tmp_path / "alpha-bench.json"
    path.write_text(json.dumps([{
        "alpha": "held-out alpha", "verdict": "alive", "mean_ic": 0.08,
        "methodology": alpha_bench.METHODOLOGY, "tape": tape,
    }]))
    evidence = bench_results(path)
    assert "held-out alpha" not in evidence
    assert "phase-A" in evidence
