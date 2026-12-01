import json

import numpy as np
import pytest

from scripts.portfolio_replay import main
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
