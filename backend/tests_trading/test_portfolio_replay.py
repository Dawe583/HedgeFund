import json
from types import SimpleNamespace

import numpy as np
import pytest

from scripts import portfolio_replay as cli
from scripts.portfolio_replay import main
from trading import portfolio_replay as engine
from trading.portfolio_replay import (
    BAR, DAY, WARMUP, build_report, fingerprint, fixture, read_tape, replay, targets,
)


def test_fixture_reports_both_tilts_and_controls_without_claiming_edge():
    raw, start, end = fixture()
    report = build_report(raw, start, end, synthetic=True)
    assert report == build_report(raw, start, end, synthetic=True)
    assert report["source"] == "synthetic"
    assert report["evidence"] == "insufficient_data"
    assert report["input_sha256"] == fingerprint(raw)
    assert [(row["profile"], row["rule"], row["crypto_target"]) for row in report["cases"]] == [
        ("balanced", "trend", .225), ("balanced", "passive", .225),
        ("crypto_tilted", "trend", .45), ("crypto_tilted", "passive", .45), ("cash", "cash", 0),
    ]
    for row in report["cases"]:
        assert 0 <= row["base"]["peak_gross"] <= 1
        assert row["stress"]["net_return"] <= row["base"]["net_return"]
    assert report["cases"][-1]["stress"]["net_return"] == 0


def test_targets_ignore_current_day_and_future_bars():
    raw, start, end = fixture()
    tape = read_tape(raw, start, end)
    at = (WARMUP + DAY) // BAR + 1
    original = targets(tape)
    tape[at - 1:, :, 4] *= 0.01
    changed = targets(tape)
    np.testing.assert_array_equal(original[:at + 1], changed[:at + 1])
    assert not np.array_equal(original[at + 1:], changed[at + 1:])


@pytest.mark.parametrize("problem", ["missing", "duplicate", "unmarked", "bad_range"])
def test_replay_rejects_invalid_tape(problem):
    raw, start, end = fixture()
    data = json.loads(raw)
    rows = data["BTC"]
    if problem == "missing":
        rows.pop(31)
    elif problem == "duplicate":
        rows.insert(31, rows[31])
    elif problem == "unmarked":
        rows[31][-1] = None
    else:
        rows[31][3] = rows[31][2] + 1
    with pytest.raises(ValueError):
        read_tape(json.dumps(data).encode(), start, end)


def test_one_cash_book_and_signed_funding_settled_before_and_after_trade():
    tape = np.array([[
        [BAR, 100, 100, 100, 100, 10, .4, .01, 0, 0],
        [BAR, 100, 100, 100, 100, 10, .4, -.02, 0, 0],
    ]])
    on = np.ones((1, 2))
    result = replay(tape, on, np.array([.6, .3]), [0, 0])
    assert result["funding"] == pytest.approx(0)
    assert result["turnover"] == pytest.approx(1.8)
    assert result["peak_gross"] == pytest.approx(.9)
    assert replay(tape, on, np.array([.6, 0]), [0, 0])["funding"] == pytest.approx(-60)
    assert replay(tape, on, np.array([0, .3]), [0, 0])["funding"] == pytest.approx(60)
    tape[0, 0, 7] = 1
    with pytest.raises(ValueError, match="shared cash"):
        replay(tape, on, np.array([.6, .3]), [0, 0])


def test_cli_pins_cached_input_before_running(tmp_path, capsys):
    raw, start, end = fixture()
    report = build_report(raw, start, end, synthetic=False)
    path = tmp_path / "tape.json"
    path.write_bytes(raw)
    args = ["--input", str(path), "--start", report["window_start"], "--end", report["window_end"]]
    with pytest.raises(SystemExit, match="2"):
        main([*args, "--expected-sha256", "wrong"])
    assert "does not match the pinned digest" in capsys.readouterr().err
    main([*args, "--expected-sha256", fingerprint(raw)])
    assert json.loads(capsys.readouterr().out) == report


def test_prospective_modes_do_not_read_or_fetch_before_cutoff(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(cli, "holdout_closed", lambda: False)
    main(["--prospective"])
    assert json.loads(capsys.readouterr().out) == engine.pending_report()
    path = tmp_path / "does-not-exist"
    for args in (["--input", str(path), "--expected-sha256", "x"], ["--archive-public", str(path)]):
        with pytest.raises(SystemExit, match="2"):
            main(["--prospective", *args])
        assert "sealed until 2027-06-07 00:00 UTC; no data read" in capsys.readouterr().err
    assert not path.exists()


def test_paired_bootstrap_compounds_and_keeps_matched_weeks():
    market = np.tile([.1, -.08], 13)
    assert engine.paired_lower_bounds(market, market) == (0, 0)
    assert engine.paired_lower_bounds(np.full(26, .01), np.zeros(26)) == pytest.approx(
        [1.01**26 - 1] * 2
    )


def test_prospective_archive_replays_offline_with_identical_output(tmp_path, capsys, monkeypatch):
    from app.routers import trading as gateway
    from app.schemas_trading import TradingPortfolioHoldoutCompleted
    from trading.config import get_settings

    start, end = engine.holdout_bounds()
    monkeypatch.setattr(cli, "holdout_closed", lambda: True)
    monkeypatch.setattr(engine, "holdout_closed", lambda: True)
    seen = []

    def fetch(_client, symbol, first, stop):
        seen.append(symbol)
        assert (first, stop) == (start - WARMUP, end)
        times = np.arange(first, stop, BAR)
        prices = 100 * np.exp(np.arange(len(times)) * (.0001 if symbol == "BTC" else .00005))
        bars = np.column_stack((prices, prices, prices, prices, np.ones(len(times))))
        return SimpleNamespace(time=times, ohlcv=bars, funding=np.zeros((len(times), 4)))

    monkeypatch.setattr(cli, "fetch_tape", fetch)
    path = tmp_path / "archive.json"
    args = ["--prospective", "--archive-public", str(path)]
    main(args)
    lock = json.loads(capsys.readouterr().out)
    assert seen == list(engine.ASSETS)
    raw = path.read_bytes()
    assert lock["input_sha256"] == fingerprint(raw)
    with pytest.raises(SystemExit, match="2"):
        main(args)
    assert path.read_bytes() == raw
    monkeypatch.setattr(cli, "fetch_tape", lambda *_: pytest.fail("offline replay fetched data"))
    args = ["--prospective", "--input", str(path), "--expected-sha256"]
    with pytest.raises(SystemExit, match="2"):
        main([*args, "3" * 64])
    assert "does not match the pinned digest" in capsys.readouterr().err
    main([*args, lock["input_sha256"]])
    output = capsys.readouterr().out
    main([*args, lock["input_sha256"]])
    assert capsys.readouterr().out == output
    report = TradingPortfolioHoldoutCompleted.model_validate_json(output)
    assert report.evidence == "completed"
    comparison = report.comparison
    assert np.prod(np.array(comparison.weekly_stress_trend) + 1) - 1 == pytest.approx(
        report.cases[2].stress.net_return
    )
    assert comparison.stress_passive_tilt_effect == pytest.approx(
        report.cases[3].stress.net_return - report.cases[1].stress.net_return
    )
    assert not comparison.meets_research_hurdle
    monkeypatch.setattr(get_settings(), "data_dir", str(tmp_path))
    (tmp_path / "portfolio-replay.json").write_text(output)
    monkeypatch.setattr(gateway, "holdout_closed", lambda: False)
    assert gateway.portfolio_replay().state == "invalid"
    monkeypatch.setattr(gateway, "holdout_closed", lambda: True)
    assert gateway.portfolio_replay().report == report
    tape = json.loads(raw)
    tape["BTC"].pop()
    with pytest.raises(ValueError, match="incomplete candle or funding grid"):
        engine.build_holdout_report(json.dumps(tape).encode())


def test_recorded_nav_is_opt_in_and_bar_aligned():
    one = np.array([[
        [BAR, 100, 101, 99, 100, 10, 0, 0, 0, 0],
        [BAR, 100, 101, 99, 100, 10, 0, 0, 0, 0],
    ]])
    tape = np.concatenate([one, one], axis=0)
    on = np.ones((2, 2))
    assert "nav" not in replay(tape, on, np.array([.6, .3]), [0, 0])
    recorded = replay(tape, on, np.array([.6, .3]), [0, 0], record_nav=True)
    assert len(recorded["nav"]) == 2
    assert recorded["nav"][-1] == pytest.approx(10_000 * (1 + recorded["net_return"]))
