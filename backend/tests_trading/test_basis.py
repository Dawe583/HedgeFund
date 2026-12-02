import numpy as np
import pandas as pd
import pytest

from trading import basis
from trading.candidates import FAMILY_BUDGETS, basis_candidates
from trading.carry import CarryTapeError
from trading.search import OOS_SPLIT

N = 800  # 4h bars


def _tapes(*, basis_apr=0.10, expiry_bars=None, seed=0):
    """One synthetic quarterly chain: spot random walk + future at a fixed
    contango premium decaying linearly into expiry."""
    rng = np.random.default_rng(seed)
    times = pd.date_range(OOS_SPLIT, periods=N, freq="4h")
    spot_close = 100.0 * np.exp(np.cumsum(rng.normal(0, 0.01, N)))
    spot_open = np.r_[spot_close[0], spot_close[:-1]]
    spot = pd.DataFrame({
        "open": spot_open, "high": np.maximum(spot_open, spot_close),
        "low": np.minimum(spot_open, spot_close), "close": spot_close,
    }, index=times)
    expiry_bars = expiry_bars or N // 2
    contracts = pd.DataFrame({
        "instrument": ["Q1", "Q2"],
        "creation_ts": [times[0], times[expiry_bars // 2]],
        "expiry_ts": [times[0] + pd.Timedelta(days=60), times[-1] + pd.Timedelta(days=30)],
    })
    # contract lives: Q1 up to its expiry, Q2 listed from mid-run on — but
    # the 21-day roll bound means the book only ever holds them while
    # DTE >= 21d, so a roll happens when Q1 ages out
    fut = {}
    for name, start_i in (("Q1", 0), ("Q2", expiry_bars // 2)):
        exp = contracts.loc[contracts.instrument == name, "expiry_ts"].iloc[0]
        dte = np.maximum((exp - times) / pd.Timedelta(days=1), 0.0)
        premium = 1.0 + basis_apr * dte / 365.0
        close = spot_close * premium
        open_ = np.r_[close[0], close[:-1]]
        df = pd.DataFrame({"open": open_, "high": np.maximum(open_, close),
                           "low": np.minimum(open_, close), "close": close,
                           "n": 4}, index=times)
        df.iloc[:start_i] = np.nan
        fut[name] = df
    perp = pd.DataFrame({"open": spot_open, "high": np.maximum(spot_open, spot_close),
                         "low": np.minimum(spot_open, spot_close), "close": spot_close}, index=times)
    funding_cost = np.zeros(N)
    return spot, contracts, fut, perp, funding_cost


def _cash(apr=0.0):
    return pd.Series(apr, index=pd.date_range(OOS_SPLIT - pd.Timedelta(days=10), periods=200, freq="D"))


_KW = dict(leg="spot", hl=24, horizon=90, leverage=1, roll_dte=21)


def test_basis_book_captures_contango_and_is_causal():
    spot, contracts, fut, perp, fcost = _tapes(basis_apr=0.20)
    res = basis.run_basis_book(spot, contracts, fut, perp, fcost, _cash(), **_KW)
    assert res.entries > 0 and res.liquidation is None
    assert np.isfinite(res.excess).all()
    assert res.basis_apr[np.isfinite(res.basis_apr)].mean() == pytest.approx(0.20, abs=0.05)
    n = 400
    cut = basis.run_basis_book(*_tapes(basis_apr=0.20), _cash(), **_KW)
    np.testing.assert_array_equal(res.weights[:n], cut.weights[:n])


def test_flat_book_scores_zero_excess():
    args = _tapes(basis_apr=-0.10)  # backwardation: the selective rule stays flat
    res = basis.run_basis_book(*args, _cash(4.0), **_KW)
    assert (res.weights == 0).all()
    assert res.excess == pytest.approx(np.zeros(len(res.excess)))
    assert res.on_capital == pytest.approx(res.cash)


def test_always_on_control_holds_through_a_roll():
    res = basis.run_basis_book(*_tapes(basis_apr=0.15), _cash(),
                               **{**_KW, "hl": None, "horizon": None})
    assert (res.weights[1:] == 1.0).all()  # bar 0 is the flat seed
    assert res.rolls >= 1  # Q1 ages past the 21-day bound into Q2


def test_perp_leg_pays_measured_funding():
    args = _tapes(basis_apr=0.20)
    base = basis.run_basis_book(*args, _cash(), **{**_KW, "leg": "perp"})
    args[4][:] = 0.001  # 0.1%/bar of funding cost on the long leg
    taxed = basis.run_basis_book(*args, _cash(), **{**_KW, "leg": "perp"})
    assert taxed.excess.sum() < base.excess.sum()


def test_short_future_liquidation_is_recorded():
    spot, contracts, fut, perp, fcost = _tapes(basis_apr=0.20)
    for df in fut.values():
        df["high"] = df["high"].copy()
        df.loc[df.index[500], "high"] = df["close"].iloc[500] * 3.0
    res = basis.run_basis_book(spot, contracts, fut, perp, fcost, _cash(),
                               **{**_KW, "hl": None, "horizon": None})
    assert res.weights[499] > 0
    assert res.liquidation == spot.index[500]


def test_validation_bounds_and_tape_errors():
    args = _tapes()
    with pytest.raises(ValueError):
        basis.run_basis_book(*args, _cash(), **{**_KW, "leverage": 9})
    with pytest.raises(ValueError):
        basis.run_basis_book(*args, _cash(), **{**_KW, "roll_dte": 3})
    with pytest.raises(ValueError):
        basis.run_basis_book(*args, _cash(), **{**_KW, "leg": "margin"})
    with pytest.raises(CarryTapeError):
        basis.run_basis_book(*args, pd.Series(dtype=float), **_KW)
    dead = _tapes()
    dead = (dead[0], dead[1].iloc[:1], dead[2], dead[3], dead[4])  # no Q2: tail uncovered
    with pytest.raises(CarryTapeError):
        basis.run_basis_book(*dead, _cash(), **_KW)


def test_grid_fits_declared_budget():
    cells = [(c.name, s) for c in basis_candidates() for s in c.symbols]
    assert len(cells) == len(set(cells)) == 40
    assert FAMILY_BUDGETS["O-dated-basis"] == 48
