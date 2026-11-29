import pandas as pd
import pytest

from scripts.independent_profitability import align_funding, carry_pnl


def test_funding_jitter_lands_on_its_settlement_and_missing_events_fail():
    start = pd.Timestamp("2025-11-01", tz="UTC")
    end = start + pd.Timedelta(days=1)
    expected = pd.date_range(start, end, freq="8h", inclusive="left")
    tape = pd.DataFrame({
        "calc_time": expected.as_unit("ms").asi8 + [2, -3, 8],
        "funding_interval_hours": [8, 8, 8],
        "last_funding_rate": [0.01, 0.02, -0.01],
    })
    aligned = align_funding(tape, start, end)
    assert aligned.index.equals(expected)
    assert aligned["rate"].tolist() == [0.01, 0.02, -0.01]
    with pytest.raises(ValueError, match="funding coverage"):
        align_funding(tape.drop(index=1), start, end)


def test_carry_uses_fixed_quantity_marks_both_legs_and_round_trip_costs():
    t = pd.date_range("2025-11-01", periods=3, freq="4h", tz="UTC")
    spot = pd.Series([100.0, 150.0, 201.0], index=t)
    perp = pd.Series([101.0, 149.0, 200.0], index=t)
    funding = pd.Series([500.0, 1.5, 500.0], index=t)
    pnl = carry_pnl(spot, perp, funding, spot_bps=10, perp_bps=5)

    assert pnl["funding"].sum() == 1.5
    assert pnl["basis"].sum() == 2.0
    assert pnl["cost"].sum() == pytest.approx((100 + 201) * 0.001 + (101 + 200) * 0.0005)
    assert pnl["net"].sum() == pytest.approx(3.5 - pnl["cost"].sum())
