"""Behavior tests for the research pipeline: anti-lookahead harness, the
validation trio on known inputs, and the CLI end-to-end verdict row."""

import asyncio
import json

import numpy as np
import pandas as pd
import pytest

from trading.backtest.engine import BTConfig, run_backtest
from trading.bots import ScalpTrend
from trading.features import build_features
from trading.harness import wrap as harness_wrap
from trading.models import (
    BacktestRun,
    BacktestValidation,
    init_schema,
    make_engine,
    make_session_factory,
)
from trading.research import validate_strategy
from trading.storage import upsert_candles
from trading.validation import bootstrap_sharpe_ci, monte_carlo_test, walk_forward_analysis
from trading.validation.models import TradeRecord


@pytest.mark.parametrize(("bootstrap", "windows", "expected"), [
    ({"ci_lower": None}, {"n_windows": 3, "profitable_windows": 3}, "rejected"),
    ({"ci_lower": float("nan")}, {"n_windows": 3, "profitable_windows": 3}, "rejected"),
    ({"ci_lower": 0.1}, {"n_windows": 0, "profitable_windows": 0}, "rejected"),
    ({"ci_lower": 0.1}, {"n_windows": 3, "profitable_windows": 2}, "validated"),
])
def test_gate_requires_finite_bootstrap_and_walk_forward_evidence(monkeypatch, bootstrap, windows, expected):
    from trading import research

    # the permutation condition is held PASSING here (p=0.01) so this test
    # measures only what its name says: finite bootstrap + walk-forward
    # evidence. Its veto has dedicated fail-closed tests below.
    monkeypatch.setattr(research, "monte_carlo_test", lambda *a, **kw: {"p_value_sharpe": 0.01})
    monkeypatch.setattr(research, "bootstrap_sharpe_ci", lambda *a, **kw: bootstrap)
    monkeypatch.setattr(research, "walk_forward_analysis", lambda *a, **kw: windows)
    result = research.gate_stats([], [], 15000, 42, 8760, 30, 30)
    assert result["verdict"] == expected


def test_gate_computes_probabilistic_sharpe(monkeypatch):
    from trading import research

    returns = [0.02, -0.01, 0.03, 0.0, 0.01, -0.02, 0.04, 0.01, 0.02, -0.01]
    monkeypatch.setattr(research, "monte_carlo_test", lambda *a, **kw: {"p_value_sharpe": 0.9})
    monkeypatch.setattr(
        research, "bootstrap_sharpe_ci",
        lambda *a, **kw: {"ci_lower": 0.1, "observed_sharpe": 0.4707234295342245},
    )
    monkeypatch.setattr(research, "walk_forward_analysis", lambda *a, **kw: {"n_windows": 3, "profitable_windows": 3})
    result = research.gate_stats(
        _mktrades([value * 10000 for value in returns]), [], 15000, 42, 8760, 30, 30,
    )
    measured = result["validation_payload"]["multiple_testing"]
    assert measured["probabilistic_sharpe"] == 0.9179
    assert measured["skew"] == 0.048
    assert measured["kurtosis"] == 1.96


# ------------------------------------------------ the four-condition gate
#
# Invariant #14 (AGENTS.local.md) requires ALL of: >= 30 trades, permutation
# Sharpe p < 0.05, bootstrap Sharpe 95% CI lower > 0, walk-forward majority
# profitable. The vectors below run the REAL statistics — no monkeypatched
# verdicts — so relaxing any single condition fails here. Policy record:
# docs/research/gate-policy-reconciliation-2026-12-20.md.


def _gate_over(pnls, initial=1000.0, seed=42):
    """gate_stats on a self-consistent fixture: the records and the equity
    path are the same dollar sequence, so no condition is measured on a tape
    the trades did not produce."""
    from trading import research

    records = _mktrades(pnls)
    equity = pd.Series(
        initial + np.cumsum([record.pnl for record in records]),
        index=pd.DatetimeIndex([record.exit_time for record in records]),
    )
    return research.gate_stats(records, equity, initial, seed, 2190, 30, len(records))


def test_gate_validates_only_when_all_four_conditions_hold():
    # wins clustered first: the ordering beats its shuffles (p 0.0), the
    # equity path is positive with a positive CI, 4/5 windows profit
    gate = _gate_over([40.0] * 40 + [-30.0] * 10)
    assert gate["n_trades"] >= 30
    assert gate["p_sharpe"] < 0.05
    assert gate["bs"]["ci_lower"] > 0
    assert gate["wf_pos"] > gate["wf_total"] / 2
    assert gate["verdict"] == "validated"
    assert gate["reasons"] == []


def test_gate_rejects_a_steady_edge_that_fails_the_permutation_veto():
    # The documented false-negative shape (permutation-methodology-
    # 2026-11-26.md): uniform small wins and losses leave every shuffle
    # looking like the original, so p is flat-high while the CI and every
    # walk-forward window are clearly positive. Invariant #14 still says
    # REJECTED — the measured cost of a fail-closed gate, asserted so nobody
    # "repairs" it by dropping the veto again.
    gate = _gate_over([15.0, -10.0] * 20)
    assert gate["n_trades"] >= 30
    assert gate["bs"]["ci_lower"] > 0
    assert gate["wf_pos"] > gate["wf_total"] / 2
    assert gate["p_sharpe"] >= 0.05
    assert gate["verdict"] == "rejected"
    assert any("permutation p" in reason for reason in gate["reasons"])


def test_gate_rejects_a_random_entry_null():
    # Zero-mean random entries: the permutation p can look "significant"
    # (0.009 on this seed) while the edge is nothing — the veto is a
    # necessary condition, never a sufficient one. The null stays rejected.
    rng = np.random.default_rng(7)
    gate = _gate_over(list(np.round(rng.normal(0.0, 20.0, 60), 2)))
    assert gate["n_trades"] == 60
    assert gate["verdict"] == "rejected"
    assert gate["reasons"], "a null must state which conditions failed"


def test_gate_rejects_order_shuffled_winning_trades():
    # The same winning trades interleaved at random: bootstrap and
    # walk-forward still pass, so the permutation veto is the only condition
    # that refuses this row — ordering luck is not edge.
    rng = np.random.default_rng(2)
    gate = _gate_over(list(rng.permutation(np.array([40.0] * 40 + [-30.0] * 10))))
    assert gate["p_sharpe"] >= 0.05
    assert gate["verdict"] == "rejected"
    assert any("permutation p" in reason for reason in gate["reasons"])


@pytest.mark.parametrize("p_value", [0.049, 0.05, 0.06, None])
def test_gate_treats_permutation_p_as_fail_closed(monkeypatch, p_value):
    # < 0.05 validates; the threshold itself and anything above it reject; a
    # missing measurement cannot pass. Bootstrap and walk-forward are patched
    # PASSING so the permutation condition is the only variable.
    from trading import research

    mc = {"p_value_sharpe": p_value}
    monkeypatch.setattr(research, "monte_carlo_test", lambda *a, **kw: mc)
    monkeypatch.setattr(research, "bootstrap_sharpe_ci", lambda *a, **kw: {"ci_lower": 0.1})
    monkeypatch.setattr(
        research, "walk_forward_analysis", lambda *a, **kw: {"n_windows": 3, "profitable_windows": 3}
    )
    gate = research.gate_stats([], [], 15000, 42, 8760, 30, 30)
    assert gate["verdict"] == ("validated" if p_value == 0.049 else "rejected")
    assert gate["p_sharpe"] == p_value


def _synthetic_ohlcv(n=700, seed=11, freq="4h"):
    # high/low must enclose BOTH open and close: the kernel validates OHLC
    # consistency per bar and refuses a frame whose wicks don't cover the body
    rng = np.random.default_rng(seed)
    steps = np.cumsum(rng.normal(2.0, 60, n)) + 40_000
    close = steps
    open_ = np.concatenate([[close[0]], close[:-1]])
    body_hi = np.maximum(open_, close)
    body_lo = np.minimum(open_, close)
    high = body_hi * (1 + np.abs(rng.normal(0, 0.002, n)))
    low = body_lo * (1 - np.abs(rng.normal(0, 0.002, n)))
    vol = np.abs(rng.normal(1000, 100, n))
    idx = pd.date_range("2025-01-01", periods=n, freq=freq, tz="UTC")
    return pd.DataFrame(
        {"open": open_, "high": high, "low": low, "close": close, "volume": vol},
        index=idx,
    )


def _candle_rows(df):
    return [
        {
            "open_time": ts.to_pydatetime(),
            "open": float(r.open),
            "high": float(r.high),
            "low": float(r.low),
            "close": float(r.close),
            "volume": float(r.volume),
        }
        for ts, r in df.iterrows()
    ]


def _mktrades(pnls):
    out = []
    t = pd.Timestamp("2025-01-01", tz="UTC")
    for i, p in enumerate(pnls):
        out.append(
            TradeRecord(
                symbol="X", direction=1, entry_price=100, exit_price=101,
                entry_time=t + pd.Timedelta(hours=i * 2),
                exit_time=t + pd.Timedelta(hours=i * 2 + 1),
                size=1.0, leverage=1.0, pnl=p, pnl_pct=p / 10000,
                exit_reason="x", holding_bars=1, commission=1.0, entry_margin=10000,
            )
        )
    return out


# ------------------------------------------------------------- anti-lookahead


class CheatingStrategy:
    """Reads the future on purpose: signals long whenever the bar 5 ahead is higher."""

    def signal(self, i, df):
        try:
            future_close = df["close"].iloc[i + 5]
            now_close = df["close"].iloc[i]
        except Exception:
            return None
        if future_close > now_close * 1.001:
            from trading.backtest.engine import Signal

            return Signal(side="long", confidence=0.9)
        return None


def test_cheating_strategy_gets_no_future_data():
    df = build_features(_synthetic_ohlcv())
    cfg = BTConfig(fee_pct=0.0, slippage_bps=0.0, confidence_min=0.0)

    bare = run_backtest(df, CheatingStrategy(), cfg, "4h")
    wrapped = run_backtest(df, harness_wrap(CheatingStrategy()), cfg, "4h")

    # Unwrapped, the cheater sees the future and trades constantly; wrapped,
    # every lookahead read explodes inside its own guard and it never trades.
    # The bare-run count is the test's sensitivity witness: if the cheater
    # barely traded unwrapped, zero trades wrapped would prove nothing. The
    # exact count is fixture noise — the discrimination (many vs zero) is not.
    assert len(bare.trades) >= 5
    assert wrapped.trades == []


def test_harness_is_transparent_for_honest_strategies():
    df = build_features(_synthetic_ohlcv())
    cfg = BTConfig(fee_pct=0.0, slippage_bps=0.0, confidence_min=0.0)
    bare = run_backtest(df, ScalpTrend(), cfg, "4h")
    wrapped = run_backtest(df, harness_wrap(ScalpTrend()), cfg, "4h")
    assert len(bare.trades) == len(wrapped.trades)
    for a, b in zip(bare.trades, wrapped.trades):
        assert a["entry_price"] == b["entry_price"]
        assert a["exit_price"] == b["exit_price"]
        assert a["pnl"] == b["pnl"]


# ------------------------------------------------------------ validation trio


def test_permutation_test_separates_ordering_from_luck():
    # Wins clustered first: compounding makes this ordering measurably better
    # than shuffles of the same trades — p must be small.
    ordered = [40.0] * 40 + [-30.0] * 10
    res = monte_carlo_test(_mktrades(ordered), 1000.0, n_simulations=500, seed=42, bars_per_year=2190)
    assert res["p_value_sharpe"] < 0.05
    # The same trades randomly interleaved are indistinguishable from luck.
    # (seed 2 picked so the ordering is a typical shuffle, not a lucky one)
    rng = np.random.default_rng(2)
    shuffled = list(rng.permutation(np.array(ordered)))
    res2 = monte_carlo_test(_mktrades(list(shuffled)), 1000.0, n_simulations=500, seed=42, bars_per_year=2190)
    assert res2["p_value_sharpe"] > 0.2


def test_permutation_test_is_seeded_reproducible():
    pnls = [40.0] * 20 + [-25.0] * 15
    a = monte_carlo_test(_mktrades(pnls), 1000.0, n_simulations=200, seed=7)
    b = monte_carlo_test(_mktrades(pnls), 1000.0, n_simulations=200, seed=7)
    assert a["p_value_sharpe"] == b["p_value_sharpe"]
    assert a["sharpe_samples"] == b["sharpe_samples"]

def test_permutation_survives_ruin_shaped_permutations():
    # the 2026-11-26 artifact: permuted loss clusters replayed at fixed
    # dollars cross zero equity, and the first draft aborted the whole test
    # as 'inconclusive' — on 48/48 F7 cells including winning ones. Ruin is
    # absorbing, not fatal: the test must complete and the drawdown cap at -1.
    pnls = [30.0] * 30 + [-320.0] * 5  # any interleaving ruins the $1000 start
    res = monte_carlo_test(_mktrades(pnls), 1000.0, n_simulations=200, seed=42, bars_per_year=2190)
    assert "error" not in res, f"ruin-shaped permutations must not abort: {res.get('error')}"
    assert res["n_simulations"] == 200
    assert res["actual_max_dd"] >= -1.0
    assert all(isinstance(s, float) for s in res["sharpe_samples"])


def test_bootstrap_ci_sign_follows_equity_direction():
    idx = pd.date_range("2025-01-01", periods=500, freq="4h", tz="UTC")
    up = pd.Series(np.linspace(1000, 1400, 500), index=idx)
    down = pd.Series(np.linspace(1000, 700, 500), index=idx)
    b_up = bootstrap_sharpe_ci(up, bars_per_year=2190, seed=42, initial_capital=1000.0)
    b_down = bootstrap_sharpe_ci(down, bars_per_year=2190, seed=42, initial_capital=1000.0)
    assert b_up["ci_lower"] > 0 and b_up["prob_positive"] == 1.0
    assert b_down["ci_upper"] < 0 and b_down["prob_positive"] == 0.0


def test_stationary_bootstrap_is_deterministic_ring_sample():
    from trading.validation.validation import _stationary_bootstrap

    returns = np.arange(17, dtype=float)
    first = _stationary_bootstrap(returns, 83, 20, np.random.default_rng(42))
    second = _stationary_bootstrap(returns, 83, 20, np.random.default_rng(42))
    np.testing.assert_array_equal(first, second)
    assert len(first) == 83
    assert set(first).issubset(set(returns))


def test_power_uses_annualized_bar_returns_and_their_serial_dependence():
    rng = np.random.default_rng(29)
    clustered = np.repeat(rng.normal(0.0, 0.002, 30), 12)
    shuffled = rng.permutation(clustered)

    def estimate(returns, bars_per_year):
        equity = pd.Series(1000 * np.cumprod(1 + returns))
        return bootstrap_sharpe_ci(
            equity, bars_per_year=bars_per_year, n_bootstrap=200, initial_capital=1000.0,
        )["min_detectable_sharpe"]

    daily = estimate(clustered, 365)
    assert estimate(clustered, 1460) == pytest.approx(2 * daily)
    assert daily > 1.5 * estimate(shuffled, 365)
    assert estimate(np.zeros(60), 365) is None


def test_walk_forward_counts_profitable_windows():
    idx = pd.date_range("2025-01-01", periods=500, freq="4h", tz="UTC")
    up = pd.Series(np.linspace(1000, 1400, 500), index=idx)
    wf = walk_forward_analysis(up, _mktrades([10] * 30), n_windows=5, bars_per_year=2190, initial_capital=1000.0)
    assert wf["profitable_windows"] == 5
    assert wf["n_windows"] == 5


def test_exec_window_span_cuts_tail_without_losing_provenance():
    from trading.research import exec_window_span

    exec_index = pd.date_range("2025-01-01", periods=120, freq="h", tz="UTC")
    tape = pd.DataFrame({"open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0, "volume": 1.0}, index=exec_index)
    tape.attrs["venue"] = "binance-usdm"
    window = tape.iloc[80::4].copy()
    span = exec_window_span(tape, window, "4h")
    assert span.index[0] == window.index[0]
    assert len(span) == 4 * len(window)
    assert span.attrs["venue"] == "binance-usdm"


def test_load_exec_frame_uses_the_finest_stored_timeframe(tmp_path):
    from trading.research import load_exec_frame

    db = f"sqlite:///{tmp_path}/research.db"
    engine = make_engine(db)
    init_schema(engine)
    sf = make_session_factory(engine)
    hourly = _candle_rows(_synthetic_ohlcv(n=8, freq="1h"))
    fifteen = _candle_rows(_synthetic_ohlcv(n=32, freq="15min"))
    with sf() as session:
        upsert_candles(session, "BTCUSDT", "1h", hourly, venue="hyperliquid", instrument_type="perp")
        upsert_candles(session, "BTCUSDT", "15m", fifteen, venue="hyperliquid", instrument_type="perp")
    engine.dispose()

    tape, tape_tf = load_exec_frame(db, "BTCUSDT", "4h", "hyperliquid")

    assert tape_tf == "15m"
    assert tape is not None and len(tape) == len(fifteen)


def test_load_exec_frame_does_not_let_a_tiny_finer_fragment_displace_useful_coverage(tmp_path):
    from trading.research import load_exec_frame

    db = f"sqlite:///{tmp_path}/research.db"
    engine = make_engine(db)
    init_schema(engine)
    sf = make_session_factory(engine)
    hourly = _synthetic_ohlcv(n=30 * 24, freq="1h")
    fragment = _synthetic_ohlcv(n=96, seed=12, freq="15min")
    fragment.index = fragment.index + pd.Timedelta(days=20)
    with sf() as session:
        upsert_candles(session, "BTCUSDT", "1h", _candle_rows(hourly), venue="hyperliquid", instrument_type="perp")
        upsert_candles(session, "BTCUSDT", "15m", _candle_rows(fragment), venue="hyperliquid", instrument_type="perp")
    engine.dispose()
    window = pd.DataFrame({"close": 1.0}, index=pd.date_range("2025-01-01", periods=30 * 6, freq="4h", tz="UTC"))

    tape, tape_tf = load_exec_frame(db, "BTCUSDT", "4h", "hyperliquid", window=window)

    assert tape_tf == "1h"
    assert tape is not None and len(tape) == len(hourly)


def test_mandatory_input_coverage_marks_missing_measured_flow():
    from trading.research import mandatory_input_coverage

    class Strategy:
        mandatory_input_columns = ("signed_volume",)

    df = pd.DataFrame({"signed_volume": [None, None], "close": [1.0, 1.0]})
    assert mandatory_input_coverage(Strategy(), df) == {"signed_volume": 0.0}
    df.loc[1, "signed_volume"] = 2.0
    assert mandatory_input_coverage(Strategy(), df) == {"signed_volume": 0.5}
    assert mandatory_input_coverage(Strategy(), df.drop(columns=["signed_volume"])) == {"signed_volume": 0.0}


def test_clip_frame_to_exec_coverage_uses_fixed_intersection_without_touching_provenance():
    from trading.research import clip_frame_to_exec_coverage

    window_idx = pd.date_range("2026-01-01", periods=4, freq="4h", tz="UTC")
    tape_idx = pd.date_range("2026-01-01 04:00", periods=49, freq="15min", tz="UTC")
    window = pd.DataFrame({"open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0, "volume": 1.0}, index=window_idx)
    tape = pd.DataFrame({"open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0, "volume": 1.0}, index=tape_idx)
    window.attrs["venue"] = "hyperliquid"

    clipped, was_clipped = clip_frame_to_exec_coverage(window, tape, "4h", "15m")

    assert was_clipped is True
    assert list(clipped.index) == list(window_idx[1:])
    assert clipped.attrs["venue"] == "hyperliquid"


# ------------------------------------------------------------- CLI end-to-end


def _seed_research_db(db_url: str, df) -> None:
    engine = make_engine(db_url)
    init_schema(engine)
    sf = make_session_factory(engine)
    with sf() as session:
        upsert_candles(session, "BTCUSDT", "4h", _candle_rows(df), venue="binance-usdm", instrument_type="perp")
    engine.dispose()


def test_validate_writes_verdict_row(tmp_path):
    df = _synthetic_ohlcv()
    research_db = f"sqlite:///{tmp_path}/research.db"
    app_db = f"sqlite:///{tmp_path}/app.db"
    _seed_research_db(research_db, df)

    payload = validate_strategy(
        bot_key="scalp",
        symbol="BTCUSDT",
        timeframe="4h",
        research_db=research_db,
        app_db=app_db,
        seed=42,
    )

    assert payload["verdict"] == "untestable"
    assert "funding: missing settlement history" in " ".join(payload["reasons"])
    assert payload["seed"] == 42
    assert payload["data"]["rows"] == len(df)

    engine = make_engine(app_db)
    sf = make_session_factory(engine)
    with sf() as session:
        rows = session.query(BacktestValidation).all()
        assert len(rows) == 1
        row = rows[0]
        assert row.verdict == payload["verdict"]
        assert row.seed == 42
        assert row.data_rows == len(df)
        assert row.data_source == "binance-usdm"
        assert row.trades_n == payload["trades"]
        # the verdict is consistent with the recorded reasons
        reasons = json.loads(row.reasons_json)
        assert (row.verdict == "validated") == (not reasons)
        # the run row carries the headline metrics
        run = session.get(BacktestRun, row.run_id)
        assert run is not None and run.bot == "scalp"
        validation = json.loads(row.validation_json)
        assert "monte_carlo" in validation and "bootstrap" in validation and "walk_forward" in validation
        assert row.sharpe_actual == payload["sharpe_actual"] == validation["bootstrap"]["observed_sharpe"]
        assert validation["funding"]["funding_events"] == 0
    engine.dispose()


def test_validate_is_reproducible_with_same_seed(tmp_path):
    df = _synthetic_ohlcv()
    research_db = f"sqlite:///{tmp_path}/research.db"
    _seed_research_db(research_db, df)

    first = validate_strategy("scalp", "BTCUSDT", "4h", research_db, f"sqlite:///{tmp_path}/a.db", seed=42)
    second = validate_strategy("scalp", "BTCUSDT", "4h", research_db, f"sqlite:///{tmp_path}/b.db", seed=42)
    assert first["verdict"] == second["verdict"]
    assert first["permutation_p"] == second["permutation_p"]
    assert first["sharpe_ci"] == second["sharpe_ci"]


def test_ingest_uses_public_feed_without_network_in_tests(tmp_path, monkeypatch):
    """ingest pulls rows from the feed and lands them in the candle store."""
    df = _synthetic_ohlcv(n=50)
    rows = _candle_rows(df)

    async def fake_fetch(symbol, interval, **kwargs):
        return rows, "binance"

    import trading.feeds.fallback as fallback_mod

    monkeypatch.setattr(fallback_mod, "fetch_candles_any", fake_fetch)

    from trading.research import _ingest

    db_url = f"sqlite:///{tmp_path}/research.db"
    inserted, venue = asyncio.run(_ingest("BTCUSDT", "4h", 30, db_url))
    assert inserted == 50
    assert venue == "binance"

    engine = make_engine(db_url)
    init_schema(engine)
    sf = make_session_factory(engine)
    from trading.storage import load_candles_df

    with sf() as session:
        back = load_candles_df(session, "BTCUSDT", "4h")
    assert len(back) == 50
    engine.dispose()


def test_migrate_cli_applies_research_schema(tmp_path):
    from sqlalchemy import inspect

    from trading import research

    db_url = f"sqlite:///{tmp_path}/research.db"
    assert research.main(["migrate", "--db", db_url]) == 0
    engine = make_engine(db_url)
    indexes = {row["name"] for row in inspect(engine).get_indexes("candles")}
    assert "ix_candles_symbol_open_time" in indexes
    engine.dispose()


def test_load_candles_pages_exactly_and_keeps_provenance(tmp_path):
    import datetime as dt

    from trading.storage import load_candles_df

    db_url = f"sqlite:///{tmp_path}/research.db"
    engine = make_engine(db_url)
    init_schema(engine)
    sf = make_session_factory(engine)
    start = dt.datetime(2026, 1, 1, tzinfo=dt.UTC)
    rows = [
        {
            "open_time": start + dt.timedelta(hours=hour),
            "open": 100.0 + hour,
            "high": 101.0 + hour,
            "low": 99.0 + hour,
            "close": 100.5 + hour,
            "volume": 10.0 + hour,
        }
        for hour in range(7)
    ]
    with sf() as session:
        upsert_candles(session, "BTCUSDT", "1h", rows, venue="binance-usdm", instrument_type="perp")
        frame = load_candles_df(session, "BTCUSDT", "1h", chunk=3, venue="binance-usdm")
        bounded = load_candles_df(
            session, "BTCUSDT", "1h", chunk=3, venue="binance-usdm",
            open_before=start + dt.timedelta(hours=3),
        )
    assert len(frame) == 7
    assert frame.index.is_monotonic_increasing
    assert str(frame.index.dtype).startswith("datetime64")
    assert frame["close"].tolist() == [row["close"] for row in rows]
    assert len(bounded) == 3
    assert bounded["close"].tolist() == [row["close"] for row in rows[:3]]
    assert frame.attrs["venue"] == "binance-usdm"
    assert frame.attrs["instrument_type"] == "perp"
    engine.dispose()


def test_validate_grid_batches_cells_and_honors_timeframe_overrides(monkeypatch, capsys):
    from trading import research

    calls = []

    def fake_validate_strategy(**kwargs):
        calls.append((kwargs["bot_key"], kwargs["symbol"], kwargs["timeframe"]))
        return {
            "symbol": kwargs["symbol"],
            "verdict": "untestable",
            "trades": 0,
            "validation_id": len(calls),
        }

    monkeypatch.setattr(research, "validate_strategy", fake_validate_strategy)
    code = research.main([
        "validate-grid",
        "--bots", "scalp,fundingcarry",
        "--symbols", "BTCUSDT,ETHUSDT",
        "--timeframe", "4h",
        "--bot-timeframe", "fundingcarry=1h",
        "--db", "sqlite:///research.db",
        "--app-db", "sqlite:///app.db",
    ])

    assert code == 0
    assert calls == [
        ("scalp", "BTCUSDT", "4h"),
        ("scalp", "ETHUSDT", "4h"),
        ("fundingcarry", "BTCUSDT", "1h"),
        ("fundingcarry", "ETHUSDT", "1h"),
    ]
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [line["validation_id"] for line in lines] == [1, 2, 3, 4]
    assert all(line["verdict"] == "untestable" for line in lines)


@pytest.mark.parametrize("error", [RuntimeError, SystemExit])
def test_validate_grid_continues_after_a_cell_error(monkeypatch, capsys, error):
    from trading import research

    def fake_validate_strategy(**kwargs):
        if kwargs["symbol"] == "ETHUSDT":
            raise error("boom")
        return {"symbol": kwargs["symbol"], "verdict": "untestable", "trades": 0, "validation_id": 1}

    monkeypatch.setattr(research, "validate_strategy", fake_validate_strategy)
    code = research.main([
        "validate-grid", "--bots", "scalp", "--symbols", "BTCUSDT,ETHUSDT,SOLUSDT",
        "--db", "sqlite:///research.db", "--app-db", "sqlite:///app.db",
    ])

    assert code == 1
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [line.get("error") is not None for line in lines] == [False, True, False]
    assert lines[1]["error"] == "boom"


def test_ingest_funding_falls_back_to_hyperliquid_marks(tmp_path, monkeypatch, capsys):
    import datetime as dt
    from types import SimpleNamespace

    from sqlalchemy import select
    from trading import quant_data, research
    from trading.feeds import binance_futures, hyperliquid as hl_feed
    from trading.models import FundingRate

    async def blocked(*args, **kwargs):
        raise RuntimeError("HTTP 451")

    hour = dt.datetime(2026, 1, 1, tzinfo=dt.UTC)

    async def candles(*args, **kwargs):
        return [{"open_time": hour, "open": 101.0}]

    async def funding(*args, **kwargs):
        return [{
            "series_key": "venue.hyperliquid.BTC.funding",
            "ts": hour.replace(tzinfo=None),
            "available_time": hour.replace(tzinfo=None),
            "value": 0.0001,
        }]

    monkeypatch.setattr(binance_futures, "funding_history_full", blocked)
    monkeypatch.setattr(hl_feed, "fetch_candles", candles)
    monkeypatch.setattr(quant_data, "fetch_funding_history_rows", funding)
    db = f"sqlite:///{tmp_path}/research.db"

    assert research.cmd_ingest_funding(SimpleNamespace(symbol="BTCUSDT", days=1, db=db)) == 0

    out = json.loads(capsys.readouterr().out)
    assert out["venue"] == "hyperliquid"
    assert out["mark_source"] == "hour_open_approximation"
    engine = make_engine(db)
    with make_session_factory(engine)() as session:
        row = session.execute(select(FundingRate)).scalar_one()
        assert row.symbol == "BTCUSDT"
        assert row.venue == "hyperliquid"
        assert row.rate == 0.0001
        assert row.mark_price == 101.0
    engine.dispose()
