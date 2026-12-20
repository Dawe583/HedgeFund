"""Report phase-A gross factor bucket returns and membership turnover."""

import argparse
import csv
import hashlib
import io
import json
import sqlite3
from datetime import timedelta
from importlib.metadata import version
from pathlib import Path

import numpy as np
import pandas as pd
from sqlalchemy.exc import SQLAlchemyError

from trading.search import OOS_SPLIT


def summarize_quantiles(
    scores: pd.DataFrame, opens: pd.DataFrame, *, holding_days: int, quantiles: int,
) -> dict:
    from alphalens import performance

    if not 2 <= quantiles <= len(scores.columns) // 2 or not scores.columns.is_unique:
        raise ValueError("need at least two distinct assets per quantile")
    if holding_days < 1 or len(scores) < 2:
        raise ValueError("need at least two signal days and a positive holding period")
    # UTC is an offset, not a label: Etc/UTC and datetime.timezone.utc key the
    # same instants as "UTC", while a nonzero offset (Europe/Prague) does not
    if (not isinstance(scores.index, pd.DatetimeIndex) or scores.index.hasnans
            or scores.index[0].utcoffset() != timedelta(0)):
        raise ValueError("scores must cover a complete daily UTC grid")
    # The grids below are compared against a UTC index, and the same instant
    # under another zero-offset label is not an equal index: normalise first.
    scores = scores.tz_convert("UTC")
    if isinstance(opens.index, pd.DatetimeIndex) and opens.index.tz is not None:
        opens = opens.tz_convert("UTC")
    first, last = scores.index[0], scores.index[-1]
    exit_day = last + pd.Timedelta(days=holding_days + 1)
    if exit_day >= OOS_SPLIT:
        raise ValueError("all signal, entry and exit dates must be in phase-A")
    if first != first.normalize() or not scores.index.equals(pd.date_range(first, last, tz="UTC")):
        raise ValueError("scores must cover a complete daily UTC grid")
    if not opens.index.equals(pd.date_range(first, exit_day, tz="UTC")) or not opens.columns.equals(scores.columns):
        raise ValueError("opens must cover the complete daily grid through the last exit for the same assets")
    if not np.isfinite(scores.to_numpy(dtype=float)).all():
        raise ValueError("scores must be finite across every day and asset")
    prices = opens.to_numpy(dtype=float)
    if not np.isfinite(prices).all() or np.any(prices <= 0):
        raise ValueError("opens must be finite and positive")
    gross = prices[holding_days + 1:] / prices[1:1 + len(scores)] - 1
    if not np.isfinite(gross).all():
        raise ValueError("forward returns are not finite")

    labels = range(1, quantiles + 1)
    buckets = []
    for day, row in scores.iterrows():
        try:
            bucket = pd.qcut(row.astype(float), quantiles, labels=labels).astype(int)
        except ValueError as exc:
            raise ValueError(f"cannot form all factor buckets on {day.date()}") from exc
        if bucket.value_counts().reindex(labels, fill_value=0).min() < 2:
            raise ValueError(f"cannot form all factor buckets with at least two assets on {day.date()}")
        buckets.extend(bucket.tolist())
    period = f"{holding_days}D"
    data = pd.DataFrame(
        {period: gross.ravel(), "factor_quantile": buckets},
        index=pd.MultiIndex.from_product([scores.index, scores.columns], names=["date", "asset"]),
    )
    means, _ = performance.mean_return_by_quantile(data, by_date=True, demeaned=False)
    by_day = means[period].unstack("factor_quantile")
    return {
        "alphalens_version": version("alphalens-reloaded"),
        "symbols": scores.columns.tolist(),
        "signal_days": len(scores),
        "first_signal_day": first.date().isoformat(),
        "last_signal_day": last.date().isoformat(),
        "last_exit_day": exit_day.date().isoformat(),
        "holding_days": holding_days,
        "quantiles": {
            q: {
                "mean_gross_return": float(by_day[q].mean()),
                "mean_daily_membership_turnover": float(
                    performance.quantile_turnover(data["factor_quantile"], q).iloc[1:].mean()
                ),
            }
            for q in labels
        },
        "mean_top_minus_bottom_gross_return": float((by_day[quantiles] - by_day[1]).mean()),
    }


def main(argv: list[str] | None = None) -> None:
    from trading.allocation_bench import TIMEFRAME, VENUE, load_spot_tape

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path, help="read-only SQLite research database")
    parser.add_argument("--scores", required=True, type=Path, help="CSV: signal_day followed by USDT spot symbols")
    parser.add_argument("--holding-days", type=int, default=1)
    parser.add_argument("--quantiles", type=int, default=2)
    args = parser.parse_args(argv)
    try:
        raw = args.scores.read_bytes()
        header = next(csv.reader(io.StringIO(raw.decode("utf-8-sig"))), [])
        if not header or header[0] != "signal_day" or len(header) != len(set(header)):
            raise ValueError("scores CSV needs a signal_day column followed by unique symbols")
        scores = pd.read_csv(io.BytesIO(raw), index_col="signal_day")
        scores.index = pd.to_datetime(scores.index, format="%Y-%m-%d", utc=True)
        if scores.empty or args.holding_days < 1:
            raise ValueError("declare a nonempty signal window and positive holding period")
        end = scores.index[-1] + pd.Timedelta(days=args.holding_days + 1)
        opens, _ = load_spot_tape(args.db, scores.columns.tolist(), str(scores.index[0]), str(end))
        report = summarize_quantiles(scores, opens, holding_days=args.holding_days, quantiles=args.quantiles)
        report.update(
            venue=VENUE, timeframe=TIMEFRAME, scores_sha256=hashlib.sha256(raw).hexdigest(),
            opens_sha256=hashlib.sha256(opens.to_csv(float_format="%.17g").encode()).hexdigest(),
        )
        print(json.dumps(report, allow_nan=False, indent=2))
    except (ValueError, KeyError, OSError, OverflowError, sqlite3.Error, csv.Error, SQLAlchemyError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
