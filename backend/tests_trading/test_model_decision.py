"""P family — model-decided crypto: the causal forecaster gates the base
engine's entries, never replaces its rails, sizing or exit logic."""

import math

import numpy as np
import pandas as pd

from trading.backtest.engine import Signal
from trading.bots.model_decision_bot import INNER_STRATEGIES, ModelDecision
from trading.candidates import FAMILY_BUDGETS, model_decision_candidates
from trading.risk_policy import resolve_risk_config


class _FixedEngine:
    """Deterministic inner strategy double: emits what we tell it to."""

    timeframe = "4h"
    name = "fixed"

    def __init__(self, sig):
        self._sig = sig

    def signal(self, i, df):
        return self._sig


def _frame(n=6, z=None):
    idx = pd.date_range("2026-01-01", periods=n, freq="4h", tz="UTC")
    df = pd.DataFrame(
        {"open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0,
         "volume": 1.0, "atr_pct": 0.02},
        index=idx,
    )
    df["_ml_pred"] = np.nan
    df["_ml_pred_z"] = z if z is not None else np.nan
    return df


def _bot_with(inner_cls, **kw):
    bot = ModelDecision(**kw)
    bot._inner = inner_cls
    bot.timeframe = inner_cls.timeframe
    return bot


def test_long_entry_trades_only_when_model_confirms():
    sig = Signal(side="long", confidence=0.7, stop_atr=2.0, tp_rr=2.0)
    df = _frame(z=1.6)
    bot = _bot_with(_FixedEngine(sig), model_z=1.0)
    out = bot.signal(len(df) - 1, df)
    assert out is not None and out.side == "long"
    # model agreement boosts conviction, bounded
    assert 0.7 < out.confidence <= 0.95


def test_model_disagreement_vetoes_on_the_tape():
    """An engine signal the model contradicts becomes a 0-confidence
    emission — the kernel records `below_confidence`, not a silent drop."""
    sig = Signal(side="long", confidence=0.7, stop_atr=2.0, tp_rr=2.0)
    bot = _bot_with(_FixedEngine(sig), model_z=1.0)
    for z in (-2.0, -0.5, 0.4, np.nan):  # wrong sign or below the band
        df = _frame(z=z)
        out = bot.signal(len(df) - 1, df)
        assert out is not None
        assert out.side == "long" and out.confidence == 0.0


def test_short_requires_negative_model_band():
    sig = Signal(side="short", confidence=0.6, stop_atr=2.0, tp_rr=1.5)
    bot = _bot_with(_FixedEngine(sig), model_z=1.0)
    df = _frame(z=-1.8)
    out = bot.signal(len(df) - 1, df)
    assert out.side == "short" and out.confidence > 0.6
    df = _frame(z=2.0)
    out = bot.signal(len(df) - 1, df)
    assert out.confidence == 0.0


def test_model_z_none_is_the_engine_only_control():
    sig = Signal(side="long", confidence=0.7, stop_atr=2.0, tp_rr=2.0)
    bot = _bot_with(_FixedEngine(sig), model_z=None)
    df = _frame(z=-5.0)
    out = bot.signal(len(df) - 1, df)
    assert out is sig  # untouched engine pass-through


def test_flat_and_none_signals_pass_through_ungated():
    bot = _bot_with(_FixedEngine(Signal(side="flat", confidence=0.6)), model_z=1.0)
    df = _frame(z=-3.0)
    out = bot.signal(len(df) - 1, df)
    assert out.side == "flat"
    bot2 = _bot_with(_FixedEngine(None), model_z=1.0)
    assert bot2.signal(len(df) - 1, df) is None


def test_inner_must_be_a_known_crypto_engine():
    import pytest

    with pytest.raises(ValueError, match="inner strategy"):
        ModelDecision(inner="not-a-bot")
    with pytest.raises(ValueError, match="model_z"):
        ModelDecision(model_z=-0.5)


def test_real_inner_constructed_and_timeframe_follows_it():
    bot = ModelDecision(inner="trendmom", inner_params={"lookback_bars": 84})
    assert bot.timeframe == INNER_STRATEGIES["trendmom"].timeframe
    assert bot._inner.lookback_bars == 84
    bot = ModelDecision(inner="scalp")
    assert bot.timeframe == "4h"


def test_signal_columns_compose_inner_inputs_and_model_score():
    bot = ModelDecision(inner="scalp")
    assert bot.optional_signal_columns == ("_ml_pred_z",)
    for column in bot._inner.signal_columns:
        assert column in bot.signal_columns


def test_inject_frame_adds_causal_prediction_columns(monkeypatch):
    df = _frame()
    called = {}

    def fake_preds(frame, symbol, timeframe, **kw):
        called.update(timeframe=timeframe, kw=kw)
        return pd.Series(0.5, index=frame.index)

    import trading.ml_rolling as mlr

    monkeypatch.setattr(mlr, "rolling_predictions_cached", fake_preds)
    bot = ModelDecision(inner="scalp", roll_window=500, roll_cadence=12, roll_horizon=3)
    out = bot.inject_frame(df, "BTCUSDT")
    assert "_ml_pred" in out and "_ml_pred_z" in out
    assert called["timeframe"] == "4h"
    assert called["kw"] == {"horizon": 3, "window": 500, "cadence": 12}
    # NaN warm-up predictions must veto, never pass
    sig = Signal(side="long", confidence=0.7)
    bot._inner = _FixedEngine(sig)
    assert bot.signal(0, out).confidence == 0.0


def test_p_family_grid_shape_and_budget():
    cands = model_decision_candidates()
    assert len(cands) == 6  # 2 inners x 3 model gates
    cells = [(c.name, s) for c in cands for s in c.symbols]
    assert len(cells) == len(set(cells)) == 12
    assert FAMILY_BUDGETS["P-model-decision"] >= 12
    # engine-only controls exist per inner
    controls = [c for c in cands if c.params["model_z"] is None]
    assert {c.params["inner"] for c in controls} == {"trendmom", "scalp"}
    # every candidate makes a usable instance
    inst = cands[0].instance()
    assert isinstance(inst, ModelDecision)


def test_crypto_leverage_mandate_binds_the_family():
    """The 8x cap applies through the crypto profiles; nothing looser exists."""
    profile, cfg = resolve_risk_config("crypto_high_risk", leverage=8.0, symbols=["BTCUSDT"])
    assert cfg.leverage == 8.0
    _, cfg4 = resolve_risk_config("crypto_standard", leverage=4.0, symbols=["BTCUSDT"])
    assert cfg4.leverage == 4.0
    import pytest

    with pytest.raises(ValueError, match="exceeds"):
        resolve_risk_config("crypto_high_risk", leverage=8.01, symbols=["BTCUSDT"])
    # non-crypto stays modest: the mixed profile still caps at 1.5x
    with pytest.raises(ValueError, match="exceeds"):
        resolve_risk_config("multi_asset_modest", leverage=1.6, symbols=["BTCUSDT", "SPY"])
