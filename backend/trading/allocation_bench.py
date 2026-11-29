"""Research-only walk-forward comparison of long-only spot allocation rules."""

import argparse
import hashlib
import json
import sqlite3
from importlib.metadata import version
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.optimize import brentq
from skfolio.moments import LedoitWolf
from skfolio.optimization import MeanRisk
from skfolio.prior import EmpiricalPrior
from sqlalchemy import create_engine, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from trading.models import Candle
from trading.search import OOS_SPLIT

VENUE = "binance"
TIMEFRAME = "1d"


def _daily_index(start, end) -> pd.DatetimeIndex:
    start, end = pd.to_datetime([start, end], utc=True)
    if pd.isna(start) or pd.isna(end) or start != start.normalize() or end != end.normalize():
        raise ValueError("window boundaries must be midnight UTC")
    if not start < end < OOS_SPLIT:
        raise ValueError("allocation uses phase-A dates only: start < end < the phase-B split")
    return pd.date_range(start, end, freq="D")


def load_spot_tape(db: Path, symbols: list[str], start: str, end: str) -> tuple[pd.DataFrame, pd.DataFrame]:
    index = _daily_index(start, end)
    if len(symbols) < 2 or len(set(symbols)) != len(symbols) or any(not s.endswith("USDT") for s in symbols):
        raise ValueError("provide at least two distinct USDT symbols")
    uri = db.resolve().as_uri() + "?mode=ro"
    engine = create_engine("sqlite://", creator=lambda: sqlite3.connect(uri, uri=True))
    opens, quote_volume = {}, {}
    try:
        with Session(engine) as session:
            for symbol in symbols:
                rows = session.execute(
                    select(Candle.open_time, Candle.open, Candle.close, Candle.volume, Candle.instrument_type)
                    .where(
                        Candle.symbol == symbol, Candle.venue == VENUE, Candle.timeframe == TIMEFRAME,
                        Candle.open_time >= index[0].to_pydatetime(),
                        Candle.open_time <= index[-1].to_pydatetime(),
                    )
                    .order_by(Candle.open_time)
                ).all()
                if not pd.to_datetime([row.open_time for row in rows], utc=True).equals(index):
                    raise ValueError(f"{symbol} does not cover the complete requested daily grid")
                if any(row.instrument_type != "spot" for row in rows):
                    raise ValueError(f"{symbol} has non-spot or unlabelled Binance rows")
                values = np.array([(row.open, row.close, row.volume) for row in rows], dtype=float)
                if not np.isfinite(values).all() or (values[:, :2] <= 0).any() or (values[:, 2] < 0).any():
                    raise ValueError(f"{symbol} has invalid spot prices or base volume")
                opens[symbol] = values[:, 0]
                quote_volume[symbol] = values[:, 1] * values[:, 2]
    finally:
        engine.dispose()
    return pd.DataFrame(opens, index=index), pd.DataFrame(quote_volume, index=index)


def _target_weights(train: pd.DataFrame, cap: float) -> dict[str, np.ndarray]:
    vol = train.std().to_numpy()
    if not np.isfinite(vol).all() or np.any(vol <= 0):
        raise ValueError("every asset needs nonzero finite training volatility")
    inv_vol = vol.min() / vol
    scale = brentq(lambda scale: np.minimum(inv_vol * scale, cap).sum() - 1, 0, cap / inv_vol.min())
    model = MeanRisk(prior_estimator=EmpiricalPrior(covariance_estimator=LedoitWolf()), max_weights=cap)
    model.fit(train)
    weights = np.asarray(model.weights_, dtype=float)
    if not np.isfinite(weights).all() or not np.isclose(weights.sum(), 1.0, rtol=0, atol=1e-7) or (
        weights.min() < -1e-7 or weights.max() > cap + 1e-7
    ):
        raise ValueError("skfolio did not produce feasible long-only capped weights")
    weights = np.maximum(weights, 0.0)
    return {
        "equal_weight": np.full(len(vol), 1 / len(vol)),
        "inverse_vol": np.minimum(inv_vol * scale, cap),
        "skfolio_min_variance": weights / weights.sum(),
    }


def _rebalance(
    marked: np.ndarray, cash: float, weights: np.ndarray, cost: float, limits: np.ndarray,
) -> tuple[np.ndarray, float, float, float]:
    # Fund all purchases and costs from the same book, including initial entry.
    nav = float(marked.sum()) + cash
    marked_weights = marked / nav
    post_fraction = brentq(lambda v: v + cost * np.abs(weights * v - marked_weights).sum() - 1, 0, 1)
    target = weights * post_fraction * nav
    desired = target - marked
    active = desired != 0
    scale = 1.0
    if active.any():
        scale = float((np.minimum(limits[active], np.abs(desired[active])) / np.abs(desired[active])).min())
    trades = scale * desired
    traded = float(np.abs(trades).sum())
    invested = (1 - scale) * marked + scale * target
    remaining_cash = max(0.0, nav - float(invested.sum()) - traded * cost)
    return invested, remaining_cash, traded, scale


def compare_allocations(
    opens: pd.DataFrame, quote_volume: pd.DataFrame, *, train_bars: int, rebalance_bars: int,
    max_weight: float, cost_bps: float, initial_cash: float, max_participation: float,
) -> dict:
    """Use only opens strictly before a decision; model fills at that day's open."""
    index = opens.index
    if not isinstance(index, pd.DatetimeIndex) or index.empty or not index.equals(_daily_index(index[0], index[-1])):
        raise ValueError("comparison needs an ordered and complete UTC daily grid")
    width = opens.shape[1]
    if width < 2 or not opens.columns.is_unique or not 1 / width < max_weight <= 1:
        raise ValueError("need unique assets and a feasible max weight above the equal weight")
    start = train_bars + 1
    if train_bars < max(20, width + 1) or rebalance_bars < 1 or len(index) - start - 1 < max(2, rebalance_bars):
        raise ValueError("need sufficient training and at least two evaluation returns and one full rebalance period")
    if not 0 <= cost_bps < 10_000:
        raise ValueError("cost bps must be nonnegative and below 10,000")
    if not np.isfinite(initial_cash) or initial_cash <= 0 or not 0 < max_participation <= 1:
        raise ValueError("starting cash must be finite and positive; max participation must be in (0, 1]")
    if not quote_volume.index.equals(index) or not quote_volume.columns.equals(opens.columns):
        raise ValueError("quote volume must match all open dates and symbols in order")
    prices = opens.to_numpy(dtype=float)
    volumes = quote_volume.to_numpy(dtype=float)
    if not np.isfinite(prices).all() or np.any(prices <= 0):
        raise ValueError("daily opens must be finite and positive")
    if not np.isfinite(volumes).all() or (volumes < 0).any():
        raise ValueError("daily quote-volume proxies must be finite and nonnegative")
    returns = opens.pct_change(fill_method=None)
    cost = cost_bps / 10_000
    model_names = ("equal_weight", "inverse_vol", "skfolio_min_variance")
    units = {name: np.zeros(width) for name in model_names}
    cash = dict.fromkeys(model_names, initial_cash)
    navs = {name: [initial_cash] for name in model_names}
    rebalances = {name: [] for name in model_names}

    for i in range(start, len(index) - 1):
        targets = (
            _target_weights(returns.iloc[i - train_bars:i], max_weight)
            if (i - start) % rebalance_bars == 0 else {}
        )
        for name in model_names:
            if name in targets:
                marked = units[name] * prices[i]
                nav = navs[name][-1]
                invested, cash[name], traded, scale = _rebalance(
                    marked, cash[name], targets[name], cost, max_participation * volumes[i - 1],
                )
                units[name] = invested / prices[i]
                rebalances[name].append({
                    "fill_open_utc": index[i].isoformat(),
                    "train_last_open_utc": index[i - 1].isoformat(),
                    "target_weights": dict(zip(opens.columns, targets[name].tolist(), strict=True)),
                    "units": dict(zip(opens.columns, units[name].tolist(), strict=True)),
                    "cash_usdt": cash[name],
                    "post_cost_nav_usdt": float(invested.sum()) + cash[name],
                    "turnover": traded / nav,
                    "cost_usdt": traded * cost,
                    "trade_scale": scale,
                })
            nav = float((units[name] * prices[i + 1]).sum()) + cash[name]
            if not np.isfinite(nav) or nav <= 0:
                raise ValueError("book NAV must remain finite and positive")
            navs[name].append(nav)

    models = {}
    for name, nav in navs.items():
        valuation = np.array(nav)
        daily = valuation[1:] / valuation[:-1] - 1
        # Also measure drawdowns immediately after fees rather than hiding them between opens.
        marks = valuation.copy()
        for step, item in enumerate(rebalances[name]):
            j = step * rebalance_bars
            marks[j] = item["post_cost_nav_usdt"]
        peak = np.maximum.accumulate(valuation)
        models[name] = {
            "net_return": nav[-1] / initial_cash - 1,
            "annualized_volatility": float(daily.std(ddof=1) * np.sqrt(365)),
            "max_drawdown": float((1 - marks / peak).max()),
            "pre_trade_nav_usdt": dict(zip(index[start:].map(lambda t: t.isoformat()), nav, strict=True)),
            "rebalances": rebalances[name],
        }
    return {
        "methodology": "spot-allocation-walk-forward-v1",
        "skfolio_version": version("skfolio"),
        "symbols": opens.columns.tolist(),
        "opens_sha256": hashlib.sha256(prices.astype("<f8").tobytes()).hexdigest(),
        "quote_volume_proxy_sha256": hashlib.sha256(volumes.astype("<f8").tobytes()).hexdigest(),
        "first_training_open_utc": index[0].isoformat(),
        "first_fill_open_utc": index[start].isoformat(),
        "last_mark_open_utc": index[-1].isoformat(),
        "train_bars": train_bars,
        "rebalance_bars": rebalance_bars,
        "max_weight": max_weight,
        "cost_bps": cost_bps,
        "initial_cash_usdt": initial_cash,
        "max_participation": max_participation,
        "terminal_valuation": "mark-to-market without liquidation",
        "models": models,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True, help="path to a frozen research SQLite database")
    parser.add_argument("--symbols", required=True, help="comma-separated Binance spot symbols")
    parser.add_argument("--start", required=True, help="first training open (YYYY-MM-DD UTC)")
    parser.add_argument("--end", required=True, help="final mark open, inclusive (YYYY-MM-DD UTC)")
    parser.add_argument("--train-bars", required=True, type=int)
    parser.add_argument("--rebalance-bars", required=True, type=int)
    parser.add_argument("--max-weight", required=True, type=float)
    parser.add_argument("--cost-bps", required=True, type=float, help="one-way fee and slippage proxy per traded notional")
    parser.add_argument("--initial-cash", required=True, type=float, help="starting cash per model in USDT")
    parser.add_argument("--max-participation", required=True, type=float, help="fraction of prior-day quote-volume proxy (0, 1]")
    args = parser.parse_args(argv)
    try:
        symbols = [symbol.strip().upper() for symbol in args.symbols.split(",")]
        opens, quote_volume = load_spot_tape(args.db, symbols, args.start, args.end)
        report = compare_allocations(
            opens, quote_volume, train_bars=args.train_bars, rebalance_bars=args.rebalance_bars,
            max_weight=args.max_weight, cost_bps=args.cost_bps, initial_cash=args.initial_cash,
            max_participation=args.max_participation,
        )
        print(json.dumps({"venue": VENUE, "timeframe": TIMEFRAME, **report}, indent=2, allow_nan=False))
    except (ValueError, SQLAlchemyError) as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
