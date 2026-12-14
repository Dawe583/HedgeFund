"""Fourth carry engine kernel and replay contracts."""

import math

import numpy as np
import pandas as pd
import pytest

from trading.hyperliquid_carry import (
    CarryValidationError,
    _reference_carry_replay,
    equity_with_entry,
    replay_carry,
)

native = pytest.importorskip("hedgefund_native")


def tape(n=24, drift=0.0, funding=0.0001):
    idx = pd.date_range("2026-06-01", periods=n, freq="1h", tz="UTC")
    base = 100 * np.exp(np.cumsum(np.full(n, drift)))
    spot = pd.DataFrame(
        {"open": base, "high": base * 1.001, "low": base * 0.999, "close": base * 1.0005, "volume": 1.0},
        index=idx,
    )
    perp = pd.DataFrame(
        {"open": base * 1.0002, "high": base * 1.0012, "low": base * 0.9992, "close": base * 1.0007, "volume": 1.0},
        index=idx,
    )
    return spot, perp, pd.Series(np.full(n, funding), index=idx)


def arrays(spot, perp, funding):
    return tuple(
        np.asarray(x, dtype=float)
        for x in (
            spot.open, spot.close, perp.open, perp.high, perp.close,
            funding.to_numpy(), perp.open,
        )
    )


def test_native_matches_python_reference():
    rng = np.random.default_rng(11)
    n = 500
    idx = pd.date_range("2026-06-01", periods=n, freq="1h", tz="UTC")
    path = 100 * np.exp(np.cumsum(rng.normal(0.00005, 0.01, n)))
    noise = rng.normal(1, 0.001, n)
    spot = pd.DataFrame({
        "open": path, "high": path * 1.005, "low": path * 0.995,
        "close": path * noise, "volume": 1,
    }, index=idx)
    perp = pd.DataFrame({
        "open": path * 1.0004, "high": path * 1.0054, "low": path * 0.9954,
        "close": path * noise * 1.0002, "volume": 1,
    }, index=idx)
    funding = pd.Series(rng.normal(0.00002, 0.00003, n), index=idx)
    args = arrays(spot, perp, funding)
    got = native.carry_book_replay(*args, 2.0, 14.0, 9.5, 0.05)
    expected = _reference_carry_replay(args, 2.0, 14.0, 9.5, 0.05)
    for actual, exp in zip(got[:3], expected[:3], strict=True):
        np.testing.assert_allclose(np.asarray(actual), exp, rtol=0, atol=1e-9)
    assert got[3] == pytest.approx(expected[3], abs=1e-12)
    assert got[4] == expected[4]


def test_replay_is_prefix_invariant_and_deterministic():
    spot, perp, funding = tape(300, drift=0.0001, funding=0.00002)
    full = replay_carry(spot, perp, funding, leverage=2, spot_fee_bps=14, perp_fee_bps=9.5)
    for cut in (100, 200, 299):
        part = replay_carry(
            spot.iloc[:cut], perp.iloc[:cut], funding.iloc[:cut],
            leverage=2, spot_fee_bps=14, perp_fee_bps=9.5,
        )
        # The one intentional boundary effect is realizing the exit cost at
        # the final close. Everything before that point is a pure causal prefix.
        np.testing.assert_allclose(full.equity.iloc[: cut - 1], part.equity.iloc[:-1], rtol=0, atol=1e-10)
    again = replay_carry(spot, perp, funding, leverage=2, spot_fee_bps=14, perp_fee_bps=9.5)
    pd.testing.assert_series_equal(full.equity, again.equity)


def test_flat_basis_zero_funding_loses_exactly_entry_and_exit_costs():
    spot, perp, funding = tape(48, drift=0.0, funding=0.0)
    # Force every perp mark equal to spot so the cross-venue basis is exactly flat.
    perp[["open", "high", "low", "close"]] = spot[["open", "high", "low", "close"]].to_numpy()
    result = replay_carry(spot, perp, funding, leverage=2, spot_fee_bps=10, perp_fee_bps=10)
    expected_cost = result.entry_cost + result.exit_cost
    final_return = result.equity.iloc[-1] / result.committed_capital - 1
    assert final_return == pytest.approx(-expected_cost / result.committed_capital, rel=1e-10)
    assert result.basis.iloc[-1] == pytest.approx(0.0, abs=1e-9)
    assert result.funding.iloc[-1] == pytest.approx(0.0, abs=1e-12)
    assert equity_with_entry(result).iloc[0] == result.committed_capital


def test_positive_funding_accrues_to_short_excluding_entry_hour():
    spot, perp, funding = tape(5, drift=0.0, funding=0.001)
    perp[["open", "high", "low", "close"]] = spot[["open", "high", "low", "close"]].to_numpy()
    result = replay_carry(spot, perp, funding, leverage=2, spot_fee_bps=0, perp_fee_bps=0)
    expected = sum(0.001 * spot.open.iloc[i] for i in range(1, 5))
    assert result.funding.iloc[-1] == pytest.approx(expected, rel=1e-10)
    assert result.funding.iloc[0] == 0


def test_adverse_high_marks_liquidation_before_close_recovers():
    idx = pd.date_range("2026-06-01", periods=3, freq="1h", tz="UTC")
    spot = pd.DataFrame({"open": [100, 100, 100], "high": [100, 190, 100], "low": [100, 100, 100], "close": [100, 100, 100], "volume": 1}, index=idx)
    perp = spot.copy()
    funding = pd.Series(0.0, index=idx)
    result = replay_carry(spot, perp, funding, leverage=8, spot_fee_bps=0, perp_fee_bps=0)
    assert result.liquidation_index == 1
    assert result.worst_margin_headroom < 1


def test_misaligned_or_gapped_tapes_fail_closed():
    spot, perp, funding = tape(4)
    with pytest.raises(CarryValidationError):
        replay_carry(spot.iloc[:-1], perp, funding, leverage=2, spot_fee_bps=0, perp_fee_bps=0)
    with pytest.raises(CarryValidationError):
        replay_carry(spot.iloc[[0, 2, 3]], perp.iloc[[0, 2, 3]], funding.iloc[[0, 2, 3]], leverage=2, spot_fee_bps=0, perp_fee_bps=0)


def test_cash_reference_time_weights_partial_days_and_lags_weekends():
    from trading.hyperliquid_carry import cash_reference_return

    rates = pd.Series(
        [3.65, 7.30],
        index=pd.to_datetime(["2026-10-01", "2026-10-02"]),
    )
    start = pd.Timestamp("2026-10-03T00:00:00Z")
    # One exact UTC day accrues the prior day's 7.30% annual rate; a midnight
    # end adds no extra day. Friday's 3.65% rate is already stale by then.
    assert cash_reference_return(rates, start, pd.Timestamp("2026-10-04T00:00:00Z")) == pytest.approx(0.0002)
    assert cash_reference_return(rates, start, pd.Timestamp("2026-10-03T12:00:00Z")) == pytest.approx(0.0001)


def test_portfolio_overlay_aligns_only_exact_hourly_carry_and_four_hour_baseline_marks():
    from scripts.compare_carry_portfolio import aligned_series
    from trading.hyperliquid_carry import CarryReplayResult

    start = pd.Timestamp("2026-10-01T00:00:00Z")
    end = start + pd.Timedelta(hours=8)
    nav = [10_000.0, 10_100.0]
    case = {"stress": {"nav": nav}}
    report = {"cases": [
        {"profile": "crypto_tilted", "rule": "trend", **case},
        {"profile": "crypto_tilted", "rule": "passive", **case},
    ]}
    times = pd.date_range(start + pd.Timedelta(hours=1), periods=8, freq="1h")
    carry = CarryReplayResult(
        times=times,
        equity=pd.Series([100.0] * 8, index=times),
        funding=pd.Series([0.0] * 8, index=times),
        basis=pd.Series([0.0] * 8, index=times),
        committed_capital=100.0,
        entry_cost=0.0,
        exit_cost=0.0,
        worst_margin_headroom=float("inf"),
        liquidation_index=-1,
    )
    aligned = aligned_series(report, carry, start, end)
    assert list(aligned.index) == [start, start + pd.Timedelta(hours=4), end]
    assert aligned.loc[end, "baseline_trend"] == pytest.approx(1.01)
    assert aligned.loc[end, "carry"] == pytest.approx(1.0)
    assert aligned.loc[end, "blend"] == pytest.approx(0.75 * 1.01 + 0.25)


def test_statistics_do_not_count_the_entry_anchor_as_an_extra_hour(monkeypatch):
    import trading.hyperliquid_carry as carry

    spot, perp, funding = tape(30, drift=0.0001, funding=0.00002)
    result = replay_carry(spot, perp, funding, leverage=2, spot_fee_bps=14, perp_fee_bps=9.5)
    seen = {}

    def bootstrap(equity, **kwargs):
        seen["bootstrap_initial"] = kwargs.get("initial_capital")
        seen["bootstrap_len"] = len(equity)
        return {"observed_sharpe": 0.0, "ci_lower": 0.0}

    def walk_forward(equity, trades, **kwargs):
        seen["walk_initial"] = kwargs.get("initial_capital")
        seen["walk_len"] = len(equity)
        return {"profitable_windows": 0, "n_windows": 5}

    monkeypatch.setattr(carry, "bootstrap_sharpe_ci", bootstrap)
    monkeypatch.setattr(carry, "walk_forward_analysis", walk_forward)
    carry.summarize_replay(result)
    assert seen == {
        "bootstrap_initial": 1.0,
        "bootstrap_len": 30,
        "walk_initial": 1.0,
        "walk_len": 30,
    }


def test_validation_tape_archive_roundtrip_is_exact(tmp_path):
    from scripts.validate_hyperliquid_carry import read_tape_archive, write_tape_archive

    spot, perp, funding = tape(8, drift=0.0001, funding=0.00002)
    start = spot.index[0]
    end = spot.index[-1] + pd.Timedelta(hours=1)
    path = tmp_path / "tape.json"
    write_tape_archive(path, symbol="BTCUSDT", coin="BTC", start=start, end=end,
                       spot=spot, perp=perp, funding=funding)
    got_spot, got_perp, got_funding = read_tape_archive(
        path, symbol="BTCUSDT", coin="BTC", start=start, end=end,
    )
    pd.testing.assert_frame_equal(got_spot, spot)
    pd.testing.assert_frame_equal(got_perp, perp)
    pd.testing.assert_series_equal(got_funding, funding)
    payload = path.read_text().replace('"open": 100.0', '"open": 100.1', 1)
    path.write_text(payload)
    with pytest.raises(CarryValidationError, match="digest"):
        read_tape_archive(path, symbol="BTCUSDT", coin="BTC", start=start, end=end)


def test_validation_tape_archive_can_slice_a_verified_superset(tmp_path):
    from scripts.validate_hyperliquid_carry import read_tape_archive, write_tape_archive

    spot, perp, funding = tape(8, drift=0.0001, funding=0.00002)
    archive_start = spot.index[0]
    archive_end = spot.index[-1] + pd.Timedelta(hours=1)
    path = tmp_path / "tape.json"
    write_tape_archive(path, symbol="BTCUSDT", coin="BTC", start=archive_start, end=archive_end,
                       spot=spot, perp=perp, funding=funding)
    start = archive_start + pd.Timedelta(hours=2)
    end = archive_end - pd.Timedelta(hours=2)
    got_spot, got_perp, got_funding = read_tape_archive(
        path, symbol="BTCUSDT", coin="BTC", start=start, end=end, allow_subset=True,
    )
    pd.testing.assert_frame_equal(got_spot, spot.loc[start:end - pd.Timedelta(hours=1)])
    pd.testing.assert_frame_equal(got_perp, perp.loc[start:end - pd.Timedelta(hours=1)])
    pd.testing.assert_series_equal(got_funding, funding.loc[start:end - pd.Timedelta(hours=1)])
    with pytest.raises(CarryValidationError, match="cover"):
        read_tape_archive(path, symbol="BTCUSDT", coin="BTC", start=start, end=end)


def test_live_validation_refuses_an_end_after_the_last_closed_hour():
    from scripts.validate_hyperliquid_carry import main

    future = pd.Timestamp.now("UTC").floor("h") + pd.Timedelta(hours=1)
    with pytest.raises(SystemExit, match="last closed UTC hour"):
        main(["--end", future.isoformat()])
