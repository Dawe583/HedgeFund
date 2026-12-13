import pytest

from trading.shadow_tape import HOUR, replay


GOLD = "xyz:GOLD"
T = 480000 * HOUR


def trade(tid, offset=10, side="B", size="0.1"):
    return {"coin": GOLD, "time": T + offset, "tid": tid, "side": side, "px": "100", "sz": size}


def test_replay_overlap_late_prints_and_hour_boundary():
    # Two real identical prints, a retry after reconnect, and a late older sale.
    first = [trade(2), trade(1)]
    second = [trade(1), trade(4, HOUR), trade(3, 5, "A", "0.03")]
    bars = replay(GOLD, T, T + 2 * HOUR, first + second)
    assert bars == replay(GOLD, T, T + 2 * HOUR, second + first)
    assert bars[0]["ids"] == ["5:3", "10:1", "10:2"]
    assert bars[0]["buy"] == "0.2"
    assert bars[0]["sell"] == "0.03"
    assert bars[0]["delta"] == "0.17"
    assert bars[1]["ids"] == ["0:4"]
    assert bars[1]["issues"] == []


def test_corruption_and_missing_hours_never_silently_become_zero_flow():
    data = [trade(1), trade(1, side="A"), trade(None), trade(2, side="?")]
    bars = replay(GOLD, T, T + 2 * HOUR, data)
    assert bars == replay(GOLD, T, T + 2 * HOUR, reversed(data))
    assert bars[0]["issues"] == ["conflicting_id", "missing_id", "unknown_side"]
    assert bars[0]["delta"] is None
    assert bars[1]["issues"] == ["missing_hour"]
    assert bars[1]["delta"] is None


@pytest.mark.parametrize("bad", ["NaN", "Infinity", "-1", "0"])
def test_invalid_numeric_evidence_is_quarantined(bad):
    bar, = replay(GOLD, T, T + HOUR, [trade(1, size=bad)])
    assert "invalid_print" in bar["issues"]
    assert bar["delta"] is None


def test_equal_volume_and_count_do_not_prove_signed_flow():
    original = [trade(1), trade(2, side="A")]
    for corrupt in ([trade(1, side="A"), trade(2)], [trade(1), trade(3, side="A")]):
        bar, = replay(GOLD, T, T + HOUR, corrupt, reference=original)
        assert bar["issues"] == ["reference_mismatch"]
        assert bar["delta"] is None


def test_explicit_sequence_gap_not_confused_with_nonconsecutive_trade_ids():
    events = [dict(trade(19), sequence=4), dict(trade(71), sequence=6)]
    assert replay(GOLD, T, T + HOUR, events)[0]["issues"] == ["sequence_gap"]
    events.append(dict(trade(48), sequence=5))
    assert replay(GOLD, T, T + HOUR, events)[0]["issues"] == []
