"""Funding tape for historical backtests, separate from signal and fill prices."""

from typing import NamedTuple

import numpy as np
import pandas as pd

COLUMN = "_funding_events"
_HOUR_NS = 3_600_000_000_000
_JITTER_NS = 60_000_000_000


class BarSettlement(NamedTuple):
    offset_ns: int
    rate: float
    mark_price: float


# Absolute UTC nanoseconds, signed decimal rate, settlement mark.
Settlement = tuple[int, float, float]


def attach_funding(df: pd.DataFrame, tape: pd.DataFrame, interval_ns: int) -> pd.DataFrame:
    """Attach every event at the first observed close at or after settlement.

    Offsets preserve exact times through slicing and let synthetic bars move
    events with their source bar. Events during a candle gap still settle;
    coverage validation, not a join, decides whether that tape can certify.
    """
    if df.empty or tape.empty:
        return df
    opens = df.index.as_unit("ns").asi8
    closes = opens + interval_ns
    times = tape.index.as_unit("ns").asi8
    first, last = np.searchsorted(times, (opens[0], closes[-1]), side="right")
    if first == last:
        return df
    times = times[first:last]
    values = tape[["rate", "mark_price"]].to_numpy(dtype=float)[first:last]
    if not np.isfinite(values).all() or (values[:, 1] <= 0).any() or (np.diff(times) <= 0).any():
        raise ValueError("funding settlements need unique increasing times, finite rates and positive marks")
    buckets = [()] * len(df)
    active = -1
    batch = []
    for bar, ts, (rate, mark) in zip(np.searchsorted(closes, times), times, values, strict=True):
        if bar != active:
            if batch:
                buckets[active] = tuple(batch)
            active = bar
            batch = []
        batch.append(BarSettlement(int(ts - opens[bar]), float(rate), float(mark)))
    buckets[active] = tuple(batch)
    return df.assign(**{COLUMN: buckets})


def funding_schedule(df: pd.DataFrame) -> list[Settlement]:
    if COLUMN not in df:
        return []
    opens = df.index.as_unit("ns").asi8
    return [(int(open_ns) + event.offset_ns, event.rate, event.mark_price)
            for open_ns, events in zip(opens, df[COLUMN], strict=True) for event in events]


def funding_coverage_issue(df: pd.DataFrame, events: list[Settlement], interval_ns: int) -> str | None:
    """Certify only a contiguous tape with a supported, uniform cadence.

    Binance can change interval; without an independently dated schedule a
    gap and a historical regime change cannot safely be told apart. Permit
    minor timestamp jitter, but do not round the timestamps used in P&L.
    """
    instrument_type = str(df.attrs.get("instrument_type") or "")
    if not (instrument_type == "perp" or instrument_type.endswith("_perp")) or df.empty:
        return None
    if len(events) < 2:
        return "missing settlement history or insufficient events to establish cadence"
    opens = df.index.as_unit("ns").asi8
    if (np.diff(opens) != interval_ns).any():
        return "candle gaps prevent certification of funding exposure"
    first, last = int(opens[0]), int(opens[-1]) + interval_ns
    instants = np.fromiter((event[0] for event in events), dtype=np.int64, count=len(events))
    gaps = np.diff(instants)
    # Median is robust to isolated missing rows. The resulting cadence has
    # to agree with *every* observed gap and both boundaries of the window.
    median_gap = float(np.median(gaps))
    cadence = min((1, 2, 4, 8), key=lambda h: abs(h * _HOUR_NS - median_gap)) * _HOUR_NS
    if (np.abs(gaps - cadence) > _JITTER_NS).any():
        return "settlement gap or unverified change of funding cadence"
    if instants[0] - first > cadence + _JITTER_NS or last - instants[-1] > cadence + _JITTER_NS:
        return "settlement history does not cover the full evaluation window"
    return None
