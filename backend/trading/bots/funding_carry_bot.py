"""F2 — funding-carry direction. Declared in program-2026-11-26 before the
machinery existed:

    at persistently positive funding longs pay shorts — direction follows
    the funding regime, entries deviation-timed; whether harvesting the
    transfer survives price movement is the hypothesis.

Mechanism: funding is a transfer between crowded and uncrowded sides. A
persistently positive rate means longs are the crowded side — they pay
~7-8%/yr (measured across 10 symbols x 1095d, same evening) AND crowded
positioning unwinds against them. The bot rides the uncrowded side:

    regime = mean of the last `lookback` settlement rates
    long when regime <= -threshold, short when regime >= +threshold
    optional deviation timing: enter only when price is stretched AGAINST
    the intended side (cheap entry into the carry — dev_z sign opposes
    the position direction by at least entry_dev ATRs)
    exit on regime flip (sign change past the opposite threshold) or
    time-stop at max_bars bars

The strategy reads timestamped funding events from closed bars, not
the future, and counts each settlement even when a bar contains several.
"""

from __future__ import annotations

import math

import numpy as np

from trading.backtest.engine import Signal
from trading.bots.base import BaseStrategy, frame_scalar
from trading.funding import COLUMN as FUNDING_COLUMN


class FundingCarry(BaseStrategy):
    name = "fundingcarry"
    timeframe = "1h"
    regime_column = "_fc_regime"
    dev_z_column = "_fc_dev_z"
    signal_columns = ("close", "atr_pct")
    optional_signal_columns = (FUNDING_COLUMN, regime_column, dev_z_column)
    inject_after_funding = True

    def __init__(
        self,
        lookback: int = 9,          # settlement events in the regime mean (9 = 3 days)
        threshold: float = 0.00005, # 0.005%/8h regime significance bar
        entry_dev: float = 0.0,     # ATRs of contrary stretch required (0 = none)
        max_bars: int = 72,         # time-stop: 72h = 9 settlement events
    ) -> None:
        self.lookback = lookback
        self.threshold = threshold
        self.entry_dev = entry_dev
        self.max_bars = max_bars

    def inject_frame(self, df, symbol: str):
        """Precompute the causal funding-regime series for validation.

        Every row uses only settlements visible through that row. The replay
        keeps rates chronologically, then sums the newest-first tail in the
        same order as the fallback backward scan, so the carried column is
        bit-identical rather than a faster approximation.
        """
        need_regime = FUNDING_COLUMN in df.columns and self.regime_column not in df
        need_dev_z = self.dev_z_column not in df and {"close", "atr_pct"} <= set(df.columns)
        if not need_regime and not need_dev_z:
            return df
        out = df.copy()
        if need_regime:
            rates = []
            regimes = np.full(len(df), np.nan)
            for pos, events in enumerate(df[FUNDING_COLUMN].array):
                rates.extend(event.rate for event in events)
                count = len(rates)
                if count >= 3:
                    regimes[pos] = sum(reversed(rates[-self.lookback:])) / min(count, self.lookback)
            out[self.regime_column] = regimes
        if need_dev_z:
            close = df["close"].to_numpy(dtype=float)
            atr_pct = df["atr_pct"].to_numpy(dtype=float)
            dev_z = np.zeros(len(df))
            for pos in range(len(df)):
                start = max(0, pos - 24)
                window = close[start:pos + 1]
                close_now = float(close[pos])
                atr_now = float(atr_pct[pos])
                atr_abs = atr_now * close_now if math.isfinite(atr_now) and atr_now > 0 else close_now * 0.01
                if len(window) >= 8 and atr_abs > 0:
                    dev_z[pos] = (close_now - float(window.mean())) / atr_abs
            out[self.dev_z_column] = dev_z
        return out

    def _regime(self, df, i: int | None = None) -> float | None:
        """Mean of the last `lookback` settlement rates visible so far, or
        None when fewer than 3 events exist — a regime needs evidence, and
        a single print is noise, never a regime."""
        pos = len(df) - 1 if i is None else i
        if self.regime_column in df.columns:
            if pos >= len(df):
                return None
            try:
                value = float(frame_scalar(df, self.regime_column, pos))
            except (TypeError, ValueError):
                return None
            return value if math.isfinite(value) else None
        if FUNDING_COLUMN not in df.columns:
            return None
        visible = df if pos == len(df) - 1 else df.iloc[: pos + 1]
        rates = []
        for events in reversed(visible[FUNDING_COLUMN].array):
            rates.extend(event.rate for event in reversed(events))
            if len(rates) >= self.lookback:
                break
        return sum(rates[:self.lookback]) / min(len(rates), self.lookback) if len(rates) >= 3 else None

    def signal(self, i: int, df) -> Signal | None:
        try:
            regime = self._regime(df, i)
            if regime is None:
                return None
            close = float(frame_scalar(df, "close", i))
            atr_pct = float(frame_scalar(df, "atr_pct", i)) if "atr_pct" in df else float("nan")
            if not (math.isfinite(close) and close > 0):
                return None
            atr_abs = atr_pct * close if math.isfinite(atr_pct) and atr_pct > 0 else close * 0.01

            # deviation in ATR units from the rolling 24h mean — computed
            # internally because the feature frame has no dev_z column; the
            # funding bot is the only consumer and a feature for one consumer
            # is premature abstraction
            if self.dev_z_column in df:
                dev_z = float(frame_scalar(df, self.dev_z_column, i))
            else:
                look = df["close"].iloc[max(0, i - 24): i + 1]
                dev_z = 0.0
                if len(look) >= 8 and atr_abs > 0:
                    dev_z = (close - float(look.mean())) / atr_abs
            # wide protective stops: carry positions sit through noise — the
            # harvest accrues per settlement, not per tick. 4 ATR stop, no
            # take-profit: the exit is the regime, not a price target.
            # the harness vocabulary requires a numeric tp_rr; the honest
            # "no price target" is 12x the stop — unreachable in practice,
            # so exits stay regime/timeout exactly as declared
            stop_atr, tp_rr = 4.0, 12.0

            direction = 0
            if regime >= self.threshold:
                direction = -1  # positive funding: longs pay — be short
            elif regime <= -self.threshold:
                direction = +1  # negative funding: shorts pay — be long
            if direction == 0:
                return None

            # deviation timing: enter only when price is stretched against
            # the intended side — the carry is the same, the entry is cheaper
            if self.entry_dev > 0:
                if direction == -1 and dev_z < self.entry_dev:
                    return None  # short wants price stretched UP first
                if direction == +1 and dev_z > -self.entry_dev:
                    return None  # long wants price stretched DOWN first

            side = "short" if direction == -1 else "long"
            confidence = min(1.0, abs(regime) / (3 * self.threshold))
            return Signal(side=side, confidence=confidence, stop_atr=stop_atr, tp_rr=tp_rr)
        except Exception:
            return None
