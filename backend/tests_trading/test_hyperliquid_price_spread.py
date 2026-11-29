import numpy as np
import pytest

from scripts import hyperliquid_price_spread as model


@pytest.mark.parametrize("stretch, expected", [(120., -1), (80., 1)])
def test_price_signal_uses_only_traded_marks_at_the_frozen_clock(stretch, expected):
    first = (model.START - model.WARMUP) // model.BAR
    prices = np.tile([100., 100., 100., 100., 1.], (2, first + model.WEEK // model.BAR, 1))
    stride = model.DAY // model.BAR
    observed = first - model.OBSERVATION_LAG // model.BAR
    prices[0, :observed:stride, 3] = [98., 102.] * 5
    prices[0, observed, 3] = stretch
    prices[0, observed + 1:, 3] = 200 - stretch
    assert model.price_directions(prices, first) == [expected]

    prices[1, :3 * stride:stride, 4] = 0
    assert model.price_directions(prices, first) == [0]


def test_weekly_long_first_orientation_reaches_shared_replay():
    bars = model.WEEK // model.BAR
    prices = np.tile([100., 100., 100., 100., 1.], (2, bars, 1))
    prices[0, -1, [1, 3]] = 110.
    rates = np.zeros((2, (2 * model.WEEK + model.BAR) // model.HOUR))
    long_first = model.replay(prices, rates, np.zeros(2), 1, directions=[-1])
    assert long_first["basis_usd"] == pytest.approx(500.)
    assert long_first["net_7_days"] == pytest.approx(.05)
    with pytest.raises(ValueError, match="valid direction"):
        model.replay(prices, rates, np.zeros(2), 1, spot=True, directions=[-1])
