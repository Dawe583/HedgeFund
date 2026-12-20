"""Tests for the 24/7 hardening: upsert races, kv state, exposure caps,
stale-signal guard, ML gate veto path, killswitch resume."""

import datetime as dt
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from trading.config import Settings
from trading.models import Candle, make_session_factory
from trading.risk import RiskManager


@pytest.fixture
def session_factory(tmp_path):
    from trading.models import init_schema, make_engine

    engine = make_engine(f"sqlite:///{tmp_path}/test.db")
    init_schema(engine)
    return make_session_factory(engine)


# ------------------------------------------------------------------ upsert
def test_upsert_conflict_safe(session_factory):
    from trading.storage import upsert_candles

    row = {
        "open_time": dt.datetime(2026, 1, 1, tzinfo=dt.UTC),
        "open": 1,
        "high": 2,
        "low": 0.5,
        "close": 1.5,
        "volume": 10,
    }
    n1 = upsert_candles(session_factory(), "BTCUSDT", "1m", [row], venue="binance-usdm", instrument_type="perp")
    n2 = upsert_candles(session_factory(), "BTCUSDT", "1m", [row, dict(row, close=1.6)], venue="binance-usdm", instrument_type="perp")
    assert n1 == 1
    assert n2 == 0  # duplicate must never raise nor double-insert
    with session_factory() as s:
        assert s.execute(select(Candle)).scalars().all().__len__() == 1


def test_upsert_large_batch_chunks_below_sqlite_var_limit(session_factory):
    """720+ rows in one multi-row INSERT hit SQLite's ~999 bound-variable
    limit (OperationalError) — upsert must chunk below it."""
    from trading.storage import upsert_candles

    base = dt.datetime(2026, 1, 1, tzinfo=dt.UTC)
    rows = [
        {
            "open_time": base + dt.timedelta(hours=4 * i),
            "open": 1,
            "high": 2,
            "low": 0.5,
            "close": 1.5,
            "volume": 10,
        }
        for i in range(800)  # 800 × 8 cols = 6400 vars > 999 if unchunked
    ]
    n = upsert_candles(session_factory(), "BTCUSDT", "4h", rows, venue="binance-usdm", instrument_type="perp")
    assert n == 800
    # re-running the same batch must stay idempotent
    assert upsert_candles(session_factory(), "BTCUSDT", "4h", rows, venue="binance-usdm", instrument_type="perp") == 0


# ------------------------------------------------------------------ kv state
def test_state_roundtrip(session_factory):
    from trading.models import get_state, set_state

    with session_factory() as s:
        set_state(s, "peak_equity", 1234.5)
    with session_factory() as s:
        assert get_state(s, "peak_equity") == 1234.5
        assert get_state(s, "missing", "dflt") == "dflt"


# ------------------------------------------------------------------ risk
def test_gross_exposure_cap():
    assert RiskManager.gross_exposure_ok(1500, 1000)
    assert not RiskManager.gross_exposure_ok(2500, 1000)
    assert not RiskManager.gross_exposure_ok(100, 0)  # zero equity -> no trade


def test_daily_loss_resets_per_day(session_factory):
    rm = RiskManager(Settings(risk_max_daily_loss_pct=0.02))
    # day 1: breach at -3%
    assert rm.daily_loss_breached(1000, 970)
    # day 2 re-baselines: same equity but day-start = current -> no breach
    assert not rm.daily_loss_breached(970, 969)


def test_killswitch_resume(session_factory):
    from trading.risk import killswitch_state, set_killswitch

    set_killswitch(session_factory, True, note="test")
    assert killswitch_state(session_factory)["tripped"] is True
    set_killswitch(session_factory, False)
    st = killswitch_state(session_factory)
    assert st["tripped"] is False


# ------------------------------------------------------------------ ML gate
def test_ml_gate_veto_path(session_factory):
    import json

    import numpy as np

    from trading.ml.train import FEATURES, LogitModel, deserialize, serialize

    m = LogitModel()
    m.w = np.random.default_rng(0).normal(size=len(FEATURES) + 1)  # +1 bias term
    m.mean = np.zeros(len(FEATURES))
    m.std = np.ones(len(FEATURES))
    m.calib_edges = np.linspace(0, 1, 11)
    m.calib_map = np.full(10, 0.2)  # always-low calibrated prob
    blob = serialize(m)
    json.loads(blob)  # blob is valid JSON
    m2 = deserialize(blob)
    x = np.zeros((1, len(FEATURES)))
    p = float(m2.predict_proba(x)[0])
    assert p < 0.55  # below threshold -> worker must veto


def test_logit_prep_imputes_nan_with_training_mean():
    import numpy as np

    from trading.ml.train import LogitModel

    X = np.array([[10.0, 1.0], [12.0, np.nan], [14.0, 3.0], [np.nan, 5.0]])
    m = LogitModel()
    Xs = m._prep(X, fit=True)
    assert np.allclose(m.mean, [12.0, 3.0])
    assert Xs[3, 0] == pytest.approx(0.0)
    assert Xs[1, 1] == pytest.approx(0.0)


def test_promote_rejects_material_drift(session_factory):
    from trading.ml.train import promote

    wf = {"folds": [{"accuracy": 0.9, "precision_long": 0.9}], "models": []}
    assert promote(session_factory, "gate-BTCUSDT-4h", wf, 30, psi_val=0.30) is False


def test_always_zero_model_scores_balanced_accuracy_at_chance_not_accuracy():
    """The all-majority predictor: raw accuracy flatters it (0.625), balanced
    accuracy pins it at 0.50 — the honest number the promotion gate needs."""
    import numpy as np

    from trading.ml.train import balanced_accuracy

    y = np.array([1, 1, 1, 0, 0, 0, 0, 0], dtype=float)  # base rate 0.375
    always_zero = np.zeros_like(y)
    assert (always_zero == y).mean() == pytest.approx(0.625)
    assert balanced_accuracy(y, always_zero) == pytest.approx(0.50)
    assert balanced_accuracy(y, 1 - always_zero) == pytest.approx(0.50)


@pytest.mark.parametrize("long_rate", [0.0, 0.02, 0.98, 1.0])
def test_promote_rejects_degenerate_long_rate(session_factory, long_rate):
    """An all-zero (or all-one) model can never win by betting the majority."""
    from trading.ml.train import promote
    from trading.models import ModelVersion

    wf = {
        "folds": [
            {
                "accuracy": 0.62,
                "precision_long": 0.0,
                "balanced_accuracy": 0.50,
                "long_rate": long_rate,
            }
        ],
        "models": [],
    }
    assert promote(session_factory, "gate-BTCUSDT-4h", wf, 30, psi_val=0.05) is False
    with session_factory() as s:
        notes = s.execute(select(ModelVersion.notes)).scalar_one()
    assert "degenerate" in notes and "long_rate" in notes


def test_promote_accepts_active_model_and_compares_champion_balanced_accuracy(session_factory):
    """A live-gate challenger (bal 0.58, long_rate 0.38, PSI 0.05) is promoted;
    the next challenger is judged on the champion's stored balanced accuracy,
    not on its own inflated accuracy (0.90 vs a 0.57 balanced score)."""
    from trading.ml.train import promote
    from trading.models import ModelVersion

    wf = {
        "folds": [
            {
                "accuracy": 0.56,
                "precision_long": 0.61,
                "balanced_accuracy": 0.58,
                "long_rate": 0.38,
                "oof_threshold": 0.47,
            }
        ],
        "models": [],
    }
    assert promote(session_factory, "gate-BTCUSDT-4h", wf, 30, psi_val=0.05) is True
    with session_factory() as s:
        champ = s.execute(
            select(ModelVersion).where(ModelVersion.is_champion.is_(True))
        ).scalar_one()
    assert champ.oos_accuracy == pytest.approx(0.56)
    assert "bal_acc=0.5800" in champ.notes
    assert "long_rate=0.3800" in champ.notes

    # bal 0.57 > champion's oos_accuracy 0.56 (would pass) but < its stored
    # bal_acc 0.58 — the gate compares like with like, no migration needed
    weaker = {
        "folds": [
            {
                "accuracy": 0.90,
                "precision_long": 0.90,
                "balanced_accuracy": 0.57,
                "long_rate": 0.38,
            }
        ],
        "models": [],
    }
    assert promote(session_factory, "gate-BTCUSDT-4h", weaker, 30, psi_val=0.05) is False


def test_logit_prep_all_nan_column_is_quiet_and_finite():
    """An all-NaN feature column has no mean to learn: impute 0 and stay
    finite without nanmean/nanstd RuntimeWarnings on every fold."""
    import warnings

    import numpy as np

    from trading.ml.train import LogitModel

    X = np.array([[1.0, np.nan], [2.0, np.nan], [np.nan, np.nan]])
    m = LogitModel()
    with warnings.catch_warnings():
        warnings.simplefilter("error", RuntimeWarning)
        m.fit(X, np.array([0.0, 1.0, 0.0]))
        p = m.predict_proba(X)
    assert np.isfinite(p).all()
    assert m.mean[1] == 0.0
    assert m.std[1] == pytest.approx(1.0)


# ------------------------------------------------------------------ worker bits
def test_stale_signal_guard_constant():
    from trading import paper

    assert paper.SIGNAL_MAX_AGE_BARS <= 2
    assert paper.STALE_CANDLE_S >= 120


def test_exit_price_gap_through():
    from trading.config import Settings
    from trading.paper import PaperEngine

    class _Dummy(PaperEngine):
        def __init__(self):  # no engine boot — just the pricing rule
            self.s = Settings(slippage_bps=2.0)

    eng = _Dummy()
    candle = {"open": 100.0, "high": 101.0, "low": 94.0, "close": 95.0}
    # long SL at 98, candle gapped down through it: fill <= min(open, sl)
    px = eng._exit_price("long", 98.0, candle, take=110.0, hit_sl=True)
    assert px <= 100.0
    # short SL at 97, candle gapped up: fill >= max(open, sl)
    candle2 = {"open": 104.0, "high": 108.0, "low": 103.0, "close": 107.0}
    px2 = eng._exit_price("short", 97.0, candle2, take=90.0, hit_sl=True)
    assert px2 >= 104.0


@pytest.mark.parametrize(("fully_post_entry_high", "timed"), [(None, False), (101, False), (110, False), (101, True)])
@pytest.mark.parametrize("catch_up", [False, True])
def test_legacy_exit_uses_only_the_own_bots_closed_post_entry_bar(
    session_factory, monkeypatch, fully_post_entry_high, timed, catch_up,
):
    import asyncio

    from trading import paper
    from trading.models import OpenPosition, Trade
    from trading.storage import upsert_candles

    class Clock(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return dt.datetime(2026, 11, 29, 15, 45 if catch_up else 44, 30, tzinfo=tz)

    base = dt.datetime(2026, 11, 29, 15, 40, tzinfo=dt.UTC)
    monkeypatch.setattr(paper, "dt", SimpleNamespace(datetime=Clock, timedelta=dt.timedelta, UTC=dt.UTC))
    monkeypatch.setattr(paper, "build_features", lambda frame: frame)
    desk = paper.PaperEngine.__new__(paper.PaperEngine)
    desk.s = Settings(trailing_stop_atr_mult=100.0)
    desk.session_factory = session_factory
    desk.learning = SimpleNamespace(record_outcome=AsyncMock(), maybe_extended_reflect=AsyncMock())
    desk.risk = RiskManager(desk.s)
    desk.killed = False
    desk.peak_equity = desk.s.paper_equity_start
    desk._last_equity_point = desk._last_close_seen = None
    desk._maybe_open_position = AsyncMock()
    hft_entry_counts = []
    phase_order = []
    if timed:
        monkeypatch.setattr(paper, "_TIME_STOP_BARS", 1)

        async def observe_entry(session, bot, *_):
            if bot == "hft":
                phase_order.append("entry")
                hft_entry_counts.append(len(list(session.scalars(select(OpenPosition)))))

        desk._maybe_open_position.side_effect = observe_entry
        desk.learning.maybe_extended_reflect.side_effect = lambda: phase_order.append("reflect")

    def bar(minutes, high):
        return {
            "open_time": base + dt.timedelta(minutes=minutes),
            "open": 100.0, "high": high, "low": 99.0, "close": 100.0, "volume": 10.0,
        }

    with session_factory() as session:
        session.add_all([
            OpenPosition(bot=bot, symbol="BTCUSDT", side="short", qty=1,
                         entry_price=100, stop_loss=105, take_profit=90, opened_at=opened_at)
            for bot, opened_at in [
                ("hft", base + dt.timedelta(minutes=2, seconds=3)),
                ("hft_5m", base - dt.timedelta(minutes=6)),
            ]
        ])
        upsert_candles(session, "BTCUSDT", "5m",
                       [bar(n, 101) for n in range(-1000, -5, 5)] + [dict(bar(-5, 110), close=101)],
                       venue="hyperliquid", instrument_type="perp")
        later_bar = bar(4, 101 if catch_up else 110)
        if timed and catch_up:
            later_bar["close"] = 100.5
        one_minute = [bar(2, 110), later_bar]
        if catch_up:
            one_minute.append(bar(5, 110))
        if timed:
            one_minute.extend(bar(n, 101) for n in range(-200, 2))
        if fully_post_entry_high is not None:
            one_minute.append(bar(3, fully_post_entry_high))
        upsert_candles(session, "BTCUSDT", "1m",
                       one_minute,
                       venue="hyperliquid", instrument_type="perp")

    asyncio.run(desk._evaluate())
    with session_factory() as session:
        closed = {t.bot: t.exit_price for t in session.scalars(select(Trade))}
        still_open = set(session.scalars(select(OpenPosition.bot)))
    expect_hft_exit = fully_post_entry_high == 110 or timed
    assert set(closed) == ({"hft", "hft_5m"} if expect_hft_exit else {"hft_5m"})
    assert still_open == (set() if expect_hft_exit else {"hft"})
    assert desk._last_close_seen == (100.5 if timed and catch_up else 100)
    if timed:
        assert closed["hft"] == 100
        assert hft_entry_counts == [0]
        assert phase_order == ["entry", "reflect"]


@pytest.mark.asyncio
@pytest.mark.parametrize("fallback_first", [False, True])
async def test_exit_catch_up_prefers_the_primary_perp_for_overlapping_candles(session_factory, fallback_first):
    from trading.models import OpenPosition, Trade
    from trading.paper import PaperEngine
    from trading.storage import upsert_candles

    desk = PaperEngine.__new__(PaperEngine)
    desk.s = Settings(trailing_stop_atr_mult=100.0)
    desk.learning = SimpleNamespace(record_outcome=AsyncMock())
    bar_time = dt.datetime(2026, 11, 29, 15, 40, tzinfo=dt.UTC)
    bar = dict(open_time=bar_time, open=100, low=99, close=100, volume=1)
    venues = [("binance-usdm", 101), ("hyperliquid", 110)]
    with session_factory() as session:
        session.add(OpenPosition(
            bot="hft", symbol="BTCUSDT", side="short", qty=1, entry_price=100,
            stop_loss=105, take_profit=90, opened_at=bar_time - dt.timedelta(minutes=1),
        ))
        for venue, high in reversed(venues) if fallback_first else venues:
            upsert_candles(session, "BTCUSDT", "1m", [dict(bar, high=high)], venue=venue, instrument_type="perp")
        assert not await desk._catch_up_exits(session, "hft", bar_time + dt.timedelta(minutes=1))
        assert session.scalar(select(Trade)) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("side", ["long", "short"])
async def test_trailing_stop_cannot_close_on_its_source_bar_even_after_restart(session_factory, side):
    from trading.models import OpenPosition, Trade
    from trading.paper import PaperEngine

    def new_engine():
        desk = PaperEngine.__new__(PaperEngine)
        desk.s = Settings(trailing_stop_atr_mult=1.0)
        desk.learning = SimpleNamespace(record_outcome=AsyncMock())
        return desk

    now = dt.datetime(2026, 11, 29, 15, 40, tzinfo=dt.UTC)
    if side == "long":
        prices = {"open": 105.0, "low": 100.0, "high": 115.0, "close": 114.0}
        initial_stop, updated_stop, target = 95, 101.4, 120
    else:
        prices = {"open": 95.0, "low": 85.0, "high": 100.0, "close": 86.0}
        initial_stop, updated_stop, target = 105, 98.6, 80
    candle = {"open_time": now, **prices}
    with session_factory() as session:
        session.add(OpenPosition(
            bot="hft", symbol="BTCUSDT", side=side, qty=1, entry_price=100,
            stop_loss=initial_stop, take_profit=target, opened_at=now - dt.timedelta(minutes=1),
        ))
        session.commit()
        assert not await new_engine()._maybe_close_positions(session, "hft", candle)
        assert session.scalar(select(OpenPosition.stop_loss)) == pytest.approx(updated_stop)
    with session_factory() as session:
        assert not await new_engine()._maybe_close_positions(session, "hft", candle)
        assert session.scalar(select(Trade)) is None
        next_bar = dict(candle, open_time=now + dt.timedelta(minutes=1))
        assert await new_engine()._maybe_close_positions(session, "hft", next_bar)
        assert session.scalar(select(OpenPosition)) is None


def test_worker_lock_single_instance(tmp_path, session_factory, monkeypatch):
    import fcntl

    import trading.paper as paper_mod
    from trading.config import Settings

    lock_path = tmp_path / "worker.lock"
    with open(lock_path, "w") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

        monkeypatch.setattr(paper_mod, "get_settings", lambda: Settings(data_dir=str(tmp_path)))
        assert paper_mod._acquire_worker_lock() is False  # held by the outer flock
