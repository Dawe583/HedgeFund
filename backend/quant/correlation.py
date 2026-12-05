"""Pairwise return correlation over the live quant universe.

A correlation matrix is descriptive market structure, not a signal. It is
computed only from stored bars on a common timestamp grid; no filler prices.
"""

from __future__ import annotations

import math
from pathlib import Path

from quant import store


def matrix(timeframe: str = "1h", window: int = 168, limit: int = 20,
           path: Path | str | None = None) -> dict:
    with store.connect(path) as con:
        symbols = [row["symbol"] for row in con.execute(
            """select symbol,count(*) as n from bars where timeframe=?
               group by symbol having n >= 20 order by n desc limit ?""",
            (timeframe, max(2, limit)),
        )]
        series: dict[str, dict[int, float]] = {}
        for symbol in symbols:
            rows = con.execute(
                "select ts,close from bars where symbol=? and timeframe=? order by ts desc limit ?",
                (symbol, timeframe, max(20, window)),
            ).fetchall()
            series[symbol] = {int(row["ts"]): float(row["close"]) for row in reversed(rows)}
    common = sorted(set.intersection(*(set(values) for values in series.values()))) if series else []
    common = common[-max(20, window):]
    returns: dict[str, list[float]] = {}
    for symbol, values in series.items():
        closes = [values[ts] for ts in common if ts in values]
        returns[symbol] = [closes[i] / closes[i - 1] - 1 for i in range(1, len(closes))
                           if closes[i - 1] > 0]
    out = {}
    for a in symbols:
        out[a] = {}
        for b in symbols:
            xs, ys = returns[a], returns[b]
            n = min(len(xs), len(ys))
            if n < 2:
                continue
            x, y = xs[-n:], ys[-n:]
            mx, my = sum(x) / n, sum(y) / n
            cov = sum((x[i] - mx) * (y[i] - my) for i in range(n)) / n
            vx = sum((v - mx) ** 2 for v in x) / n
            vy = sum((v - my) ** 2 for v in y) / n
            if vx > 0 and vy > 0:
                out[a][b] = round(cov / math.sqrt(vx * vy), 4)
    return {"timeframe": timeframe, "window": len(common), "symbols": symbols, "matrix": out}
