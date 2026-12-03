"""Paper-only data momentum allocator.

This is an explicit experiment, not validated alpha: it reads only causal
bars, follows the fast/slow EMA spread, and is registered in state `paper`
with `paper_only` in its params. It cannot be promoted by the normal
lifecycle; it exists so both paper books exercise a data-driven allocation
instead of only the random control.
"""

from __future__ import annotations

import math

from trading.backtest.engine import Signal
from trading.bots.base import BaseStrategy


class DataMomentum(BaseStrategy):
    name = "datamom"
    timeframe = "1h"

    def __init__(
        self,
        fast: int = 12,
        slow: int = 48,
        stop_atr: float = 2.5,
        tp_rr: float = 2.0,
        paper_only: bool = True,
    ):
        self.fast = int(fast)
        self.slow = int(slow)
        self.stop_atr = float(stop_atr)
        self.tp_rr = float(tp_rr)
        self.paper_only = bool(paper_only)

    def signal(self, i: int, df) -> Signal | None:
        try:
            if df is None or i < self.slow + 1 or i >= len(df):
                return None
            close = df["close"].astype(float)
            fast = close.ewm(span=self.fast, adjust=False).mean().iloc[i]
            slow = close.ewm(span=self.slow, adjust=False).mean().iloc[i]
            if not math.isfinite(fast) or not math.isfinite(slow) or slow <= 0:
                return None
            spread = fast / slow - 1.0
            if abs(spread) < 0.002:
                return None
            atr = (df["high"].astype(float) - df["low"].astype(float)).rolling(14).mean().iloc[i]
            if not math.isfinite(atr) or atr <= 0:
                return None
            side = "long" if spread > 0 else "short"
            confidence = min(0.9, 0.58 + abs(spread) * 8.0)
            return Signal(
                side=side,
                confidence=round(confidence, 3),
                stop_atr=self.stop_atr,
                tp_rr=self.tp_rr,
            )
        except Exception:
            return None
