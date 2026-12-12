"""P family — model-decided crypto: a causal ML forecaster decides whether a
base crypto strategy's entries trade at all.

Declared 2026-12-02 with the 8x crypto mandate: the owner's requirement is
that crypto exposure is decided by a MODEL, not by a standalone engine
alone. The bot wraps an existing crypto strategy (the "engine") and routes
every entry it emits through the F12 rolling-regime forecaster:

- `_ml_pred` / `_ml_pred_z` are injected exactly as F12 does — rolling
  retrained predictions with a structural embargo, so every decision the
  model makes is visible to the backtest and identical in paper.
- A long entry trades only when the model z-score is >= `model_z`; a short
  only when it is <= -`model_z`. An engine signal the model does not
  confirm is emitted back with confidence 0.0 — the kernel records the
  honest outcome `below_confidence` instead of silently dropping the
  emission, so the veto itself is measurable in the signals tape.
- On agreement the model adjusts conviction, never direction: confidence is
  the engine's plus a bounded boost from |z|. Leverage stays a declared
  mandate property (design §10: never a function of conviction); the model
  decides entries, the registered risk_profile decides leverage (crypto up
  to 8x via `crypto_high_risk`).
- `model_z=None` bypasses the gate: the engine-only control cell, so the
  family can measure what the model layer adds against the same engine.

Crypto-only by contract: declare it under a crypto risk profile
(`crypto_high_risk` / `crypto_standard`); those profiles structurally
refuse non-crypto universes. It is not a new venue for leverage — the same
profile ceilings, exposure caps, rails and out-of-sample gates apply.
"""

from __future__ import annotations

import math

from trading.backtest.engine import Signal
from trading.bots.base import BaseStrategy, frame_scalar
from trading.bots.breakout_bot import BreakoutVol
from trading.bots.meanrev_bot import MeanRev
from trading.bots.scalp_bot import ScalpTrend
from trading.bots.trend_bot import TrendMomentum

# The engines the model may gate. All are crypto strategy implementations
# already registered in the program; each keeps its own timeframe and
# parameter surface, passed through untouched via `inner_params`.
INNER_STRATEGIES = {
    "trendmom": TrendMomentum,
    "scalp": ScalpTrend,
    "breakout": BreakoutVol,
    "meanrev": MeanRev,
}


class ModelDecision(BaseStrategy):
    name = "modeldecision"

    def __init__(
        self,
        inner: str = "trendmom",
        inner_params: dict | None = None,
        model_z: float | None = 1.0,
        model_confidence_boost: float = 0.05,
        roll_window: int = 2000,
        roll_cadence: int = 24,
        roll_horizon: int = 6,
    ) -> None:
        if inner not in INNER_STRATEGIES:
            raise ValueError(
                f"inner strategy {inner!r} unknown; expected one of {sorted(INNER_STRATEGIES)}"
            )
        if model_z is not None and model_z < 0:
            raise ValueError(f"model_z must be non-negative or None (gate off), got {model_z!r}")
        self.inner_key = inner
        self._inner = INNER_STRATEGIES[inner](**(inner_params or {}))
        self.model_z = model_z
        self.model_confidence_boost = model_confidence_boost
        self.roll_window = roll_window
        self.roll_cadence = roll_cadence
        self.roll_horizon = roll_horizon
        # The wrapped engine's timeframe is this bot's timeframe: signals,
        # predictions and bars all live on the engine's own grid.
        self.timeframe = self._inner.timeframe
        inner_columns = getattr(self._inner, "signal_columns", None)
        if inner_columns is not None:
            self.signal_columns = tuple(dict.fromkeys(inner_columns))
            self.optional_signal_columns = ("_ml_pred_z",)

    def inject_frame(self, df, symbol: str):
        """The engine's own injection first (same contract as a direct run),
        then the F12 causal prediction columns — expanding z-score, never
        centered."""
        injector = getattr(self._inner, "inject_frame", None)
        out = injector(df, symbol) if callable(injector) else df.copy()

        from trading.ml_rolling import rolling_predictions_cached

        preds = rolling_predictions_cached(
            out, symbol, self.timeframe,
            horizon=self.roll_horizon, window=self.roll_window, cadence=self.roll_cadence,
        )
        mean = preds.expanding(min_periods=200).mean()
        std = preds.expanding(min_periods=200).std()
        out["_ml_pred"] = preds
        out["_ml_pred_z"] = (preds - mean) / (std + 1e-12)
        return out

    def signal(self, i: int, df) -> Signal | None:
        sig = self._inner.signal(i, df)
        if sig is None or sig.side not in ("long", "short"):
            return sig
        if self.model_z is None:
            return sig  # engine-only control: the model layer is off

        try:
            z = frame_scalar(df, "_ml_pred_z", i) if "_ml_pred_z" in df.columns else None
            z = float(z) if z is not None else math.nan
        except Exception:
            z = math.nan

        # The model must both agree in sign and clear the conviction band;
        # a NaN or band-failing prediction vetoes. The veto is emitted as the
        # same side at confidence 0.0 so the signals tape records the
        # rejection (`below_confidence`) instead of losing it.
        agree = (
            math.isfinite(z)
            and abs(z) >= self.model_z
            and ((sig.side == "long" and z > 0) or (sig.side == "short" and z < 0))
        )
        if not agree:
            return Signal(side=sig.side, confidence=0.0, stop_atr=sig.stop_atr, tp_rr=sig.tp_rr)

        boost = self.model_confidence_boost * min(abs(z), 4.0)
        return Signal(
            side=sig.side,
            confidence=min(0.95, sig.confidence + boost),
            stop_atr=sig.stop_atr,
            tp_rr=sig.tp_rr,
        )
