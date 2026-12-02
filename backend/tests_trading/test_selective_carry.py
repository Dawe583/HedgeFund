import pandas as pd
import pytest

from trading import selective_carry as sc
from trading.candidates import FAMILY_BUDGETS, selective_carry_candidates
from trading.carry import LEG_COST, CarryTapeError
from trading.search import OOS_SPLIT


def _tapes(rates, *, perp_close=None, perp_high=None):
    times = pd.date_range(OOS_SPLIT, periods=2 * len(rates), freq="4h")
    funding = pd.DataFrame({"funding_time": times[::2], "rate": rates, "mark_price": 100.0})
    spot = pd.DataFrame({"open": 100.0, "close": 100.0}, index=times)
    perp = spot.assign(high=100.0)
    if perp_close is not None:
        perp["close"] = perp_close
        perp["open"] = [100.0] + list(perp["close"].iloc[:-1])
        perp["high"] = perp[["open", "close"]].max(axis=1)
    if perp_high is not None:
        perp["high"] = perp_high
    return funding, perp, spot


def _cash(apr=0.0):
    return pd.Series(apr, index=pd.date_range(OOS_SPLIT - pd.Timedelta(days=10), periods=20, freq="D"))


def test_always_on_control_earns_funding_on_committed_capital():
    funding, perp, spot = _tapes([0.001] * 4)
    res = sc.run_selective_book(funding, perp, spot, _cash(), hl=None, horizon=None, leverage=2)
    capital = 1.5
    assert res.weights.tolist() == [1.0] * 8
    assert res.excess[::2] == pytest.approx([-2 * LEG_COST / capital] + [0.001 / capital] * 3)
    assert res.transitions == 1 and res.liquidation is None


def test_flat_book_scores_zero_excess_and_earns_cash():
    funding, perp, spot = _tapes([0.0] * 30)
    res = sc.run_selective_book(funding, perp, spot, _cash(4.0), hl=3, horizon=21, leverage=1)
    assert res.weights.max() == 0
    assert res.excess == pytest.approx([0.0] * len(res.excess))
    assert res.on_capital == pytest.approx(res.cash)
    assert res.cash[0] == pytest.approx(0.04 * 4 / (24 * 365))


def test_hurdle_keeps_book_flat_when_carry_only_beats_zero():
    # 1bp per 8h is ~11%/yr on notional but below a 20% APR hurdle on K = 2
    funding, perp, spot = _tapes([0.0001] * 40)
    flat = sc.run_selective_book(funding, perp, spot, _cash(20.0), hl=3, horizon=90, leverage=1)
    held = sc.run_selective_book(funding, perp, spot, _cash(0.0), hl=3, horizon=90, leverage=1)
    assert flat.weights.max() == 0
    assert held.weights.max() > 0


def test_forecast_uses_only_earlier_settlements():
    rates = [0.0] * 10
    rates[6] = 0.05
    funding, perp, spot = _tapes(rates)
    res = sc.run_selective_book(funding, perp, spot, _cash(), hl=3, horizon=21, leverage=1)
    by_settlement = res.weights[::2]
    assert by_settlement[6] == 0 and by_settlement[7] > 0


def test_drift_rebalance_is_charged_and_liquidation_recorded():
    closes = [100.0, 100.0, 130.0, 130.0, 130.0, 130.0]
    funding, perp, spot = _tapes([0.001] * 3, perp_close=closes)
    res = sc.run_selective_book(funding, perp, spot, _cash(), hl=None, horizon=None, leverage=2)
    assert res.rebalances == 1 and res.liquidation is None
    high = [100.0, 100.0, 151.0, 130.0, 130.0, 130.0]
    funding, perp, spot = _tapes([0.001] * 3, perp_close=closes, perp_high=high)
    res = sc.run_selective_book(funding, perp, spot, _cash(), hl=None, horizon=None, leverage=2)
    assert res.liquidation == perp.index[2]


@pytest.mark.parametrize("z,held,w", [(-1, True, 0), (0.1, False, 0), (0.1, True, 0.25),
                                      (0.6, False, 0.5), (3.0, False, 1.0), (float("nan"), True, 0)])
def test_target_weight_is_quantized(z, held, w):
    assert sc.target_weight(z, held) == w


def test_missing_cash_tape_and_leverage_above_cap_refuse():
    funding, perp, spot = _tapes([0.001] * 4)
    with pytest.raises(CarryTapeError):
        sc.run_selective_book(funding, perp, spot, pd.Series(dtype=float), hl=None, horizon=None, leverage=1)
    stale = pd.Series(4.0, index=[OOS_SPLIT - pd.Timedelta(days=30)])
    with pytest.raises(CarryTapeError):
        sc.run_selective_book(funding, perp, spot, stale, hl=None, horizon=None, leverage=1)
    with pytest.raises(ValueError):
        sc.run_selective_book(funding, perp, spot, _cash(), hl=None, horizon=None, leverage=9)


def test_grid_fits_declared_budget():
    cells = [(c.name, s) for c in selective_carry_candidates() for s in c.symbols]
    assert len(cells) == len(set(cells)) == 30
    assert FAMILY_BUDGETS["M-selective-carry"] == 36
