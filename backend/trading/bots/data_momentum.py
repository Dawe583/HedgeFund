"""Paper-only data momentum allocator.

This is an explicit experiment, not validated alpha: it reads causal bars,
follows the fast/slow EMA spread, and uses the quant store as a confirmation
layer when a matching point-in-time feature row exists. It is registered in
state `paper` with `paper_only` in its params and cannot be promoted.
"""

from __future__ import annotations

import datetime as dt
import json
import math
import os
import sqlite3
import time
from pathlib import Path

from trading.backtest.engine import Signal
from trading.bots.base import BaseStrategy

_QUANT_SYMBOL = {
    "BTCUSDT": "BTC-USD", "ETHUSDT": "ETH-USD", "SOLUSDT": "SOL-USD",
}
_QUANT_TIMEFRAME = {"BTC-USD": "1h", "ETH-USD": "1h", "SOL-USD": "1h",
                    "xyz:GOLD": "1h", "xyz:NVDA": "1h", "xyz:SP500": "1h"}
_USAGE = Path(os.getenv("QUANT_USAGE_LOG", str(Path(__file__).resolve().parents[2] / "data" / "quant_usage.jsonl")))


def _asof_seconds(index, i: int) -> int | None:
    try:
        stamp = index[i]
        if isinstance(stamp, (int, float)):
            value = float(stamp)
            return int(value / 1e9) if value > 1e12 else int(value)
        if hasattr(stamp, "timestamp"):
            return int(stamp.timestamp())
    except Exception:
        return None
    return None


def _features(symbol: str, asof: int) -> dict[str, float] | None:
    quant_symbol = _QUANT_SYMBOL.get(symbol, symbol)
    path = Path(os.getenv("QUANT_DB", str(Path(__file__).resolve().parents[2] / "data" / "quant_data.db")))
    if not path.exists():
        return None
    timeframe = _QUANT_TIMEFRAME.get(quant_symbol, "1d")
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        rows = con.execute(
            "select feature,value,ts from features where symbol=? and timeframe=? and ts<=? "
            "order by ts desc, feature limit 40", (quant_symbol, timeframe, asof),
        ).fetchall()
        con.close()
    except sqlite3.Error:
        return None
    latest = max((int(row[2]) for row in rows), default=None)
    if latest is None:
        return None
    return {str(row[0]): float(row[1]) for row in rows if int(row[2]) == latest and row[1] is not None}


class DataMomentum(BaseStrategy):
    name = "datamom"
    timeframe = "1h"

    def __init__(self, fast: int = 12, slow: int = 48, stop_atr: float = 2.5,
                 tp_rr: float = 2.0, paper_only: bool = True, symbol: str = ""):
        self.fast = int(fast)
        self.slow = int(slow)
        self.stop_atr = float(stop_atr)
        self.tp_rr = float(tp_rr)
        self.paper_only = bool(paper_only)
        self.symbol = str(symbol)
        self.quant_reads = 0
        self._last_usage = 0.0
        self._record(_features(self.symbol, int(time.time())) if self.symbol else None,
                     bool(self.symbol), phase="init")

    def _record(self, quant: dict[str, float] | None, used: bool, phase: str = "signal") -> None:
        self.quant_reads += 1
        now = time.time()
        if now - self._last_usage < 60:
            return
        self._last_usage = now
        try:
            _USAGE.parent.mkdir(parents=True, exist_ok=True)
            with _USAGE.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps({
                    "ts": dt.datetime.now(dt.UTC).isoformat(), "pid": os.getpid(),
                    "engine_symbol": self.symbol, "quant_symbol": _QUANT_SYMBOL.get(self.symbol, self.symbol),
                    "used": used, "phase": phase, "features": quant or {},
                }, sort_keys=True) + "\n")
        except OSError:
            pass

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

            asof = _asof_seconds(df.index, i)
            quant = _features(self.symbol, asof) if self.symbol and asof is not None else None
            if quant:
                momentum = quant.get("momentum_20")
                funding_z = quant.get("funding_z")
                if momentum is not None and (momentum > 0) != (spread > 0):
                    self._record(quant, False)
                    return None
                if funding_z is not None and (
                    (side == "long" and funding_z > 2.0) or (side == "short" and funding_z < -2.0)
                ):
                    self._record(quant, False)
                    return None
                xs_rank = quant.get("xs_momentum_rank")
                if xs_rank is not None and (
                    (side == "long" and xs_rank < 0.4) or (side == "short" and xs_rank > 0.6)
                ):
                    self._record(quant, False)
                    return None
                confidence = min(0.95, confidence + 0.05)
            self._record(quant, quant is not None)
            return Signal(side=side, confidence=round(confidence, 3),
                          stop_atr=self.stop_atr, tp_rr=self.tp_rr)
        except Exception:
            return None
