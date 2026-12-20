"""Cross-asset lead-lag research engine for Hyperliquid BTC/ETH/SOL perps.

This is deliberately distinct from the existing carry experiment: it uses no
funding-level carry signal, no spot/perp basis pair, no cointegration hedge,
and no target-asset momentum feature. A fixed ridge regression fitted only on
phase A predicts each asset's next 4h return from the other two assets'
current and previous returns. Python owns public I/O, alignment, statistics,
and reporting; the regression solve and shared-cash replay hot loop are Rust
when the native extension is installed. Paper research only.
"""

from __future__ import annotations

import hashlib
import math
import time
from dataclasses import dataclass
from datetime import timedelta
from io import BytesIO
from pathlib import Path

import httpx
import numpy as np
import pandas as pd

from trading.desk.hyperliquid import INFO_URL, closed_candles
from trading.validation import bootstrap_sharpe_ci, walk_forward_analysis

try:
    from hedgefund_native import leadlag_fit as _native_fit
    from hedgefund_native import leadlag_replay as _native_replay
except ModuleNotFoundError as exc:
    if exc.name != "hedgefund_native":
        raise
    _native_fit = None
    _native_replay = None

ASSETS = ("BTC", "ETH", "SOL")
BAR_HOURS = 4
HOUR_MS = 3_600_000
BARS_PER_YEAR = 6 * 365
FRED_DGS3MO = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=DGS3MO"


class LeadLagValidationError(ValueError):
    """A tape or accounting input failed closed; it is never repaired."""


@dataclass(frozen=True)
class LeadLagTapes:
    open: np.ndarray
    close: np.ndarray
    hourly_open: np.ndarray
    funding_rate: np.ndarray
    times: pd.DatetimeIndex


@dataclass(frozen=True)
class LeadLagReplayResult:
    times: pd.DatetimeIndex
    equity: pd.Series
    weights: pd.DataFrame
    funding: pd.Series
    costs: pd.Series
    turnover: float
    coefficients: np.ndarray


def _ms(at: pd.Timestamp) -> int:
    return int(at.timestamp() * 1000)


def fetch_hyperliquid_candles(coin: str, start: pd.Timestamp, end: pd.Timestamp) -> pd.DataFrame:
    """Closed Hyperliquid 1h candles, complete on the requested grid."""
    expected = pd.date_range(start, end, freq="1h", inclusive="left")
    rows = {}
    cursor = start
    while cursor < end:
        chunk_end = min(end, cursor + pd.Timedelta(days=30))
        for row in closed_candles(coin, "1h", _ms(cursor), _ms(chunk_end)):
            rows[row["open_time"]] = row
        cursor = chunk_end
    missing = [stamp for stamp in expected if stamp not in rows]
    if missing:
        raise LeadLagValidationError(f"missing {coin} candle at {missing[0]}")
    out = []
    for stamp in expected:
        row = rows[stamp]
        values = {key: float(row[key]) for key in ("open", "high", "low", "close", "volume")}
        if not all(math.isfinite(x) and x > 0 for x in values.values()):
            raise LeadLagValidationError(f"invalid {coin} candle at {stamp}")
        if values["high"] < max(values["open"], values["close"]) or values["low"] > min(values["open"], values["close"]):
            raise LeadLagValidationError(f"inverted {coin} candle at {stamp}")
        out.append(values)
    return pd.DataFrame(out, index=expected)


def fetch_hyperliquid_funding(coin: str, start: pd.Timestamp, end: pd.Timestamp) -> pd.Series:
    """Hourly funding by settlement hour; complete coverage or fail closed."""
    expected = pd.date_range(start, end, freq="1h", inclusive="left")
    rates: dict[pd.Timestamp, float] = {}
    cursor = _ms(start)
    end_ms = _ms(end)
    with httpx.Client(timeout=30) as client:
        while cursor < end_ms:
            response = None
            for attempt in range(4):
                response = client.post(INFO_URL, json={
                    "type": "fundingHistory", "coin": coin,
                    "startTime": cursor, "endTime": end_ms - 1,
                })
                if response.status_code != 429:
                    break
                time.sleep(2.0 * (attempt + 1))
            response.raise_for_status()
            payload = response.json()
            if not isinstance(payload, list):
                raise LeadLagValidationError(f"unexpected Hyperliquid funding response for {coin}")
            if not payload:
                break
            for row in payload:
                if row.get("coin") != coin:
                    raise LeadLagValidationError(f"unexpected Hyperliquid funding coin for {coin}")
                instant = int(row["time"])
                hour_ms = instant // HOUR_MS * HOUR_MS
                if instant - hour_ms > 60_000:
                    raise LeadLagValidationError(f"funding timestamp outside the settlement minute at {instant}")
                stamp = pd.Timestamp(hour_ms, unit="ms", tz="UTC")
                if stamp in rates:
                    raise LeadLagValidationError(f"duplicate funding settlement at {stamp}")
                rate = float(row["fundingRate"])
                if not math.isfinite(rate):
                    raise LeadLagValidationError(f"non-finite funding rate at {stamp}")
                rates[stamp] = rate
            last = max(int(row["time"]) for row in payload)
            next_cursor = last + 1
            if next_cursor <= cursor:
                raise LeadLagValidationError("Hyperliquid funding pagination did not advance")
            cursor = next_cursor
            if len(payload) < 500:
                break
    missing = [stamp for stamp in expected if stamp not in rates]
    if missing:
        raise LeadLagValidationError(f"missing {coin} funding at {missing[0]}")
    return pd.Series([rates[stamp] for stamp in expected], index=expected, dtype=float)


def _as_price_matrix(frames: dict[str, pd.DataFrame], column: str) -> np.ndarray:
    first = frames[ASSETS[0]]
    columns = []
    for asset in ASSETS:
        frame = frames[asset]
        if not frame.index.equals(first.index):
            raise LeadLagValidationError(f"{asset} tape is not on the BTC hourly grid")
        columns.append(frame[column].to_numpy(dtype=float))
    return np.ascontiguousarray(np.column_stack(columns))


def align_hourly_tapes(
    frames: dict[str, pd.DataFrame], funding: dict[str, pd.Series]
) -> tuple[np.ndarray, np.ndarray]:
    if set(frames) != set(ASSETS) or set(funding) != set(ASSETS):
        raise LeadLagValidationError("lead-lag tapes need exactly BTC, ETH and SOL")
    first = frames[ASSETS[0]]
    # UTC is an offset, not a label: Etc/UTC and datetime.timezone.utc key the
    # same instants as "UTC", while a nonzero offset (Europe/Prague) does not
    if (not isinstance(first.index, pd.DatetimeIndex) or first.index.empty or first.index.hasnans
            or first.index[0].utcoffset() != timedelta(0)
            or first.index[0] != first.index[0].floor("h")):
        raise LeadLagValidationError("lead-lag tapes need timezone-aware UTC hourly indexes")
    if (first.index.to_series().diff().dropna() != pd.Timedelta("1h")).any():
        raise LeadLagValidationError("lead-lag hourly tape is not consecutive")
    for asset in ASSETS:
        if not funding[asset].index.equals(first.index):
            raise LeadLagValidationError(f"{asset} funding is not on the shared hourly grid")
    hourly_open = _as_price_matrix(frames, "open")
    rates = np.ascontiguousarray(np.column_stack([funding[asset].to_numpy(dtype=float) for asset in ASSETS]))
    if not np.isfinite(hourly_open).all() or (hourly_open <= 0).any() or not np.isfinite(rates).all():
        raise LeadLagValidationError("lead-lag hourly prices or funding are invalid")
    return hourly_open, rates


def aggregate_four_hour(frames: dict[str, pd.DataFrame], funding: dict[str, pd.Series]) -> LeadLagTapes:
    """Aggregate validated hourly tapes into aligned UTC 4h bars."""
    hourly_open, rates = align_hourly_tapes(frames, funding)
    index = frames[ASSETS[0]].index
    if len(index) % BAR_HOURS or index[0] != index[0].floor(f"{BAR_HOURS}h"):
        raise LeadLagValidationError("lead-lag hourly tape needs complete UTC-aligned 4h groups")
    n = len(index) // BAR_HOURS
    opens = np.empty((n, 3))
    closes = np.empty((n, 3))
    for asset_pos, asset in enumerate(ASSETS):
        frame = frames[asset]
        for bar in range(n):
            rows = frame.iloc[bar * BAR_HOURS:(bar + 1) * BAR_HOURS]
            opens[bar, asset_pos] = rows.open.iloc[0]
            closes[bar, asset_pos] = rows.close.iloc[-1]
            if rows.high.max() < max(rows.open.iloc[0], rows.close.iloc[-1]) or rows.low.min() > min(rows.open.iloc[0], rows.close.iloc[-1]):
                raise LeadLagValidationError(f"inverted {asset} aggregate at {rows.index[0]}")
    times = pd.DatetimeIndex([index[bar * BAR_HOURS] for bar in range(n)])
    return LeadLagTapes(
        open=np.ascontiguousarray(opens),
        close=np.ascontiguousarray(closes),
        hourly_open=hourly_open,
        funding_rate=rates,
        times=times,
    )


def slice_tapes(tapes: LeadLagTapes, start_bar: int, end_bar: int) -> LeadLagTapes:
    if not 0 <= start_bar < end_bar <= len(tapes.times):
        raise LeadLagValidationError("invalid lead-lag bar slice")
    return LeadLagTapes(
        open=tapes.open[start_bar:end_bar].copy(),
        close=tapes.close[start_bar:end_bar].copy(),
        hourly_open=tapes.hourly_open[start_bar * BAR_HOURS:end_bar * BAR_HOURS].copy(),
        funding_rate=tapes.funding_rate[start_bar * BAR_HOURS:end_bar * BAR_HOURS].copy(),
        times=tapes.times[start_bar:end_bar],
    )


def _solve5(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Gaussian elimination matching the native five-by-five solver."""
    a = a.astype(float).copy()
    b = b.astype(float).copy()
    for col in range(5):
        pivot = col + int(np.argmax(np.abs(a[col:, col])))
        if not np.isfinite(a[pivot, col]) or abs(a[pivot, col]) < 1e-12:
            raise LeadLagValidationError(f"singular lead-lag normal equations at column {col}")
        if pivot != col:
            a[[pivot, col]] = a[[col, pivot]]
            b[[pivot, col]] = b[[col, pivot]]
        for row in range(col + 1, 5):
            factor = a[row, col] / a[col, col]
            a[row, col] = 0.0
            a[row, col + 1:] -= factor * a[col, col + 1:]
            b[row] -= factor * b[col]
    x = np.zeros(5)
    for row in range(4, -1, -1):
        x[row] = (b[row] - np.dot(a[row, row + 1:], x[row + 1:])) / a[row, row]
    if not np.isfinite(x).all():
        raise LeadLagValidationError("non-finite lead-lag regression coefficients")
    return x


def _others(target: int) -> tuple[int, int]:
    return ((1, 2), (0, 2), (0, 1))[target]


def _reference_fit(close: np.ndarray, ridge: float) -> np.ndarray:
    close = np.asarray(close, dtype=float)
    n, width = close.shape
    if width != 3 or n < 30:
        raise LeadLagValidationError("lead-lag fit needs at least thirty bars and three assets")
    if not np.isfinite(close).all() or (close <= 0).any():
        raise LeadLagValidationError("lead-lag closes must be positive and finite")
    ret = np.zeros_like(close)
    ret[1:] = close[1:] / close[:-1] - 1
    out = np.zeros((3, 5))
    samples = np.arange(2, n - 1)
    for target in range(3):
        others = _others(target)
        x_raw = np.column_stack([
            ret[samples, others[0]], ret[samples - 1, others[0]],
            ret[samples, others[1]], ret[samples - 1, others[1]],
        ])
        mean = x_raw.mean(axis=0)
        scale = x_raw.std(axis=0, ddof=0)
        if (scale < 1e-10).any() or not np.isfinite(scale).all():
            raise LeadLagValidationError("lead-lag training feature is degenerate")
        z = (x_raw - mean) / scale
        design = np.column_stack([np.ones(len(samples)), z])
        y = ret[samples + 1, target]
        normal = design.T @ design
        normal[1:, 1:] += ridge * np.eye(4)
        beta = _solve5(normal, design.T @ y)
        raw_beta = beta[1:] / scale
        out[target, 1:] = raw_beta
        out[target, 0] = beta[0] - np.dot(raw_beta, mean)
    return out


def fit_leadlag(close: np.ndarray, *, ridge: float = 1.0) -> np.ndarray:
    close = np.ascontiguousarray(close, dtype=float)
    if _native_fit is not None:
        return np.asarray(_native_fit(close, float(ridge)), dtype=float)
    return _reference_fit(close, float(ridge))


def fit_leadlag_pair(
    close: np.ndarray,
    pair: tuple[str, str] = ("BTC", "SOL"),
    *,
    ridge: float = 1.0,
) -> np.ndarray:
    """Fit the two-traded-market lead-lag specialization in the 3x5 layout.

    Only the two target rows are nonzero. Each target uses current and previous
    returns of the other member of the pair; the excluded asset is neither a
    target nor a predictor. Keeping the native 3x5 coefficient layout lets the
    Rust shared-cash replay remain the hot loop while the tiny one-time ridge
    solve stays in Python.
    """
    close = np.ascontiguousarray(close, dtype=float)
    if close.ndim != 2 or close.shape[1] != 3 or close.shape[0] < 30:
        raise LeadLagValidationError("lead-lag pair fit needs at least thirty bars and three assets")
    if len(pair) != 2 or pair[0] == pair[1] or any(asset not in ASSETS for asset in pair):
        raise LeadLagValidationError("lead-lag pair must name two distinct assets from BTC, ETH and SOL")
    if not np.isfinite(close).all() or (close <= 0).any():
        raise LeadLagValidationError("lead-lag closes must be positive and finite")
    ret = np.zeros_like(close)
    ret[1:] = close[1:] / close[:-1] - 1
    out = np.zeros((3, 5))
    samples = np.arange(2, len(close) - 1)
    pair_positions = tuple(ASSETS.index(asset) for asset in pair)
    for target in pair_positions:
        other = pair_positions[1] if target == pair_positions[0] else pair_positions[0]
        x_raw = np.column_stack([ret[samples, other], ret[samples - 1, other]])
        mean = x_raw.mean(axis=0)
        scale = x_raw.std(axis=0, ddof=0)
        if (scale < 1e-10).any() or not np.isfinite(scale).all():
            raise LeadLagValidationError("lead-lag pair training feature is degenerate")
        z = (x_raw - mean) / scale
        design = np.column_stack([np.ones(len(samples)), z])
        y = ret[samples + 1, target]
        normal = design.T @ design
        normal[1:, 1:] += ridge * np.eye(2)
        try:
            beta = np.linalg.solve(normal, design.T @ y)
        except np.linalg.LinAlgError as exc:
            raise LeadLagValidationError("singular lead-lag pair normal equations") from exc
        raw_beta = beta[1:] / scale
        other_slots = _others(target)
        slot = other_slots.index(other)
        out[target, 0] = beta[0] - np.dot(raw_beta, mean)
        out[target, 1 + slot * 2] = raw_beta[0]
        out[target, 2 + slot * 2] = raw_beta[1]
    if not np.isfinite(out).all():
        raise LeadLagValidationError("non-finite lead-lag pair regression coefficients")
    return out


def _reference_replay(
    open_: np.ndarray,
    close: np.ndarray,
    hourly_open: np.ndarray,
    funding_rate: np.ndarray,
    coefficients: np.ndarray,
    *,
    vol_window: int,
    max_asset_weight: float,
    max_gross_weight: float,
    fee_bps: float,
):
    n = len(close)
    ret = np.zeros_like(close)
    ret[1:] = close[1:] / close[:-1] - 1
    fee_rate = fee_bps / 10_000
    cash = 1.0
    units = np.zeros(3)
    equity = np.empty(n)
    weights = np.zeros((n, 3))
    funding_curve = np.empty(n)
    cost_curve = np.empty(n)
    funding_cum = cost_cum = turnover = 0.0
    for i in range(n):
        hour0 = i * BAR_HOURS
        payment = units * funding_rate[hour0] * hourly_open[hour0]
        cash -= payment.sum()
        funding_cum -= payment.sum()
        open_equity = cash + np.dot(units, open_[i])
        if not np.isfinite(open_equity) or open_equity <= 0:
            raise LeadLagValidationError(f"lead-lag open equity became non-positive at bar {i}")
        target = np.zeros(3)
        t = i - 1
        if i > 0 and t >= vol_window and t >= 2:
            for asset in range(3):
                others = _others(asset)
                prediction = coefficients[asset, 0]
                prediction += coefficients[asset, 1] * ret[t, others[0]]
                prediction += coefficients[asset, 2] * ret[t - 1, others[0]]
                prediction += coefficients[asset, 3] * ret[t, others[1]]
                prediction += coefficients[asset, 4] * ret[t - 1, others[1]]
                window = ret[t + 1 - vol_window:t + 1, asset]
                vol = window.std(ddof=0)
                if np.isfinite(prediction) and np.isfinite(vol) and vol > 1e-10:
                    target[asset] = np.clip(prediction / (2 * vol), -max_asset_weight, max_asset_weight)
            gross = np.abs(target).sum()
            if gross > max_gross_weight and gross > 0:
                target *= max_gross_weight / gross
        desired = target * open_equity / open_[i]
        delta = desired - units
        delta_notional = delta * open_[i]
        cost = np.abs(delta_notional) * fee_rate
        cash -= delta_notional.sum() + cost.sum()
        cost_cum += cost.sum()
        turnover += np.abs(delta_notional).sum()
        units = desired
        weights[i] = target
        for offset in range(1, BAR_HOURS):
            payment = units * funding_rate[hour0 + offset] * hourly_open[hour0 + offset]
            cash -= payment.sum()
            funding_cum -= payment.sum()
        close_equity = cash + np.dot(units, close[i])
        if i == n - 1:
            liquidation_notional = np.abs(units * close[i]).sum()
            liquidation_cost = liquidation_notional * fee_rate
            close_equity -= liquidation_cost
            cost_cum += liquidation_cost
            turnover += liquidation_notional
        if not np.isfinite(close_equity) or close_equity <= 0:
            raise LeadLagValidationError(f"lead-lag close equity became non-positive at bar {i}")
        equity[i] = close_equity
        funding_curve[i] = funding_cum
        cost_curve[i] = cost_cum
    return equity, weights, funding_curve, cost_curve, turnover


def replay_leadlag(
    tapes: LeadLagTapes,
    coefficients: np.ndarray,
    *,
    vol_window: int = 20,
    max_asset_weight: float = 0.25,
    max_gross_weight: float = 0.60,
    fee_bps: float = 24.5,
) -> LeadLagReplayResult:
    args = (
        np.ascontiguousarray(tapes.open, dtype=float),
        np.ascontiguousarray(tapes.close, dtype=float),
        np.ascontiguousarray(tapes.hourly_open, dtype=float),
        np.ascontiguousarray(tapes.funding_rate, dtype=float),
        np.ascontiguousarray(coefficients, dtype=float),
    )
    if _native_replay is not None:
        equity, weights, funding, costs, turnover = _native_replay(
            *args, int(vol_window), float(max_asset_weight), float(max_gross_weight), float(fee_bps),
        )
    else:
        equity, weights, funding, costs, turnover = _reference_replay(
            *args, vol_window=vol_window, max_asset_weight=max_asset_weight,
            max_gross_weight=max_gross_weight, fee_bps=fee_bps,
        )
    times = tapes.times + pd.Timedelta(hours=BAR_HOURS)
    return LeadLagReplayResult(
        times=pd.DatetimeIndex(times),
        equity=pd.Series(equity, index=times),
        weights=pd.DataFrame(weights, index=times, columns=ASSETS),
        funding=pd.Series(funding, index=times),
        costs=pd.Series(costs, index=times),
        turnover=float(turnover),
        coefficients=np.asarray(coefficients, dtype=float),
    )


def predictive_metrics(close: np.ndarray, coefficients: np.ndarray, *, vol_window: int = 20) -> dict:
    """Fixed-model forecast correlations by target, using only completed bars.

    The realized target is the same close-close next-bar return the regression
    was fitted on. Execution in the replay occurs at the next bar open, so these
    are signal-quality diagnostics, not executable PnL.
    """
    close = np.asarray(close, dtype=float)
    coefficients = np.asarray(coefficients, dtype=float)
    if close.ndim != 2 or close.shape[1] != 3 or coefficients.shape != (3, 5):
        raise LeadLagValidationError("invalid lead-lag predictive diagnostic shapes")
    ret = np.zeros_like(close)
    ret[1:] = close[1:] / close[:-1] - 1
    rows = {asset: [] for asset in range(3)}
    for i in range(max(3, vol_window + 1), len(close)):
        t = i - 1
        for asset in range(3):
            others = _others(asset)
            prediction = coefficients[asset, 0]
            prediction += coefficients[asset, 1] * ret[t, others[0]]
            prediction += coefficients[asset, 2] * ret[t - 1, others[0]]
            prediction += coefficients[asset, 3] * ret[t, others[1]]
            prediction += coefficients[asset, 4] * ret[t - 1, others[1]]
            rows[asset].append((prediction, ret[i, asset]))
    out = {}
    pooled_pred = []
    pooled_real = []
    for asset, name in enumerate(ASSETS):
        arr = np.asarray(rows[asset], dtype=float)
        pred, real = arr[:, 0], arr[:, 1]
        pooled_pred.extend(pred)
        pooled_real.extend(real)
        mse = float(np.mean((real - pred) ** 2))
        out[f"{name.lower()}_forecast_correlation"] = float(np.corrcoef(pred, real)[0, 1])
        out[f"{name.lower()}_forecast_mse"] = mse
        out[f"{name.lower()}_forecast_mean"] = float(pred.mean())
    pred = np.asarray(pooled_pred)
    real = np.asarray(pooled_real)
    out["pooled_forecast_correlation"] = float(np.corrcoef(pred, real)[0, 1])
    out["pooled_forecast_mse"] = float(np.mean((real - pred) ** 2))
    out["forecast_observations"] = int(len(pred))
    return out


def passive_long_benchmark(tapes: LeadLagTapes, *, gross_weight: float = 0.60, fee_bps: float = 24.5) -> pd.Series:
    """Equal-gross context benchmark: one third of gross target per asset, held."""
    n = len(tapes.close)
    cash = 1.0
    weight = gross_weight / 3
    fee_rate = fee_bps / 10_000
    units = weight / tapes.open[0]
    entry_notional = units * tapes.open[0]
    cash -= entry_notional.sum() * (1 + fee_rate)
    equity = np.empty(n)
    for i in range(n):
        start = i * BAR_HOURS
        end = (i + 1) * BAR_HOURS
        for hour in range(start, end):
            if i == 0 and hour == 0:
                continue
            cash -= (units * tapes.funding_rate[hour] * tapes.hourly_open[hour]).sum()
        value = cash + np.dot(units, tapes.close[i])
        if i == n - 1:
            value -= np.abs(units * tapes.close[i]).sum() * fee_rate
        equity[i] = value
    return pd.Series(equity, index=tapes.times + pd.Timedelta(hours=BAR_HOURS))


def period_returns(equity: pd.Series, rule: str) -> dict[str, float]:
    """Calendar-period close-to-close returns, including the first partial period."""
    if len(equity) < 2:
        return {}
    grouped = equity.resample(rule).last().dropna()
    out = {}
    opening = float(equity.iloc[0])
    for stamp, closing in grouped.items():
        if opening != 0:
            out[str(stamp.date())] = float(closing / opening - 1)
        opening = float(closing)
    return out


def cash_reference_return(cash_apr: pd.Series, start: pd.Timestamp, end: pd.Timestamp) -> float:
    """Time-weighted cash accrual with each day's rate lagged one calendar day."""
    rates = cash_apr.copy().dropna().sort_index()
    if rates.empty or not end > start:
        raise LeadLagValidationError("cash reference needs rates and an ordered window")
    index = pd.DatetimeIndex(rates.index)
    rates.index = index.tz_localize("UTC") if index.tz is None else index
    days = pd.date_range(start.normalize(), end.normalize(), freq="1D")
    inquiry = days - pd.Timedelta(days=1)
    lagged = rates.reindex(inquiry, method="ffill", tolerance=pd.Timedelta(days=7))
    if len(lagged) != len(days) or not np.isfinite(lagged).all():
        raise LeadLagValidationError("cash reference does not cover the replay window")
    total = 0.0
    for day, apr in zip(days, lagged.to_numpy(dtype=float), strict=True):
        segment_start = max(start, day)
        segment_end = min(end, day + pd.Timedelta(days=1))
        fraction = max((segment_end - segment_start).total_seconds() / 86_400, 0.0)
        total += apr / 100 / 365 * fraction
    return float(total)


def load_cash_rates(start: pd.Timestamp, end: pd.Timestamp, *, cache: Path | None = None) -> tuple[pd.Series, str]:
    url = f"{FRED_DGS3MO}&cosd={(start - pd.Timedelta(days=10)):%Y-%m-%d}&coed={end:%Y-%m-%d}"
    path = None
    if cache is not None:
        cache.mkdir(parents=True, exist_ok=True)
        path = cache / f"DGS3MO-{(start - pd.Timedelta(days=10)):%Y%m%d}-{end:%Y%m%d}.csv"
    if path is not None and path.exists():
        blob = path.read_bytes()
    else:
        blob = httpx.get(url, timeout=30, follow_redirects=True).raise_for_status().content
        if path is not None:
            path.write_bytes(blob)
    rows = pd.read_csv(BytesIO(blob), na_values=".")
    rows.columns = ["date", "apr"]
    series = pd.Series(pd.to_numeric(rows.apr, errors="coerce").to_numpy(), index=pd.to_datetime(rows.date)).dropna()
    return series, hashlib.sha256(blob).hexdigest()


def summarize_leadlag(result: LeadLagReplayResult, *, cash_apr: pd.Series | None = None, seed: int = 42) -> dict:
    first_time = result.times[0] - pd.Timedelta(hours=BAR_HOURS)
    equity = pd.concat([pd.Series([1.0], index=[first_time]), result.equity])
    if not np.isfinite(equity).all() or (equity <= 0).any():
        raise LeadLagValidationError("lead-lag replay equity must stay positive and finite")
    total = float(equity.iloc[-1] - 1)
    elapsed_years = max((equity.index[-1] - equity.index[0]).total_seconds() / (365.2425 * 86400), 1e-12)
    peaks = equity.cummax()
    returns = equity.pct_change(fill_method=None).dropna()
    stats = bootstrap_sharpe_ci(equity, bars_per_year=BARS_PER_YEAR, seed=seed, initial_capital=1.0)
    wf = walk_forward_analysis(equity, [], n_windows=5, bars_per_year=BARS_PER_YEAR, initial_capital=1.0)
    cash_return = 0.0
    if cash_apr is not None and not cash_apr.empty:
        cash_return = cash_reference_return(cash_apr, equity.index[0], equity.index[-1])
    active = result.weights.abs().max(axis=1) > 1e-12
    episodes = int((active & ~active.shift(fill_value=False)).sum())
    weight_changes = int((result.weights.diff().abs().max(axis=1).iloc[1:] > 1e-8).sum())
    return {
        "total_net_return": total,
        "annualized_geometric_return": float((1 + total) ** (1 / elapsed_years) - 1) if total > -1 else -1.0,
        "observed_year_fraction": elapsed_years,
        "cash_reference_return": cash_return,
        "excess_over_cash_reference": total - cash_return,
        "max_drawdown": float((equity / peaks - 1).min()),
        "longest_drawdown_bars": int((equity < peaks).groupby((equity >= peaks).cumsum()).sum().max()),
        "funding_return": float(result.funding.iloc[-1]),
        "cost_return": float(result.costs.iloc[-1]),
        "trading_pnl_return": float(result.equity.iloc[-1] - 1 + result.costs.iloc[-1] - result.funding.iloc[-1]),
        "turnover": float(result.turnover),
        "active_bars": int(active.sum()),
        "position_episodes": episodes,
        "position_changes": weight_changes,
        "max_gross_weight": float(result.weights.abs().sum(axis=1).max()),
        "mean_gross_weight": float(result.weights.abs().sum(axis=1).mean()),
        "mean_net_weight": float(result.weights.sum(axis=1).mean()),
        "weekly_returns": period_returns(equity, "W"),
        "monthly_returns": period_returns(equity, "ME"),
        "observed_sharpe": stats.get("observed_sharpe"),
        "sharpe_ci_lower": stats.get("ci_lower"),
        "walk_forward_profitable": wf.get("profitable_windows"),
        "walk_forward_total": wf.get("n_windows") or len(wf.get("windows", [])),
        "return_skewness": float(returns.skew()) if len(returns) > 2 else None,
        "return_kurtosis": float(returns.kurtosis()) if len(returns) > 3 else None,
        "lag1_autocorrelation": float(returns.autocorr(1)) if len(returns) > 2 else None,
    }


def source_digest(*frames: pd.DataFrame | pd.Series) -> str:
    digest = hashlib.sha256()
    for frame in frames:
        digest.update(pd.util.hash_pandas_object(frame, index=True).to_numpy().tobytes())
    return digest.hexdigest()


def json_ready(value):
    if isinstance(value, dict):
        return {str(k): json_ready(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_ready(v) for v in value]
    if isinstance(value, np.ndarray):
        return json_ready(value.tolist())
    if isinstance(value, np.integer):
        return int(value)
    if isinstance(value, np.floating):
        return None if not math.isfinite(value) else float(value)
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value
