"""Q-family — the Rust quant market-data engine.

The third engine: the entire signal computation lives in Rust
(`hedgefund_native.quant_ensemble_signals`), a pure function of the causal
prefix — for bar i it reads only rows <= i, so a series computed once over
the full frame agrees at every index with what any truncation of the same
frame would produce. The harness's anti-lookahead discipline is therefore
preserved by construction: this bot never indexes the future because the
engine mathematically cannot.

What the engine is: ensemble time-series momentum (multi-lookback,
vol-diffusion-scaled, averaged so no single horizon dominates) fused with
the continuation deviation measure the F5/F7 ledger evidence supports at
hourly cadence — extensions ride, never fade. One fused z-score, entry
beyond +/-entry_z, exit inside +/-exit_z, vol regime floor/ceiling exactly
as the catalog gates. Pure quant market data: closes and ATR, nothing else
— no funding, no ML artifacts, no cross-sectional crutches.

Why Rust: the sweep pays one kernel backtest per (candidate, symbol) cell,
and every survivor then pays entries-null and synthetic-path ensembles on
top — the signal path is the hot loop inside all of them. The Rust engine
computes the full causal series in one O(n) pass (microseconds for a
multi-year tape) instead of per-bar Python slicing, and the result is
memoized by frame content so the statistical tiers re-use it.

The bot is STATELESS for the same reason TrendMomentum is: positions are
the harness's memory, direction hysteresis is a pure function of the frame,
and a restart contradicts nothing.
"""

import hashlib
import math

import numpy as np

from trading.backtest.engine import Signal
from trading.bots.base import BaseStrategy, frame_column_values

try:
    from hedgefund_native import quant_ensemble_signals as _native_signals
except ModuleNotFoundError as exc:
    if exc.name != "hedgefund_native":
        raise
    _native_signals = None


class RustQuantEnsemble(BaseStrategy):
    name = "rustquant"
    timeframe = "4h"
    series_column = "_rq_signal"
    signal_columns = ("close", "atr_pct")
    optional_signal_columns = (series_column,)

    def __init__(
        self,
        lookbacks: tuple = (84, 168, 336),  # 2/4/8 weeks of 4h bars — the ensemble
        dev_lookback: int = 42,  # one week of 4h bars — the continuation reference mean
        entry_z: float = 1.0,
        exit_z: float = 0.0,
        w_mom: float = 1.0,
        w_dev: float = 0.5,  # continuation confirms momentum rather than dominating it
        vol_floor_pct: float = 0.2,
        vol_ceiling_pct: float = 8.0,
        stop_atr: float = 4.0,
        tp_rr: float = 8.0,  # catastrophe profit-cap, not a target — exits are signal-driven
        confidence: float = 0.7,
    ):
        self.lookbacks = tuple(lookbacks)
        self.dev_lookback = dev_lookback
        self.entry_z = entry_z
        self.exit_z = exit_z
        self.w_mom = w_mom
        self.w_dev = w_dev
        self.vol_floor_pct = vol_floor_pct
        self.vol_ceiling_pct = vol_ceiling_pct
        self.stop_atr = stop_atr
        self.tp_rr = tp_rr
        self.confidence = confidence
        self._cache_key = None
        self._cache_series = None

    def inject_frame(self, df, symbol: str):
        """Compute the causal series once for a validation frame.

        The causality contract makes the value at row i identical whether the
        engine saw the full frame or only its prefix through i, so carrying it
        as a column preserves the anti-lookahead boundary while removing the
        quadratic per-bar recomputation.
        """
        if _native_signals is None or self.series_column in df:
            return df
        close = np.ascontiguousarray(frame_column_values(df, "close"), dtype=np.float64)
        atr_pct = np.ascontiguousarray(frame_column_values(df, "atr_pct"), dtype=np.float64)
        out = df.copy()
        out[self.series_column] = _native_signals(
            close,
            atr_pct,
            [int(x) for x in self.lookbacks],
            int(self.dev_lookback),
            float(self.entry_z),
            float(self.exit_z),
            float(self.w_mom),
            float(self.w_dev),
            float(self.vol_floor_pct),
            float(self.vol_ceiling_pct),
        )
        return out

    def _series(self, df) -> np.ndarray | None:
        """The engine's causal signal series for this frame. Validation frames
        carry it in a column; the fallback digest still covers close/atr so a
        different tape never reuses a series it did not earn."""
        if self.series_column in df:
            return frame_column_values(df, self.series_column)
        if _native_signals is None:
            return None
        close = np.ascontiguousarray(frame_column_values(df, "close"), dtype=np.float64)
        atr_pct = np.ascontiguousarray(frame_column_values(df, "atr_pct"), dtype=np.float64)
        key = hashlib.blake2b(close.tobytes() + atr_pct.tobytes(), digest_size=16).hexdigest()
        if key != self._cache_key:
            self._cache_series = _native_signals(
                close,
                atr_pct,
                [int(x) for x in self.lookbacks],
                int(self.dev_lookback),
                float(self.entry_z),
                float(self.exit_z),
                float(self.w_mom),
                float(self.w_dev),
                float(self.vol_floor_pct),
                float(self.vol_ceiling_pct),
            )
            self._cache_key = key
        return self._cache_series

    def signal(self, i: int, df) -> Signal | None:
        # Never raises: the paper loop calls signal() on every bar including
        # warmup. The series is causal — reading index i is exactly what a
        # truncated-at-i computation would emit.
        try:
            if df is None or i >= len(df):
                return None
            series = self._series(df)
            if series is None:
                return None
            code = int(series[i])
            if code == 1:
                return Signal(side="long", confidence=self.confidence, stop_atr=self.stop_atr, tp_rr=self.tp_rr)
            if code == 2:
                return Signal(side="short", confidence=self.confidence, stop_atr=self.stop_atr, tp_rr=self.tp_rr)
            if code == 3:
                return Signal(side="flat", confidence=self.confidence, stop_atr=self.stop_atr, tp_rr=self.tp_rr)
            return None
        except Exception:
            return None
