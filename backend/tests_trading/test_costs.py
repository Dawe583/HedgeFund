"""Cost decomposition tests — the measured half-spread beside the modeled one.

The curve is an ASSUMPTION (see costs.py); a real BBO is a MEASUREMENT. These
tests pin the measurement's arithmetic and, above all, its honesty: a missing,
crossed, zero or non-finite quote yields None, never a zero that would read as
"free execution" in a report nobody re-checks.
"""

from __future__ import annotations

import pytest

from trading.costs import fill_cost_breakdown, measured_half_spread_bps


def test_half_spread_exact_bps_math():
    # bid 100 / ask 101 → mid 100.5, half-spread 0.5 → 0.5/100.5*10_000
    assert measured_half_spread_bps(100.0, 101.0) == pytest.approx((1.0 / 100.5) * 5_000)
    # a symmetric quote one bp wide: bid 99.99 / ask 100.01 → mid 100 → 1 bp
    assert measured_half_spread_bps(99.99, 100.01) == pytest.approx(1.0)
    # a 1-tick quote on a 60k instrument is a fraction of a bp, not a whole one
    assert measured_half_spread_bps(60_000.0, 60_000.1) == pytest.approx((0.1 / 60_000.05) * 5_000)
    # a locked book is a real zero-cost quote, not a missing one
    assert measured_half_spread_bps(100.0, 100.0) == 0.0


@pytest.mark.parametrize(
    "bid, ask",
    [
        (None, 101.0),
        (100.0, None),
        (None, None),
        (float("nan"), 101.0),
        (100.0, float("nan")),
        (float("inf"), 101.0),
        (100.0, float("inf")),
        (0.0, 101.0),
        (-1.0, 101.0),
        (100.0, 0.0),
        (100.0, -1.0),
        (101.0, 100.0),  # crossed: the book is broken, not cheap
        ("", 101.0),  # unconvertible garbage
    ],
)
def test_half_spread_absent_is_none_never_zero(bid, ask):
    assert measured_half_spread_bps(bid, ask) is None


def test_breakdown_separates_fee_slip_and_measured_spread():
    out = fill_cost_breakdown(fee_bps=4.0, modeled_slip_bps=2.5, bid=99.99, ask=100.01)
    assert out["fee_bps"] == 4.0
    assert out["modeled_slip_bps"] == 2.5
    assert out["measured_half_spread_bps"] == pytest.approx(1.0)
    # the model over-charged 1.5 bps: the gap is signed, negative
    assert out["spread_gap_bps"] == pytest.approx(1.0 - 2.5)
    assert out["total_modeled_bps"] == pytest.approx(6.5)
    assert out["total_measured_bps"] == pytest.approx(5.0)


def test_breakdown_without_bbo_is_honest_none_not_zero():
    out = fill_cost_breakdown(4.0, 2.5)
    assert out["measured_half_spread_bps"] is None
    assert out["spread_gap_bps"] is None
    assert out["total_measured_bps"] is None
    # the modeled side stands on its own — no quote needed to state an assumption
    assert out["total_modeled_bps"] == pytest.approx(6.5)


def test_breakdown_gap_signed_and_crossed_quote_is_unmeasured():
    # a panic quote (100 bps wide round trip) costs far more than the model said
    wide = fill_cost_breakdown(4.0, 1.0, bid=99.0, ask=101.0)
    assert wide["measured_half_spread_bps"] == pytest.approx(100.0)
    assert wide["spread_gap_bps"] == pytest.approx(99.0)
    assert wide["total_measured_bps"] == pytest.approx(104.0)
    # crossed quote → no measurement, and no invented zero in its place
    crossed = fill_cost_breakdown(4.0, 1.0, bid=101.0, ask=100.0)
    assert crossed["measured_half_spread_bps"] is None
    assert crossed["spread_gap_bps"] is None
    assert crossed["total_measured_bps"] is None


def test_breakdown_rejects_non_finite_model_inputs():
    # a NaN fee would poison every total downstream; refuse at the boundary
    with pytest.raises(ValueError):
        fill_cost_breakdown(float("nan"), 1.0)
    with pytest.raises(ValueError):
        fill_cost_breakdown(1.0, float("inf"))
