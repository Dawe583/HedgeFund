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
