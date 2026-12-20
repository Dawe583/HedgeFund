"""Fourth engine research replay: Binance spot against Hyperliquid BTC perp.

The engine is the carry direction the L-family evidence supports, moved to the
venue combination the paper book can actually operate from the cloud: fully
paid Binance spot long, isolated Hyperliquid perp short. The hot accounting
loop is Rust (`hedgefund_native.carry_book_replay`); Python fetches, aligns,
and validates the tapes and computes the statistical report. Paper only —
nothing here routes an order or promotes a strategy.
"""

from __future__ import annotations

import hashlib
import json
import math
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from io import BytesIO
from pathlib import Path

import httpx
import numpy as np
import pandas as pd

from trading.desk.hyperliquid import INFO_URL, closed_candles
from trading.validation import bootstrap_sharpe_ci, walk_forward_analysis

try:
    from hedgefund_native import carry_book_replay as _native_carry_replay
except ModuleNotFoundError as exc:
    if exc.name != "hedgefund_native":
        raise
    _native_carry_replay = None

HOUR_MS = 3_600_000
HOURS_PER_YEAR = 24 * 365
BINANCE_SPOT = "https://data-api.binance.vision"
FRED_DGS3MO = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=DGS3MO"


class CarryValidationError(ValueError):
    """A tape or accounting input failed closed; it is never repaired."""


@dataclass(frozen=True)
class CarryReplayResult:
    times: pd.DatetimeIndex
    equity: pd.Series
    funding: pd.Series
    basis: pd.Series
    committed_capital: float
    entry_cost: float
    exit_cost: float
    worst_margin_headroom: float
    liquidation_index: int


def _ms(at: pd.Timestamp | datetime) -> int:
    return int(pd.Timestamp(at).timestamp() * 1000)


def fetch_binance_spot_candles(symbol: str, start: pd.Timestamp, end: pd.Timestamp, *, client=None) -> pd.DataFrame:
    """Closed public Binance spot 1h candles through the unblocked data mirror."""
    close_client = client is None
    client = client or httpx.Client(timeout=30, follow_redirects=True)
    rows: dict[int, list] = {}
    try:
        cursor = _ms(start)
        end_ms = _ms(end)
        while cursor < end_ms:
            chunk_end = min(end_ms, cursor + 1000 * HOUR_MS)
            payload = None
            errors = []
            for host in (BINANCE_SPOT, "https://api.binance.com"):
                try:
                    response = client.get(
                        host + "/api/v3/klines",
                        params={
                            "symbol": symbol,
                            "interval": "1h",
                            "startTime": cursor,
                            "endTime": chunk_end - 1,
                            "limit": 1000,
                        },
                    )
                    response.raise_for_status()
                    payload = response.json()
                    break
                except Exception as exc:  # noqa: BLE001 — report every host failure together
                    errors.append(f"{host}: {exc}")
            if not isinstance(payload, list):
                raise CarryValidationError("Binance spot candles unavailable: " + "; ".join(errors))
            for row in payload:
                opened = int(row[0])
                if opened % HOUR_MS or not cursor <= opened < chunk_end:
                    raise CarryValidationError(f"unexpected Binance candle identity at {opened}")
                rows[opened] = row
            cursor = chunk_end
    finally:
        if close_client:
            client.close()
    return _binance_frame(rows, start, end)


def _binance_frame(rows: dict[int, list], start: pd.Timestamp, end: pd.Timestamp) -> pd.DataFrame:
    expected = pd.date_range(start, end, freq="1h", inclusive="left")
    out = []
    for stamp in expected:
        row = rows.get(_ms(stamp))
        if row is None:
            raise CarryValidationError(f"missing Binance spot candle at {stamp}")
        values = {
            "open": float(row[1]),
            "high": float(row[2]),
            "low": float(row[3]),
            "close": float(row[4]),
            "volume": float(row[5]),
        }
        if not all(math.isfinite(x) and x > 0 for x in values.values()):
            raise CarryValidationError(f"invalid Binance spot candle at {stamp}")
        if values["high"] < max(values["open"], values["close"]) or values["low"] > min(values["open"], values["close"]):
            raise CarryValidationError(f"inverted Binance spot candle at {stamp}")
        out.append(values)
    return pd.DataFrame(out, index=expected)


def fetch_hyperliquid_candles(coin: str, start: pd.Timestamp, end: pd.Timestamp) -> pd.DataFrame:
    """Closed Hyperliquid 1h candles, fetched in bounded chunks."""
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
        raise CarryValidationError(f"missing Hyperliquid candle at {missing[0]}")
    out = []
    for stamp in expected:
        row = rows[stamp]
        values = {key: float(row[key]) for key in ("open", "high", "low", "close", "volume")}
        if not all(math.isfinite(x) and x > 0 for x in values.values()):
            raise CarryValidationError(f"invalid Hyperliquid candle at {stamp}")
        if values["high"] < max(values["open"], values["close"]) or values["low"] > min(values["open"], values["close"]):
            raise CarryValidationError(f"inverted Hyperliquid candle at {stamp}")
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
            payload = None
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
                raise CarryValidationError(f"unexpected Hyperliquid funding response for {coin}")
            if not payload:
                break
            for row in payload:
                if row.get("coin") != coin:
                    raise CarryValidationError(f"unexpected Hyperliquid funding coin for {coin}")
                instant = int(row["time"])
                hour_ms = instant // HOUR_MS * HOUR_MS
                if instant - hour_ms > 60_000:
                    raise CarryValidationError(f"funding timestamp outside the settlement minute at {instant}")
                stamp = pd.Timestamp(hour_ms, unit="ms", tz="UTC")
                if stamp in rates:
                    raise CarryValidationError(f"duplicate funding settlement at {stamp}")
                rate = float(row["fundingRate"])
                if not math.isfinite(rate):
                    raise CarryValidationError(f"non-finite funding rate at {stamp}")
                rates[stamp] = rate
            last = max(int(row["time"]) for row in payload)
            next_cursor = last + 1
            if next_cursor <= cursor:
                raise CarryValidationError("Hyperliquid funding pagination did not advance")
            cursor = next_cursor
            if len(payload) < 500:
                break
    missing = [stamp for stamp in expected if stamp not in rates]
    if missing:
        raise CarryValidationError(f"missing Hyperliquid funding at {missing[0]}")
    return pd.Series([rates[stamp] for stamp in expected], index=expected, dtype=float)


def align_carry_tapes(spot: pd.DataFrame, perp: pd.DataFrame, funding: pd.Series) -> tuple[pd.DataFrame, pd.DataFrame, pd.Series]:
    if not spot.index.equals(perp.index) or not spot.index.equals(funding.index):
        raise CarryValidationError("spot, perp and funding tapes are not on one hourly grid")
    # UTC is an offset, not a label: Etc/UTC and datetime.timezone.utc key the
    # same instants as "UTC", while a nonzero offset (Europe/Prague) does not
    if (not isinstance(spot.index, pd.DatetimeIndex) or spot.index.empty or spot.index.hasnans
            or spot.index[0].utcoffset() != timedelta(0)
            or spot.index[0] != spot.index[0].floor("h")):
        raise CarryValidationError("carry tapes need a timezone-aware UTC hourly index")
    if (spot.index.to_series().diff().dropna() != pd.Timedelta("1h")).any():
        raise CarryValidationError("carry tape grid is not consecutive hourly")
    return spot, perp, funding


def _reference_carry_replay(arrays, leverage, spot_fee_bps, perp_fee_bps, maintenance_margin_rate):
    """Pure-Python equivalence reference for the native kernel."""
    so, sc, po, ph, pc, fr, fm = arrays
    n = len(sc)
    entry_fee = so[0] * spot_fee_bps / 10_000 + po[0] * perp_fee_bps / 10_000
    exit_fee = sc[-1] * spot_fee_bps / 10_000 + pc[-1] * perp_fee_bps / 10_000
    initial_margin = po[0] / leverage
    committed = so[0] + initial_margin + entry_fee
    equity = np.empty(n)
    funding_curve = np.empty(n)
    basis_curve = np.empty(n)
    funding = 0.0
    worst = math.inf
    liquidation = -1
    for i in range(n):
        if i:
            funding += fr[i] * fm[i]
        adverse_margin = initial_margin + funding + (po[0] - ph[i])
        headroom = adverse_margin / (maintenance_margin_rate * ph[i]) if maintenance_margin_rate else math.inf
        worst = min(worst, headroom)
        if liquidation < 0 and headroom <= 1:
            liquidation = i
        basis = (sc[i] - so[0]) + (po[0] - pc[i])
        exit_cost = exit_fee if i == n - 1 else 0.0
        equity[i] = committed + basis + funding - entry_fee - exit_cost
        funding_curve[i] = funding
        basis_curve[i] = basis
    return equity, funding_curve, basis_curve, worst, liquidation, committed, entry_fee, exit_fee


def replay_carry(
    spot: pd.DataFrame,
    perp: pd.DataFrame,
    funding: pd.Series,
    *,
    leverage: float,
    spot_fee_bps: float,
    perp_fee_bps: float,
    maintenance_margin_rate: float = 0.05,
) -> CarryReplayResult:
    """Replay one fixed-quantity pair. The margin model is deliberately marked
    as an estimate: isolated margin, adverse intrabar high, no tiered venue
    schedule, no legging or latency."""
    spot, perp, funding = align_carry_tapes(spot, perp, funding)
    arrays = tuple(
        np.ascontiguousarray(frame[column].to_numpy(dtype=float))
        for frame, column in (
            (spot, "open"), (spot, "close"), (perp, "open"), (perp, "high"), (perp, "close"),
        )
    ) + (
        np.ascontiguousarray(funding.to_numpy(dtype=float)),
        np.ascontiguousarray(perp["open"].to_numpy(dtype=float)),
    )
    if _native_carry_replay is not None:
        equity, funding_curve, basis_curve, worst, liquidation = _native_carry_replay(
            *arrays, float(leverage), float(spot_fee_bps), float(perp_fee_bps), float(maintenance_margin_rate),
        )
        entry_fee = arrays[0][0] * spot_fee_bps / 10_000 + arrays[2][0] * perp_fee_bps / 10_000
        exit_fee = arrays[1][-1] * spot_fee_bps / 10_000 + arrays[4][-1] * perp_fee_bps / 10_000
        committed = arrays[0][0] + arrays[2][0] / leverage + entry_fee
    else:
        equity, funding_curve, basis_curve, worst, liquidation, committed, entry_fee, exit_fee = _reference_carry_replay(
            arrays, leverage, spot_fee_bps, perp_fee_bps, maintenance_margin_rate,
        )
    times = spot.index + pd.Timedelta("1h")
    return CarryReplayResult(
        times=pd.DatetimeIndex(times),
        equity=pd.Series(equity, index=times),
        funding=pd.Series(funding_curve, index=times),
        basis=pd.Series(basis_curve, index=times),
        committed_capital=float(committed),
        entry_cost=float(entry_fee),
        exit_cost=float(exit_fee),
        worst_margin_headroom=float(worst),
        liquidation_index=int(liquidation),
    )


def equity_with_entry(result: CarryReplayResult) -> pd.Series:
    first = pd.Series([result.committed_capital], index=[result.times[0] - pd.Timedelta("1h")])
    return pd.concat([first, result.equity])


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
    """Time-weighted cash accrual with each day's rate lagged one calendar day.

    Rates are annual percentages. Weekends and holidays accrue at the latest
    published prior rate; partial final days accrue only their elapsed fraction.
    Missing coverage fails closed rather than reading as a zero hurdle.
    """
    rates = cash_apr.copy().dropna().sort_index()
    if rates.empty or not end > start:
        raise CarryValidationError("cash reference needs rates and an ordered window")
    index = pd.DatetimeIndex(rates.index)
    rates.index = index.tz_localize("UTC") if index.tz is None else index
    days = pd.date_range(start.normalize(), end.normalize(), freq="1D")
    inquiry = days - pd.Timedelta(days=1)
    lagged = rates.reindex(inquiry, method="ffill", tolerance=pd.Timedelta(days=7))
    if len(lagged) != len(days) or not np.isfinite(lagged).all():
        raise CarryValidationError("cash reference does not cover the replay window")
    total = 0.0
    for day, apr in zip(days, lagged.to_numpy(dtype=float), strict=True):
        segment_start = max(start, day)
        segment_end = min(end, day + pd.Timedelta(days=1))
        fraction = max((segment_end - segment_start).total_seconds() / 86_400, 0.0)
        total += apr / 100 / 365 * fraction
    return float(total)


def summarize_replay(result: CarryReplayResult, *, cash_apr: pd.Series | None = None, seed: int = 42) -> dict:
    equity = equity_with_entry(result)
    initial = float(equity.iloc[0])
    if initial <= 0 or not np.isfinite(equity).all() or (equity <= 0).any():
        raise CarryValidationError("replay equity must stay positive and finite")
    total = float(equity.iloc[-1] / initial - 1)
    elapsed_years = max((equity.index[-1] - equity.index[0]).total_seconds() / (365.2425 * 86400), 1e-12)
    normalized = equity / initial
    peaks = normalized.cummax()
    hourly = normalized.pct_change(fill_method=None).dropna()
    # The pre-first-bar capital anchor belongs in equity/drawdown accounting,
    # but it is not an observed closing mark. Hand the statistics only closes;
    # the explicit capital seed still measures the first close's entry cost.
    hourly_equity = normalized.iloc[1:]
    stats = bootstrap_sharpe_ci(hourly_equity, bars_per_year=HOURS_PER_YEAR, seed=seed, initial_capital=1.0)
    wf = walk_forward_analysis(hourly_equity, [], n_windows=5, bars_per_year=HOURS_PER_YEAR, initial_capital=1.0)
    cash_return = 0.0
    if cash_apr is not None and not cash_apr.empty:
        cash_return = cash_reference_return(cash_apr, equity.index[0], equity.index[-1])
    out = {
        "initial_committed_capital_quote": initial,
        "total_net_return": total,
        "annualized_geometric_return": float((1 + total) ** (1 / elapsed_years) - 1) if total > -1 else -1.0,
        "observed_year_fraction": elapsed_years,
        "funding_return_on_capital": float(result.funding.iloc[-1] / initial),
        "basis_return_on_capital": float(result.basis.iloc[-1] / initial),
        "cost_return_on_capital": float((result.entry_cost + result.exit_cost) / initial),
        "cost_quote": float(result.entry_cost + result.exit_cost),
        "cash_reference_return": cash_return,
        "excess_over_cash_reference": total - cash_return,
        "max_drawdown": float((normalized / peaks - 1).min()),
        "longest_drawdown_hours": int((normalized < peaks).groupby((normalized >= peaks).cumsum()).sum().max()),
        "worst_margin_headroom": result.worst_margin_headroom,
        "liquidation_index": result.liquidation_index,
        "weekly_returns": period_returns(normalized, "W"),
        "monthly_returns": period_returns(normalized, "ME"),
        "observed_sharpe": stats.get("observed_sharpe"),
        "sharpe_ci_lower": stats.get("ci_lower"),
        "walk_forward_profitable": wf.get("profitable_windows"),
        "walk_forward_total": wf.get("n_windows") or len(wf.get("windows", [])),
        "return_skewness": float(hourly.skew()) if len(hourly) > 2 else None,
        "return_kurtosis": float(hourly.kurtosis()) if len(hourly) > 3 else None,
        "lag1_autocorrelation": float(hourly.autocorr(1)) if len(hourly) > 2 else None,
    }
    return out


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


def source_digest(*frames: pd.DataFrame | pd.Series) -> str:
    digest = hashlib.sha256()
    for frame in frames:
        digest.update(pd.util.hash_pandas_object(frame, index=True).to_numpy().tobytes())
    return digest.hexdigest()


def evaluate_carry_tapes(
    spot: pd.DataFrame,
    perp: pd.DataFrame,
    funding: pd.Series,
    *,
    split: pd.Timestamp,
    leverage: float,
    spot_fee_bps: float,
    perp_fee_bps: float,
    cash_apr: pd.Series | None = None,
) -> dict:
    result = replay_carry(
        spot, perp, funding, leverage=leverage, spot_fee_bps=spot_fee_bps, perp_fee_bps=perp_fee_bps,
    )

    def window(start, end):
        mask = (spot.index >= start) & (spot.index < end)
        if not mask.any():
            raise CarryValidationError(f"empty validation window {start}..{end}")
        sub_spot, sub_perp, sub_funding = spot.loc[mask], perp.loc[mask], funding.loc[mask]
        sub = replay_carry(
            sub_spot, sub_perp, sub_funding, leverage=leverage,
            spot_fee_bps=spot_fee_bps, perp_fee_bps=perp_fee_bps,
        )
        return summarize_replay(sub, cash_apr=cash_apr)

    start, final = spot.index[0], spot.index[-1] + pd.Timedelta("1h")
    return {
        "full": summarize_replay(result, cash_apr=cash_apr),
        "phase_a": window(start, split),
        "phase_b": window(split, final),
    }


def json_ready(value):
    if isinstance(value, dict):
        return {str(k): json_ready(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_ready(v) for v in value]
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.floating,)):
        return None if not math.isfinite(value) else float(value)
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def report_json(report: dict) -> str:
    return json.dumps(json_ready(report), indent=2, sort_keys=True, allow_nan=False)
