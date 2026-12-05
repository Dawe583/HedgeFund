"""Deterministic features from stored bars and, when present, the derivative,
order-book and option tables. No model, no lookahead.

Every optional input row carries a `ts`; anything stamped after the last bar's
close is ignored, so a caller that hands over a whole series still gets a
point-in-time answer. A missing input leaves its feature absent rather than
zero-filled.
"""

from __future__ import annotations

import math
import re
from typing import Any, Iterable, Mapping

VERSION = "quant-features-v2"

FUNDING_WINDOW = 48
OI_LOOKBACK = 24
MIN_CORR_RETURNS = 5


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


def _upto(rows: Iterable[Mapping[str, Any]], cutoff: int) -> list[Mapping[str, Any]]:
    """Rows stamped at or before the cutoff; an unstamped row is taken as given."""
    return [row for row in rows
            if row.get("ts") is None or int(row["ts"]) <= cutoff]


def _zscore(values: list[float], window: int = FUNDING_WINDOW) -> float | None:
    tail = values[-window:]
    if len(tail) < 3:
        return None
    mean = sum(tail) / len(tail)
    var = sum((value - mean) ** 2 for value in tail) / len(tail)
    if var <= 0:
        return None
    return (tail[-1] - mean) / math.sqrt(var)


def _funding_z(derivatives: list[Mapping[str, Any]]) -> float | None:
    rates = [float(row["rate"]) for row in derivatives if row.get("rate") is not None]
    return _zscore(rates)


def _basis(derivatives: list[Mapping[str, Any]]) -> float | None:
    for row in reversed(derivatives):
        mark, oracle = row.get("mark_price"), row.get("oracle_price")
        if mark is None or not oracle:
            continue
        return float(mark) / float(oracle) - 1
    return None


def _oi_change(derivatives: list[Mapping[str, Any]],
               lookback: int = OI_LOOKBACK) -> float | None:
    values = [float(row["open_interest"]) for row in derivatives
              if row.get("open_interest") is not None]
    if len(values) < 2:
        return None
    base = values[-min(len(values), lookback + 1)]
    if not base:
        return None
    return values[-1] / base - 1


def _spread(orderbook: list[Mapping[str, Any]]) -> float | None:
    for row in reversed(orderbook):
        bid, ask = row.get("bid", row.get("bid_price")), row.get("ask", row.get("ask_price"))
        if bid is None or ask is None:
            continue
        mid = (float(bid) + float(ask)) / 2
        if mid > 0:
            return (float(ask) - float(bid)) / mid
    return None


def _atm_iv(options: list[Mapping[str, Any]], spot: float) -> float | None:
    """Implied vol of the strike nearest spot at the latest option print."""
    stamped = [row for row in options if row.get("ts") is not None]
    if not stamped:
        return None
    latest = max(int(row["ts"]) for row in stamped)
    rows = [row for row in stamped
            if int(row["ts"]) == latest and (row.get("iv", row.get("implied_vol")) is not None)]
    if not rows:
        return None
    strikes = [row for row in rows if row.get("strike") is not None]
    row = (min(strikes, key=lambda r: abs(float(r["strike"]) - spot))
           if spot and strikes else rows[-1])
    return float(row.get("iv", row.get("implied_vol")))


def _returns_by_ts(bars: Iterable[Mapping[str, Any]]) -> dict[int, float]:
    out: dict[int, float] = {}
    prev: float | None = None
    for bar in bars:
        close = float(bar["close"])
        ts = bar.get("ts")
        if prev and ts is not None:
            out[int(ts)] = close / prev - 1
        prev = close
    return out


def _corr(a: dict[int, float], b: dict[int, float],
          minimum: int = MIN_CORR_RETURNS) -> float | None:
    common = sorted(set(a) & set(b))
    if len(common) < minimum:
        return None
    xs = [a[ts] for ts in common]
    ys = [b[ts] for ts in common]
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    sxx = sum((x - mx) ** 2 for x in xs)
    syy = sum((y - my) ** 2 for y in ys)
    if sxx <= 0 or syy <= 0:
        return None
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / math.sqrt(sxx * syy)


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_") or "peer"


def _extra(values: dict[str, float | None], key: str, value: float | None) -> None:
    if value is not None and math.isfinite(value):
        values[key] = float(value)


def compute(bars: list[dict[str, Any]], *,
            derivatives: Iterable[Mapping[str, Any]] | None = None,
            orderbook: Iterable[Mapping[str, Any]] | None = None,
            options: Iterable[Mapping[str, Any]] | None = None,
            peers: Mapping[str, Iterable[Mapping[str, Any]]] | None = None,
            asof: int | None = None,
            ) -> dict[str, float]:
    """Features from oldest-to-newest bars; every one is known at the last close.

    `derivatives` are funding prints (rate, mark_price, oracle_price,
    open_interest), `orderbook` rows carry bid_price/ask_price, `options` rows
    carry strike/implied_vol, and `peers` maps a name to that peer's bars.
    """
    if len(bars) < 2:
        return {}
    cutoff = int(asof) if asof is not None else (
        int(bars[-1]["ts"]) if bars[-1].get("ts") is not None else 2 ** 62)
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

    funding = _upto(derivatives or (), cutoff)
    _extra(out, "funding_z", _funding_z(funding))
    _extra(out, "basis", _basis(funding))
    _extra(out, "oi_change", _oi_change(funding))
    _extra(out, "spread", _spread(_upto(orderbook or (), cutoff)))
    _extra(out, "iv", _atm_iv(_upto(options or (), cutoff), last))
    if peers:
        mine = _returns_by_ts(bars)
        for name, series in peers.items():
            theirs = _returns_by_ts(_upto(series, cutoff))
            _extra(out, f"corr_{_slug(name)}", _corr(mine, theirs))
    return out


def rows(symbol: str, timeframe: str, ts: int, values: dict[str, float]) -> list[dict[str, Any]]:
    return [
        {"symbol": symbol, "timeframe": timeframe, "ts": ts, "feature": key,
         "value": float(value), "version": VERSION}
        for key, value in values.items() if math.isfinite(float(value))
    ]
