import json

import numpy as np
import pandas as pd
import pytest

from trading import candidates, search, sweep
from trading.features import build_features
from trading.spa_bench import strategy_comparison

from .test_search import _candidate, _tape


def _row(name, increments, row_id=1):
    return {
        "id": row_id, "candidate": name, "symbol": "BTCUSDT", "verdict": "rejected",
        "_spa": {
            "equity": pd.Series(
                10_000 + np.cumsum(increments),
                index=pd.date_range("2025-01-01", periods=len(increments), freq="4h"),
            ),
            "venue": "binance-usdm",
            "execution": {"mode": "coarse", "timeframe": None, "note": "no fine tape"},
            "config": {"initial_equity": 10_000},
        },
    }


def _compare(rows, **kwargs):
    return strategy_comparison(rows, **{
        "family": "test", "timeframe": "4h", "venue": "binance-usdm",
        "benchmark": "cash", "block_size": 6, "seed": 42, **kwargs,
    })


def test_detects_advantage_over_named_benchmark_with_seeded_joint_bootstrap():
    noise = np.random.default_rng(14).normal(size=360)
    # Common market shock plus serially dependent, cross-model relative P&L.
    common = 3 * np.roll(noise, 1) + noise
    differential = common + np.roll(common, 1)
    rows = [
        _row("control", common, 1),
        _row("worse", common + differential - 3, 2),
        _row("better", common + differential + 3, 3),
    ]
    report = _compare(rows, benchmark="control")
    assert report == _compare(list(reversed(rows)), benchmark="control")
    assert 0 < report["p_values"]["consistent"] < 0.05
    assert report["candidates"]["better"]["mean_net_per_bar"] == pytest.approx(
        (common + differential + 3).mean() / 10_000,
    )
    assert report["candidates"]["better"]["ledger_id"] == 3
    assert report["first_bar_open_utc"].endswith("+00:00")


def test_observed_ties_are_not_significant():
    rows = [_row("idle-a", np.zeros(90)), _row("idle-b", np.zeros(90))]
    assert _compare(rows)["p_values"] == {"lower": 1, "consistent": 1, "upper": 1}


def test_bootstrap_ties_count_for_sparse_positive_pnl():
    pnl = np.zeros(128)
    pnl[16] = 78.125  # exactly representable 1/128 of starting capital
    rows = [_row("sparse-winner", pnl), _row("idle", np.zeros(128))]
    # With this seed 86 draws exceed and 177 tie the observed statistic.
    assert _compare(rows)["p_values"]["consistent"] == pytest.approx((86 + 177 + 1) / 1001)


@pytest.mark.parametrize(
    ("damage", "message"),
    [
        ("gap", "complete, ordered"),
        ("offset", "identical bar timestamps"),
        ("short", "ten expected blocks"),
        ("nan", "finite equity"),
        ("failed", "usable equity"),
        ("execution", "degraded execution"),
        ("other_venue", "same venue"),
    ],
)
def test_refuses_incomparable_or_insufficient_rows(damage, message):
    a, b = (_row(name, np.zeros(90)) for name in ("a", "b"))
    a_sample, b_sample = a["_spa"], b["_spa"]
    if damage == "gap":
        a_sample["equity"] = a_sample["equity"].drop(a_sample["equity"].index[11])
        b_sample["equity"] = a_sample["equity"].copy()
    elif damage == "offset":
        b_sample["equity"].index += pd.Timedelta(hours=4)
    elif damage == "short":
        a_sample["equity"] = a_sample["equity"].iloc[:59]
    elif damage == "nan":
        a_sample["equity"].iloc[8] = np.nan
    elif damage == "failed":
        b["verdict"] = "untestable"
    elif damage == "execution":
        b_sample["execution"]["gaps"] = 1
    elif damage == "other_venue":
        b_sample["venue"] = "binance-spot"
    with pytest.raises(ValueError, match=message):
        _compare([a, b])


@pytest.mark.parametrize("gap", [False, True])
def test_sweep_uses_kernel_equity_and_preserves_ledger(tmp_path, monkeypatch, capsys, gap):
    db = tmp_path / "research.db"
    output = tmp_path / "spa.json"
    frame = build_features(_tape(n=240))
    if gap:
        frame = frame.drop(frame.index[11])
    frame.attrs.update(venue="binance-spot", instrument_type="spot")
    grid = [_candidate("c0"), _candidate("c1", {"regime_min": 0.001})]
    monkeypatch.setitem(candidates.GRIDS, "test", lambda: grid)
    monkeypatch.setattr(search, "load_frame", lambda *_, **__: frame.copy())
    args = [
        "--family", "test", "--phase", "A", "--jobs", "1", "--venue", "binance-spot",
        "--db", f"sqlite:///{db}", "--spa-benchmark", "cash", "--spa-block-size", "6",
        "--spa-out", str(output),
    ]
    assert sweep.main(args) == int(gap)
    events = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    cells = [row for row in events if row["event"] == "cell"]
    assert all("_spa" not in row for row in cells)
    conn = search.open_ledger(str(db))
    ledger = conn.execute("SELECT id, candidate, phase, verdict FROM search_ledger ORDER BY id").fetchall()
    conn.close()
    assert ledger == [(r["id"], r["candidate"], "A", r["verdict"]) for r in cells]
    assert len(ledger) == 2 and all(row[3] != "error" for row in ledger)
    if gap:
        assert events[-1]["event"] == "spa_error"
        assert not output.exists()
    else:
        report = json.loads(output.read_text())
        assert report["bars"] == 240
        assert report["execution"]["mode"] == "coarse"
        assert report["candidates"]["c0"]["ledger_id"] == ledger[0][0]
        assert report["candidates"]["c0"]["verdict"] == ledger[0][3]


@pytest.mark.parametrize("scope", [["--phase", "B"], ["--phase", "A", "--candidates", "x"]])
def test_sweep_rejects_selection_or_holdout_before_any_backtests(tmp_path, scope):
    with pytest.raises(SystemExit) as exc:
        sweep.main([
            "--family", "F1", "--venue", "binance-usdm", "--spa-benchmark", "cash",
            "--spa-block-size", "6", "--spa-out", str(tmp_path / "report.json"), *scope,
        ])
    assert exc.value.code == 2


@pytest.mark.parametrize(
    ("family", "message"),
    [
        ("F3", "single-instrument kernel strategies"),
        ("F11", "single-instrument kernel strategies"),
        ("H", "symbol declared by every candidate"),
    ],
)
def test_sweep_rejects_noncomparable_declared_grids(tmp_path, capsys, family, message):
    with pytest.raises(SystemExit) as exc:
        sweep.main([
            "--family", family, "--phase", "A", "--symbols", "BTCUSDT", "--venue", "binance-usdm",
            "--spa-benchmark", "cash", "--spa-block-size", "6",
            "--spa-out", str(tmp_path / "report.json"),
        ])
    assert exc.value.code == 2
    assert message in capsys.readouterr().err


@pytest.mark.parametrize("explicit", [False, True])
def test_report_cannot_claim_snapshot_path(tmp_path, capsys, explicit):
    db = tmp_path / "research.db"
    target = tmp_path / ("custom.json" if explicit else "ledger_snapshot.json")
    snapshot_args = ["--snapshot-out", str(target)] if explicit else []
    with pytest.raises(SystemExit) as exc:
        sweep.main([
            "--family", "F1", "--phase", "A", "--symbols", "BTCUSDT", "--venue", "binance-usdm",
            "--db", f"sqlite:///{db}", "--spa-benchmark", "cash", "--spa-block-size", "6",
            "--spa-out", str(target), *snapshot_args,
        ])
    assert exc.value.code == 2
    assert "separate from the ledger snapshot" in capsys.readouterr().err
    assert not db.exists() and not target.exists()
