"""Deterministic features from stored bars. No model, no lookahead."""

from __future__ import annotations

import math
from typing import Any

VERSION = "quant-features-v1"


def _ema(values: list[float], span: int) -> float | None:
    if len(values) < span:
        return None
    alpha = 2 / (span + 1)
    out = values[0]
    for value in values[1:]:
        out = alpha * value + (1 - alpha) * out
    return out


def _rsi(values: list[float], period: int = 14) -> float | None:
    if len(values) <= period:
        return None
    gains, losses = [], []
    for prev, cur in zip(values[-period - 1:-1], values[-period:]):
        delta = cur - prev
        gains.append(max(delta, 0.0))
        losses.append(max(-delta, 0.0))
    avg_gain, avg_loss = sum(gains) / period, sum(losses) / period
    if avg_loss == 0:
        return 100.0
    return 100 - 100 / (1 + avg_gain / avg_loss)


def _atr(bars: list[dict[str, Any]], period: int = 14) -> float | None:
    if len(bars) <= period:
        return None
    ranges = []
    for prev, cur in zip(bars[-period - 1:-1], bars[-period:]):
        ranges.append(max(cur["high"] - cur["low"], abs(cur["high"] - prev["close"]),
                          abs(cur["low"] - prev["close"])))
    return sum(ranges) / period


def compute(bars: list[dict[str, Any]]) -> dict[str, float]:
    """Features from oldest-to-newest bars; every one is known at the last close."""
    if len(bars) < 2:
        return {}
    closes = [float(b["close"]) for b in bars]
    volumes = [float(b.get("volume") or 0) for b in bars]
    returns = [closes[i] / closes[i - 1] - 1 for i in range(1, len(closes)) if closes[i - 1]]
    last = closes[-1]
    out: dict[str, float] = {
        "close": last,
        "return_1": returns[-1] if returns else 0.0,
        "momentum_20": last / closes[-21] - 1 if len(closes) > 20 and closes[-21] else 0.0,
        "volatility_20": (math.sqrt(sum(r * r for r in returns[-20:]) / len(returns[-20:]))
                          if len(returns) >= 5 else 0.0),
    }
    for span in (12, 26):
        value = _ema(closes, span)
        if value is not None:
            out[f"ema_{span}"] = value
    rsi = _rsi(closes)
    if rsi is not None:
        out["rsi_14"] = rsi
    atr = _atr(bars)
    if atr is not None:
        out["atr_14"] = atr
        out["atr_pct"] = atr / last if last else 0.0
    if len(volumes) >= 20:
        mean = sum(volumes[-20:]) / 20
        var = sum((v - mean) ** 2 for v in volumes[-20:]) / 20
        out["volume_z_20"] = (volumes[-1] - mean) / math.sqrt(var) if var > 0 else 0.0
    out["range_pct"] = (bars[-1]["high"] - bars[-1]["low"]) / last if last else 0.0
    return out


def rows(symbol: str, timeframe: str, ts: int, values: dict[str, float]) -> list[dict[str, Any]]:
    return [
        {"symbol": symbol, "timeframe": timeframe, "ts": ts, "feature": key,
         "value": float(value), "version": VERSION}
        for key, value in values.items() if math.isfinite(float(value))
    ]
