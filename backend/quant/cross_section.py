"""Cross-sectional ranks over the latest point-in-time features.

One symbol's momentum is not comparable across assets; its rank in the live
universe is. Ranks are written back as ordinary features so the desk reads
them through the same as-of lookup as every other input.
"""

from __future__ import annotations

from collections import defaultdict
from math import isfinite
from pathlib import Path

from quant import store

METRICS = {
    "momentum_20": "xs_momentum_rank",
    "volatility_20": "xs_vol_rank",
    "funding_z": "xs_funding_rank",
}


def _rank(values: dict[str, float]) -> dict[str, float]:
    ordered = sorted(values.items(), key=lambda item: item[1])
    n = len(ordered)
    if n < 2:
        return {}
    ranks = {}
    start = 0
    for i, (_, value) in enumerate(ordered):
        if i and value != ordered[i - 1][1]:
            start = i
        ranks[value] = (start + i + 1) / (2 * n)
    return {symbol: ranks[value] for symbol, value in ordered}


def compute(path: Path | str | None = None) -> list[dict]:
    cohorts = defaultdict(dict)
    with store.connect(path) as con:
        for row in con.execute(
            """select f.symbol,f.timeframe,f.ts,f.feature,f.value from features f
               join (select timeframe,max(ts) as ts from features group by timeframe) x
                 on f.timeframe=x.timeframe and f.ts=x.ts
               where f.feature in ('momentum_20','volatility_20','funding_z')"""
        ):
            if row["value"] is not None and isfinite(row["value"]):
                key = (row["timeframe"], int(row["ts"]), row["feature"])
                cohorts[key][row["symbol"]] = row["value"]
    out = []
    # Never stamp a newer peer's observation onto an older symbol.
    for (timeframe, ts, metric), values in cohorts.items():
        for symbol, value in _rank(values).items():
            out.append({"symbol": symbol, "timeframe": timeframe, "ts": ts,
                        "feature": METRICS[metric], "value": value, "version": "xs-v2"})
    return out
