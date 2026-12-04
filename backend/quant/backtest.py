"""Walk-forward backtest over stored bars, with costs, slippage and funding.

Each fold fits a one-feature least-squares model on its train window and trades
the next, non-overlapping window; the fitted line predicts the next bar's
return, so a position taken at a close earns the following bar. Nothing in a
fold sees a bar after its test window's end — the walk is the only thing that
carries state between folds.

Runs are persisted in `quant_backtest_runs`, a table this module owns. It reads
bars and funding and writes only that table: no order path, no paper book.
"""

from __future__ import annotations

import bisect
import datetime as dt
import json
from contextlib import closing
from typing import Any

from quant import dataset, store

VERSION = "quant-backtest-v1"

DEFAULT_TRAIN = 200
DEFAULT_TEST = 50
DEFAULT_LOOKBACK = 5
DEFAULT_FEE_BPS = 2.0
DEFAULT_SLIPPAGE_BPS = 1.0
MIN_TRAIN = 20
MIN_TEST = 5

BARS_PER_YEAR = {"1m": 525_600, "5m": 105_120, "15m": 35_040, "1h": 8_760, "1d": 365}

SCHEMA = """
create table if not exists quant_backtest_runs (
  id integer primary key autoincrement, created_at text not null,
  symbol text not null, timeframe text not null, spec text not null,
  metrics text not null, folds text not null, first_ts integer, last_ts integer,
  bars integer not null, version text not null
);
create index if not exists quant_backtest_runs_lookup
  on quant_backtest_runs(symbol, timeframe, id desc);
"""


def _now() -> str:
    return dt.datetime.now(dt.UTC).isoformat()


def _connect(path: Any = None):
    con = store.connect(path)
    con.executescript(SCHEMA)
    return con


def _ret(bars: list[dict[str, Any]], i: int) -> float:
    prev, cur = float(bars[i]["close"]), float(bars[i + 1]["close"])
    return cur / prev - 1 if prev else 0.0


def _momentum(bars: list[dict[str, Any]], i: int, lookback: int) -> float:
    base = float(bars[i - lookback]["close"])
    return float(bars[i]["close"]) / base - 1 if base else 0.0


def _ols(xs: list[float], ys: list[float]) -> tuple[float, float]:
    n = len(xs)
    if n < 3:
        return 0.0, 0.0
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx <= 0:
        return 0.0, 0.0
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx
    return slope, my - slope * mx


def _funding_at(stamps: list[int], rates: list[float], ts: int) -> float:
    """The last funding print at or before the bar's close; 0 when none exists."""
    index = bisect.bisect_right(stamps, ts) - 1
    return rates[index] if index >= 0 else 0.0


def _compound(nets: list[float]) -> float:
    equity = 1.0
    for net in nets:
        equity *= 1 + net
    return equity - 1


def _fold(bars: list[dict[str, Any]], start: int, train: int, test: int,
          lookback: int, cost_rate: float, funding_stamps: list[int],
          funding_rates: list[float]) -> tuple[dict[str, Any], list[float]]:
    train_end, test_end = start + train, start + train + test
    xs = [_momentum(bars, i, lookback) for i in range(start + lookback, train_end - 1)]
    ys = [_ret(bars, i) for i in range(start + lookback, train_end - 1)]
    slope, intercept = _ols(xs, ys)

    prev, nets, trades, turnover, funding_bars = 0, [], 0, 0.0, 0
    for i in range(train_end, test_end - 1):
        prediction = intercept + slope * _momentum(bars, i, lookback)
        position = 1 if prediction > 0 else (-1 if prediction < 0 else 0)
        delta = abs(position - prev)
        rate = _funding_at(funding_stamps, funding_rates, int(bars[i]["ts"]))
        nets.append(position * _ret(bars, i) - delta * cost_rate - rate * position)
        trades += 1 if delta else 0
        turnover += delta
        funding_bars += 1 if rate and position else 0
        prev = position

    return {
        "train": [start, train_end], "test": [train_end, test_end],
        "slope": slope, "intercept": intercept, "return": _compound(nets),
        "trades": trades, "turnover": turnover, "funding_bars": funding_bars,
    }, nets


def _metrics(nets: list[float], folds: list[dict[str, Any]],
             bars_per_year: int) -> dict[str, Any]:
    mean = sum(nets) / len(nets)
    var = (sum((net - mean) ** 2 for net in nets) / (len(nets) - 1)
           if len(nets) > 1 else 0.0)
    sharpe = mean / var ** 0.5 * bars_per_year ** 0.5 if var > 0 else 0.0
    equity, peak, drawdown = 1.0, 1.0, 0.0
    for net in nets:
        equity *= 1 + net
        peak = max(peak, equity)
        if peak > 0:
            drawdown = max(drawdown, (peak - equity) / peak)
    return {
        "total_return": _compound(nets), "sharpe": sharpe, "max_drawdown": drawdown,
        "trades": sum(fold["trades"] for fold in folds),
        "turnover": sum(fold["turnover"] for fold in folds),
        "folds": len(folds), "funding_bars": sum(fold["funding_bars"] for fold in folds),
        "evaluated_bars": len(nets),
    }


def _funding_series(symbol: str, as_of: int | None, path: Any) -> tuple[list[int], list[float]]:
    _, rows = dataset.read_optional("funding", symbol, as_of=as_of, path=path)
    stamped = sorted((int(row["ts"]), float(row["rate"])) for row in rows
                     if row.get("rate") is not None)
    return [ts for ts, _ in stamped], [rate for _, rate in stamped]


def _decode(row: Any) -> dict[str, Any]:
    out = dict(row)
    out["spec"] = json.loads(out["spec"])
    out["metrics"] = json.loads(out["metrics"])
    out["folds"] = json.loads(out["folds"])
    return out


def _summary(row: Any) -> dict[str, Any]:
    out = dict(row)
    out["metrics"] = json.loads(out["metrics"])
    return out


def run(symbol: str, timeframe: str = "1d", *, train: int = DEFAULT_TRAIN,
        test: int = DEFAULT_TEST, fee_bps: float = DEFAULT_FEE_BPS,
        slippage_bps: float = DEFAULT_SLIPPAGE_BPS, lookback: int = DEFAULT_LOOKBACK,
        as_of: int | None = None, path: Any = None) -> dict[str, Any]:
    """Walk the stored bars in train/test windows and persist the run."""
    train, test, lookback = int(train), int(test), int(lookback)
    if train < MIN_TRAIN or test < MIN_TEST or lookback < 1:
        raise ValueError(f"train>={MIN_TRAIN}, test>={MIN_TEST}, lookback>=1")
    if fee_bps < 0 or slippage_bps < 0:
        raise ValueError("costs cannot be negative")

    bars = dataset.load_bars(symbol, timeframe, as_of=as_of, path=path)
    needed = train + test + 1
    if len(bars) < needed:
        raise ValueError(f"need {needed} bars, have {len(bars)}")

    cost_rate = (float(fee_bps) + float(slippage_bps)) / 10_000
    funding_stamps, funding_rates = _funding_series(symbol, as_of, path)
    folds, nets = [], []
    start = 0
    while start + train + test <= len(bars):
        fold, fold_nets = _fold(bars, start, train, test, lookback, cost_rate,
                                funding_stamps, funding_rates)
        folds.append(fold)
        nets.extend(fold_nets)
        start += test

    metrics = _metrics(nets, folds, BARS_PER_YEAR.get(timeframe, 365))
    spec = {"train": train, "test": test, "fee_bps": float(fee_bps),
            "slippage_bps": float(slippage_bps), "lookback": lookback, "as_of": as_of}
    created = _now()
    with closing(_connect(path)) as con, con:
        cursor = con.execute(
            "insert into quant_backtest_runs(created_at,symbol,timeframe,spec,metrics,"
            "folds,first_ts,last_ts,bars,version) values(?,?,?,?,?,?,?,?,?,?)",
            (created, symbol, timeframe, json.dumps(spec), json.dumps(metrics),
             json.dumps(folds), int(bars[0]["ts"]), int(bars[-1]["ts"]),
             len(bars), VERSION),
        )
        run_id = cursor.lastrowid
    return {
        "id": run_id, "created_at": created, "symbol": symbol, "timeframe": timeframe,
        "version": VERSION, "spec": spec, "metrics": metrics, "folds": folds,
        "first_ts": int(bars[0]["ts"]), "last_ts": int(bars[-1]["ts"]), "bars": len(bars),
    }


def get(run_id: int, *, path: Any = None) -> dict[str, Any] | None:
    with closing(_connect(path)) as con:
        row = con.execute("select * from quant_backtest_runs where id=?", (int(run_id),)).fetchone()
    return _decode(row) if row else None


def list_runs(*, symbol: str | None = None, limit: int = 50,
              path: Any = None) -> list[dict[str, Any]]:
    limit = max(1, min(int(limit), 200))
    with closing(_connect(path)) as con:
        if symbol:
            rows = con.execute(
                "select id,created_at,symbol,timeframe,metrics,first_ts,last_ts,bars,version "
                "from quant_backtest_runs where symbol=? order by id desc limit ?",
                (symbol, limit),
            ).fetchall()
        else:
            rows = con.execute(
                "select id,created_at,symbol,timeframe,metrics,first_ts,last_ts,bars,version "
                "from quant_backtest_runs order by id desc limit ?", (limit,),
            ).fetchall()
    return [_summary(row) for row in rows]


def latest(*, symbol: str | None = None, path: Any = None) -> dict[str, Any] | None:
    """The newest persisted run, whole, so the shadow can read its window."""
    with closing(_connect(path)) as con:
        if symbol:
            row = con.execute(
                "select * from quant_backtest_runs where symbol=? order by id desc limit 1",
                (symbol,),
            ).fetchone()
        else:
            row = con.execute(
                "select * from quant_backtest_runs order by id desc limit 1").fetchone()
    return _decode(row) if row else None
