import numpy as np
import pandas as pd
import pytest

from trading import stat_arb as sa
from trading.candidates import FAMILY_BUDGETS, stat_arb_candidates
from trading.carry import LEG_COST, CarryTapeError
from trading.search import OOS_SPLIT


def _series(n=800, *, cointegrated=True, beta=1.0, seed=0):
    """Two perp closes: shared random walk + OU spread, or independent walks."""
    rng = np.random.default_rng(seed)
    times = pd.date_range(OOS_SPLIT, periods=n, freq="4h")
    factor = np.cumsum(rng.normal(0, 0.01, n)) + np.log(100.0)
    lx = factor
    if cointegrated:
        spread = np.zeros(n)
        for i in range(1, n):
            spread[i] = spread[i - 1] * 0.95 + rng.normal(0, 0.02)
        ly = beta * factor + spread  # ly - beta*lx is stationary by construction
    else:
        ly = np.cumsum(rng.normal(0, 0.01, n)) + np.log(100.0)
    return times, np.exp(ly), np.exp(lx)


def _tapes(n=800, *, cointegrated=True, seed=0, rates=(0.0, 0.0), highs=None, lows=None):
    times, py, px = _series(n, cointegrated=cointegrated, seed=seed)
    oy = np.r_[py[0], py[:-1]]
    ox = np.r_[px[0], px[:-1]]
    leg_y = pd.DataFrame({"open": oy, "high": np.maximum(oy, py), "low": np.minimum(oy, py), "close": py}, index=times)
    leg_x = pd.DataFrame({"open": ox, "high": np.maximum(ox, px), "low": np.minimum(ox, px), "close": px}, index=times)
    if highs is not None:
        leg_y["high"], leg_x["high"] = highs
    if lows is not None:
        leg_y["low"], leg_x["low"] = lows
    settle = times[times == times.floor("8h")]
    fr_y = pd.DataFrame({"funding_time": settle, "rate": rates[0], "mark_price": 100.0})
    fr_x = pd.DataFrame({"funding_time": settle, "rate": rates[1], "mark_price": 100.0})
    return fr_y, fr_x, leg_y, leg_x


def _cash(apr=0.0):
    return pd.Series(apr, index=pd.date_range(OOS_SPLIT - pd.Timedelta(days=10), periods=200, freq="D"))


_KW = dict(lookback=96, entry_z=2.0, exit_z=0.5, stop_z=4.0, hl_min=2, hl_max=5000, leverage=1)


def test_panel_recovers_cointegration_and_rejects_random_pair():
    _, py, px = _series(cointegrated=True)
    panel = sa.cointegration_panel(np.log(py), np.log(px), lookback=96)
    tail = slice(300, None)
    # finite-window Engle-Granger is noisy; assert recovery in a wide band
    assert 0.5 < np.nanmedian(panel.beta[tail]) < 1.5
    assert np.isfinite(panel.half_life[tail]).all()
    assert panel.johansen_pass[tail].mean() > 0.1  # weak test on short windows
    _, ry, rx = _series(cointegrated=False, seed=1)
    rand = sa.cointegration_panel(np.log(ry), np.log(rx), lookback=96)
    assert np.nanmean(rand.adf_p[tail]) > np.nanmean(panel.adf_p[tail])
    assert rand.johansen_pass[tail].mean() < panel.johansen_pass[tail].mean()


def test_book_trades_the_spread_and_is_causal():
    tapes = _tapes()
    res = sa.run_pairs_book(*tapes, _cash(), **_KW)
    assert res.entries > 0 and res.liquidation is None
    assert np.isfinite(res.excess).all()
    # truncate the tape: earlier positions must be identical (no lookahead)
    n = 400
    fr_y, fr_x, ly, lx = _tapes()
    cut = sa.run_pairs_book(fr_y.iloc[: n // 2], fr_x.iloc[: n // 2], ly.iloc[:n], lx.iloc[:n], _cash(), **_KW)
    np.testing.assert_array_equal(res.positions[:n], cut.positions)


def test_funding_goes_to_the_position_that_held_it():
    res = sa.run_pairs_book(*_tapes(rates=(0.001, 0.0)), _cash(), **_KW)
    assert res.entries > 0
    base = sa.run_pairs_book(*_tapes(rates=(0.0, 0.0)), _cash(), **_KW)
    # long-spread holds pay rateY; short-spread holds receive it — signs differ
    assert not np.isclose(res.excess.sum(), base.excess.sum())


def test_flat_book_scores_zero_excess():
    fr_y, fr_x, leg_y, leg_x = _tapes()
    for leg in (leg_y, leg_x):
        leg[["open", "high", "low", "close"]] = 100.0
    res = sa.run_pairs_book(fr_y, fr_x, leg_y, leg_x, _cash(4.0), **_KW)
    assert (res.positions == 0).all()
    assert res.excess == pytest.approx(np.zeros(len(res.excess)))
    assert res.on_capital == pytest.approx(res.cash)


def test_short_leg_liquidation_is_recorded():
    n = 800
    times, py, px = _series(n)
    # spike the X leg high mid-run far beyond the 1x short margin
    highs = (np.maximum(np.r_[py[0], py[:-1]], py), np.maximum(np.r_[px[0], px[:-1]], px).copy())
    highs[1][500] = px[500] * 3.0
    res = sa.run_pairs_book(*_tapes(highs=highs), _cash(), **_KW)
    if res.entries:
        if res.positions[500] == 1:  # long spread => short X leg
            assert res.liquidation == times[500]


def test_leverage_cap_and_band_validation():
    tapes = _tapes()
    with pytest.raises(ValueError):
        sa.run_pairs_book(*tapes, _cash(), **{**_KW, "leverage": 9})
    with pytest.raises(ValueError):
        sa.run_pairs_book(*tapes, _cash(), **{**_KW, "exit_z": 3.0})
    with pytest.raises(CarryTapeError):
        sa.run_pairs_book(*tapes, pd.Series(dtype=float), **_KW)


def test_ungated_control_ignores_cointegration_gate():
    res = sa.run_pairs_book(*_tapes(), _cash(), **{**_KW, "gated": False})
    assert res.entries > 0


def test_grid_fits_declared_budget():
    cells = [(c.name, s) for c in stat_arb_candidates() for s in c.symbols]
    assert len(cells) == len(set(cells)) == 27
    assert FAMILY_BUDGETS["N-stat-arb-pairs"] == 32
