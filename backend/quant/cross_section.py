"""Cross-sectional ranks over the latest point-in-time features.

One symbol's momentum is not comparable across assets; its rank in the live
universe is. Ranks are written back as ordinary features so the desk reads
them through the same as-of lookup as every other input.
"""

from __future__ import annotations

from collections import defaultdict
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
    return {symbol: (i + 0.5) / n for i, (symbol, _) in enumerate(ordered)}


def compute(path: Path | str | None = None) -> list[dict]:
    latest: dict[tuple[str, str], dict] = defaultdict(dict)
    with store.connect(path) as con:
        for row in con.execute(
            """select f.symbol,f.timeframe,f.ts,f.feature,f.value from features f
               join (select symbol,timeframe,max(ts) as ts from features group by symbol,timeframe) x
                 on f.symbol=x.symbol and f.timeframe=x.timeframe and f.ts=x.ts
               where f.feature in ('momentum_20','volatility_20','funding_z')"""
        ):
            key = (row["symbol"], row["timeframe"])
            latest[key].setdefault("ts", int(row["ts"]))
            latest[key].setdefault("values", {})[row["feature"]] = float(row["value"])
    out = []
    for timeframe in {key[1] for key in latest}:
        for metric, feature in METRICS.items():
            ranked = _rank({symbol: item["values"][metric] for (symbol, tf), item in latest.items()
                            if tf == timeframe and metric in item["values"]})
            for symbol, value in ranked.items():
                item = latest[(symbol, timeframe)]
                out.append({"symbol": symbol, "timeframe": timeframe, "ts": item["ts"],
                            "feature": feature, "value": value, "version": "xs-v1"})
    return out
