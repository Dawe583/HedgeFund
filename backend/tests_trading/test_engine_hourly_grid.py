import datetime as dt

import pandas as pd
import pytest

from trading.hyperliquid_carry import CarryValidationError, align_carry_tapes
from trading.leadlag_engine import ASSETS, LeadLagValidationError, aggregate_four_hour


@pytest.mark.parametrize("zone, minute, count", [
    ("Europe/Prague", 0, 4), ("UTC", 30, 4), ("UTC", 0, 0), ("UTC", 0, 4),
])
def test_shared_but_invalid_grid_is_not_an_hourly_tape(zone, minute, count):
    index = pd.date_range("2024-07-01", periods=count, freq="h", tz=zone) + pd.Timedelta(minutes=minute)
    if zone == "UTC" and not minute and count:
        index = index.insert(2, pd.NaT).delete(3)
    frame = pd.DataFrame(dict(open=1., high=2., low=.5, close=1.), index=index)
    funding = pd.Series(0., index=index)
    with pytest.raises(CarryValidationError, match="UTC"):
        align_carry_tapes(frame, frame, funding)
    with pytest.raises(LeadLagValidationError, match="UTC"):
        aggregate_four_hour(dict.fromkeys(ASSETS, frame), dict.fromkeys(ASSETS, funding))


@pytest.mark.parametrize("zone", ["UTC", "Etc/UTC", dt.timezone.utc])
def test_zero_offset_zone_is_the_utc_grid(zone):
    """UTC is an offset, not a label: Etc/UTC and datetime.timezone.utc key
    the same instants as "UTC" and must be accepted, while a nonzero-offset
    zone (Europe/Prague above) stays rejected."""
    index = pd.date_range("2024-07-01", periods=8, freq="h", tz=zone)
    assert index[0].utcoffset() == dt.timedelta(0)
    frame = pd.DataFrame(dict(open=1., high=2., low=.5, close=1.), index=index)
    funding = pd.Series(0., index=index)

    spot, perp, rates = align_carry_tapes(frame, frame, funding)
    assert spot.index.equals(index) and perp.index.equals(index) and rates.index.equals(index)

    tapes = aggregate_four_hour(dict.fromkeys(ASSETS, frame), dict.fromkeys(ASSETS, funding))
    assert tapes.open.shape == (2, 3) and tapes.funding_rate.shape == (8, 3)
