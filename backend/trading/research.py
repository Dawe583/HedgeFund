"""Research CLI — one command takes a strategy from code to verdict.

    uv run python -m trading.research ingest  --symbol BTCUSDT --timeframe 4h --days 365
    uv run python -m trading.research validate --bot scalp --symbol BTCUSDT --timeframe 4h

Database layout (documented decision):
- Candles live in the research database (default backend/data/research.db),
  never in the owner's data.db: they are bulky, replaceable market data.
- Verdicts (backtest_runs / backtest_validations) are written to the
  application database the API reads (default backend/data.db in a real
  deployment), so the dashboard sees results without a second database.
  Every test and every verification run must point --app-db at a throwaway
  file instead.

The gate (design §7, invariant #14): a strategy is VALIDATED only when all
of these hold —
  1. trade count >= min_trades (default 30, else the statistics mean nothing)
  2. order-permutation Sharpe p-value < PERMUTATION_P_MAX (0.05), measured
     and finite — a missing or unmeasured p-value is a failure, never a pass
  3. bootstrap Sharpe 95% CI lower bound > 0
  4. walk-forward consistency: majority of windows profitable
Otherwise REJECTED, and the row says exactly which check failed. The seed is
recorded; re-running with the same data and seed reproduces the verdict.

Condition 2 is a veto again since the 2026-12-20 fail-closed reconciliation:
the documented invariant requires it, so the code enforces it rather than
loosening the invariant to match the code. The statistic's known false-
negative shape (a steady edge whose permutation dispersion is structurally
flat) is recorded, not hidden — docs/research/gate-policy-reconciliation-2026-12-20.md.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import gc
import json
import math
import logging
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from sqlalchemy import create_engine, inspect, select, text


from trading.symbols import canonical_symbol
from trading.backtest.engine import BTConfig, BarsPerYear
from trading.bots import BreakoutVol, HFTMomentum, MeanRev, ScalpTrend
from trading.bots.funding_carry_bot import FundingCarry
from trading.bots.model_decision_bot import ModelDecision
from trading.bots.rust_quant_bot import RustQuantEnsemble
from trading.bots.trad_asset_orderflow import TradAssetOrderFlow
from trading.config import get_settings
from trading.features import build_features
from trading.funding import COLUMN as FUNDING_COLUMN, attach_funding
from trading.kernel import TIMEFRAME_NS, run_kernel_backtest
from trading.risk_policy import PROFILE_ORDER, resolve_risk_config, version_risk_summary
from trading.models import (
    BacktestRun,
    BacktestValidation,
    OrderFlowBar,
    init_schema,
    make_engine,
    make_session_factory,
)
from trading.quant_data import attach_quant_context
from trading.storage import (
    attach_orderflow,
    certify_orderflow_event_tape,
    instrument_for_venue,
    load_candles_df,
    load_orderflow_events_df,
    upsert_candles,
)
from trading.validation import bootstrap_sharpe_ci, monte_carlo_test, walk_forward_analysis
from trading.validation.models import TradeRecord

log = logging.getLogger("trading.research")

_BACKEND_DIR = Path(__file__).resolve().parents[1]
DEFAULT_RESEARCH_DB = f"sqlite:///{_BACKEND_DIR / 'data' / 'research.db'}"
DEFAULT_APP_DB = f"sqlite:///{_BACKEND_DIR / 'data.db'}"
# Which execution engine produced the runs this module writes. The string is
# provenance, not configuration: it changes only when the execution layer
# does, and rows written under different execution semantics must never read
# as the same experiment. Format: kernel version + the harness execution model
# (docs/research/kernel-diff-2026-11-25.md).
ENGINE_VERSION = "nautilus-1.231.0+delayed-close+funding-events-v1"


DEFAULT_SEED = 42
MIN_TRADES = 30
HOLDOUT_MIN_WINDOW_BARS = 250
PERMUTATION_P_MAX = 0.05

# Timeframe milliseconds for the freshness precondition — duplicated small
# and honest rather than importing the feed module into the validate path.
TF_MS_FRESHNESS = {"1m": 60_000, "5m": 300_000, "15m": 900_000, "1h": 3_600_000, "4h": 14_400_000, "1d": 86_400_000}
# The window where settlement marks are venue truth (quantitative-audit
# 2026-11-28, amendment): Binance USD-M fundingRate rows carry the actual
# payment mark only from 2023-10-31 08:00 UTC on — every earlier settlement
# the API returns is unmarked, and 2023-10-31 00:00 UTC is the last unmarked
# event in store. A measurement window beginning on or after 2023-11-01
# settles every funding event at a recorded mark; a window reaching back
# across the boundary cannot be certified by any procedure, because the
# marks were never published. The restriction applies to funding-bearing
# tapes only, costs each strategy its in-window warm-up honestly, and is a
# data-availability boundary — never a result-dependent choice.
CERTIFIABLE_FUNDING_START = pd.Timestamp("2023-11-01", tz="UTC")

# The finest candle timeframe worth streaming for execution when the signal
# frame is coarser. 1h is the finest interval in the store the venue
# publishes back through listing; finer tapes do not exist for the early
# years and buying them would trade provenance for comfort.
EXEC_TIMEFRAME = "1h"


N_SIMULATIONS = 1000
N_BOOTSTRAP = 1000
N_WINDOWS = 5

# Static registry of the four ported strategies (design §7 migration path).
# `registered` is False everywhere: the lifecycle tables land in M3, and a
# row that claims registration without them would be a lie.
STRATEGIES: dict[str, dict] = {
    "fundingcarry": {
        "key": "fundingcarry",
        "cls": FundingCarry,
        "name": "FundingCarry",
        "timeframe": "1h",
        "symbols": ["BTCUSDT", "ETHUSDT", "SOLUSDT"],
        "description": (
            "Funding-carry direction: rides the uncrowded side of persistently "
            "signed funding regimes, entries deviation-timed, exits on regime flip."
        ),
    },
    "scalp": {
        "key": "scalp",
        "cls": ScalpTrend,
        "name": "ScalpTrend",
        "timeframe": "4h",
        "symbols": ["BTCUSDT"],
        "description": (
            "Higher-timeframe trend strategy: enters deep pullbacks inside strong "
            "regimes, skips explosive volatility; rare trades held hours to weeks."
        ),
    },
    "hft": {
        "key": "hft",
        "cls": HFTMomentum,
        "name": "HFTMomentum",
        "timeframe": "1m",
        "symbols": ["BTCUSDT"],
        "description": (
            "One-minute momentum scalper: short-horizon continuation entries "
            "with order-flow gates in paper mode."
        ),
    },
    "breakout": {
        "key": "breakout",
        "cls": BreakoutVol,
        "name": "BreakoutVol",
        "timeframe": "5m",
        "symbols": ["BTCUSDT"],
        "description": "Volatility-breakout strategy on 5m bars; trades range expansions.",
    },
    "meanrev": {
        "key": "meanrev",
        "cls": MeanRev,
        "name": "MeanRev",
        "timeframe": "15m",
        "symbols": ["BTCUSDT"],
        "description": "Mean-reversion strategy on 15m bars; fades overextensions back to the mean.",
    },
    "tradflow": {
        "key": "tradflow",
        "cls": TradAssetOrderFlow,
        "name": "TradAssetOrderFlow",
        "timeframe": "1h",
        "symbols": ["xyz:GOLD", "xyz:SILVER", "xyz:XYZ100"],
        "description": (
            "R traditional-asset quant engine: measured signed order flow, L2 "
            "microstructure, venue derivatives telemetry and causal macro context "
            "for gold, silver and the XYZ US-100 index. Signed-flow coverage is "
            "mandatory; forward-collected data only, never inferred from candles."
        ),
    },
    "modeldecision": {
        "key": "modeldecision",
        "cls": ModelDecision,
        "name": "ModelDecision",
        "timeframe": "4h",
        "symbols": ["BTCUSDT", "ETHUSDT"],
        "description": (
            "P family (2026-12-02): model-decided crypto — a base crypto engine's "
            "entries trade only when the causal rolling ML forecaster confirms the "
            "direction, with model-disagreement vetoes recorded on the signals tape. "
            "Declare under a crypto risk profile; leverage up to 8x via crypto_high_risk."
        ),
    },
    "rustquant": {
        "key": "rustquant",
        "cls": RustQuantEnsemble,
        "name": "RustQuantEnsemble",
        "timeframe": "4h",
        "symbols": ["BTCUSDT", "ETHUSDT", "SOLUSDT"],
        "description": (
            "Q family (2026-12-06): the Rust quant market-data engine — ensemble "
            "multi-lookback momentum fused with continuation deviation, computed "
            "causally in Rust (hedgefund_native.quant_ensemble_signals). Pure quant "
            "market data only: closes and ATR, no funding, no ML artifacts."
        ),
    },
}


# ------------------------------------------------------------------- ingest


async def _ingest(symbol: str, timeframe: str, days: int, db_url: str, market: str = "perp") -> tuple[int, str]:
    from trading.feeds.fallback import fetch_candles_any

    rows, venue = await fetch_candles_any(symbol=symbol, interval=timeframe, days=days, market=market)
    engine = make_engine(db_url)
    init_schema(engine)
    sf = make_session_factory(engine)
    with sf() as session:
        inserted = upsert_candles(
            session, canonical_symbol(symbol), timeframe, rows,
            venue=venue, instrument_type=instrument_for_venue(venue),
        )
        _record_ingest_run(session, canonical_symbol(symbol), timeframe, venue, rows, inserted, source=f"binance-{market}/fallback")
    engine.dispose()
    return (inserted, venue)


def _record_ingest_run(session, symbol: str, timeframe: str, venue: str, rows: list[dict], inserted: int, *, source: str) -> None:
    """One provenance row per ingestion batch (plan weeks 3-4): what came in,
    where from, and how many holes the series carries against its own
    timeframe grid — measured, never assumed. Holes count missing grid slots
    inside the batch's own span: exchange halts and feed outages become
    visible instead of hiding inside 'the data we have'."""
    from trading.feeds.binance import TF_MS
    from trading.models import IngestRun

    holes = 0
    span_start = span_end = None
    if rows:
        times = sorted(r["open_time"] for r in rows)
        span_start, span_end = times[0], times[-1]
        tf_ms = TF_MS.get(timeframe)
        if tf_ms and len(times) > 1:
            # the grid the series is honest against depends on the venue's
            # calendar: crypto trades continuously, equities and metals do
            # not. Counting calendar-day slots for a daily equity series
            # convicts every weekend as a hole — GLD measured 1808 holes on
            # a complete tape before this fix. For venues with sessions the
            # weekday grid is the honest approximation available without an
            # exchange calendar: holidays still inflate the count, which the
            # docstring owns as the documented limit, and weekends stop being
            # false evidence.
            continuous = venue in ("binance", "binance-usdm", "hyperliquid")
            uniq = sorted(set(times))
            if continuous or tf_ms < 86_400_000:
                span_ms = int(span_end.timestamp() * 1000) - int(span_start.timestamp() * 1000)
                expected = span_ms // tf_ms + 1
                holes = max(int(expected) - len(uniq), 0)
            else:
                # session venue at daily-or-longer bars: expect one row per
                # weekday inside the span, measured against what arrived
                expected_days = sum(
                    1 for n in range((span_end.date() - span_start.date()).days + 1)
                    if (span_start.date() + __import__("datetime").timedelta(days=n)).weekday() < 5
                )
                holes = max(expected_days - len({t.date() for t in uniq}), 0)
    session.add(IngestRun(
        symbol=symbol,
        timeframe=timeframe,
        venue=venue,
        instrument_type=instrument_for_venue(venue),
        rows_in=inserted,
        holes_n=holes,
        span_start=span_start,
        span_end=span_end,
        source=source,
    ))
    session.commit()


def cmd_predict(args: argparse.Namespace) -> int:
    """Forward-return prediction for one symbol: the F9 artifact scored on
    the latest feature row. Read-only, prints JSON — the honest contract is
    that a prediction carries its noise scale with it, so the output is
    never a bare number."""
    from trading.ml_forecast import artifact_for
    from trading.search import load_frame

    df = load_frame(args.db, canonical_symbol(args.symbol), args.timeframe)
    if getattr(args, "rolling", False):
        from trading.ml_rolling import rolling_predictions_cached

        preds = rolling_predictions_cached(df, canonical_symbol(args.symbol), args.timeframe, horizon=6, window=2000, cadence=24)
        pred = float(preds.iloc[-1])
        import math as _m

        if not _m.isfinite(pred):
            print(json.dumps({"error": "no rolling prediction on the last bar — warm-up incomplete"}))
            return 1
        hist = preds.dropna()
        noise = float(hist.std())
        print(
            json.dumps(
                {
                    "symbol": canonical_symbol(args.symbol),
                    "timeframe": args.timeframe,
                    "bar_close_time": str(df.index[-1]),
                    "horizon_bars": 6,
                    "predicted_return": round(pred, 6),
                    "pred_std": round(noise, 6),
                    "z_score": round(pred / (noise + 1e-12), 3),
                    "model": "rolling w2000 c24 — retrains daily on the trailing 83 days, embargoed",
                    "caveat": "a prediction is a measurement, not advice",
                }
            )
        )
        return 0
    art = artifact_for(canonical_symbol(args.symbol), args.timeframe, args.db)
    row = df.iloc[-1]
    import math

    x = []
    missing = []
    for f in art["features"]:
        v = float(row[f]) if f in row else float("nan")
        if not math.isfinite(v):
            missing.append(f)
        x.append(v)
    if missing:
        print(json.dumps({"error": f"features not finite on the last bar: {missing}"}))
        return 1
    pred = float(art["model"].predict([x])[0])
    noise = float(art["noise"])
    print(
        json.dumps(
            {
                "symbol": canonical_symbol(args.symbol),
                "timeframe": args.timeframe,
                "bar_close_time": str(df.index[-1]),
                "horizon_bars": art["horizon"],
                "predicted_return": round(pred, 6),
                "noise_rmse": round(noise, 6),
                "z_score": round(pred / (noise + 1e-12), 3),
                "oof_corr": round(float(art.get("oof_corr", 0.0)), 4),
                "trained_through": art.get("trained_through"),
                "caveat": "out-of-fold corr measures historical skill; a prediction is a measurement, not advice",
            }
        )
    )
    return 0


def cmd_ingest_funding(args: argparse.Namespace) -> int:
    """Funding-rate history ingestion — the F2 family's data plane.

    Binance remains the deeper marked history where reachable. When it is not,
    the fallback is the same Hyperliquid venue the candles fall back to; its
    settlement marks use the documented 1h candle-open approximation rather
    than silently mixing venues or failing the nightly evidence batch.
    """
    import asyncio as _asyncio

    from trading.feeds.binance_futures import funding_history_full
    from trading.feeds.hyperliquid import fetch_candles as fetch_hl_candles
    from trading.models import init_schema
    from trading.quant_data import fetch_funding_history_rows, hyperliquid_funding_event_rows
    from trading.storage import upsert_funding_rates

    symbol = canonical_symbol(args.symbol)

    async def _rows() -> tuple[list[dict], str]:
        try:
            return await funding_history_full(symbol, args.days), "binance-usdm"
        except Exception as exc:  # noqa: BLE001 — geo-blocks/timeouts share one fallback decision
            log.warning("binance funding unavailable for %s (%s); falling back to Hyperliquid", symbol, exc)
        coin = symbol if ":" in symbol else (symbol.replace("USDT", "").replace("USD", "") or "BTC")
        candles, funding_rows = await asyncio.gather(
            fetch_hl_candles(coin=coin, interval="1h", days=args.days + 1),
            fetch_funding_history_rows(coin, args.days + 1),
        )
        rows = hyperliquid_funding_event_rows(funding_rows, candles)
        if not rows:
            raise SystemExit(f"no certifiable Hyperliquid funding rows for {symbol}")
        return rows, "hyperliquid"

    rows, venue = _asyncio.run(_rows())
    engine = make_engine(args.db)
    init_schema(engine)
    sf = make_session_factory(engine)
    with sf() as session:
        inserted = upsert_funding_rates(session, symbol, rows, venue=venue)
    engine.dispose()
    print(json.dumps({"ingested": inserted, "venue": venue, "kind": "funding",
                      "mark_source": "venue" if venue == "binance-usdm" else "hour_open_approximation",
                      "symbol": symbol, "days": args.days, "db": args.db}))
    return 0


def cmd_ingest_ccxt(args: argparse.Namespace) -> int:
    """Multi-venue crypto ingestion through ccxt. Symbols arrive in ccxt's
    unified format and are stored SANITIZED (BTC/USDT:USDT -> BTCUSDT) so
    the candle store keeps one naming convention across venues; the venue
    tag records where the tape actually came from."""
    import asyncio

    from trading.feeds.ccxt_feed import fetch_ccxt_candles

    async def _run():
        rows, venue = await fetch_ccxt_candles(symbol=args.symbol, interval=args.timeframe, days=args.days, venue=args.venue)
        engine = make_engine(args.db)
        init_schema(engine)
        sf = make_session_factory(engine)
        canonical = args.symbol.replace("/", "").split(":")[0].upper()
        with sf() as session:
            inserted = upsert_candles(
                session, canonical, args.timeframe, rows,
                venue=venue, instrument_type=instrument_for_venue(venue),
            )
            _record_ingest_run(session, canonical, args.timeframe, venue, rows, inserted, source=f"ccxt:{args.venue}")
        engine.dispose()
        return inserted, venue, canonical

    inserted, venue, canonical = asyncio.run(_run())
    print(json.dumps({"ingested": inserted, "venue": venue, "symbol": canonical, "timeframe": args.timeframe, "days": args.days, "db": args.db}))
    return 0


def cmd_ingest_yahoo(args: argparse.Namespace) -> int:
    """Multi-asset ingestion through Yahoo Finance — stocks, indexes, metals."""
    from trading.feeds.yahoo import fetch_yahoo_candles

    rows = fetch_yahoo_candles(args.symbol, args.timeframe, args.days)
    engine = make_engine(args.db)
    init_schema(engine)
    sf = make_session_factory(engine)
    with sf() as session:
        inserted = upsert_candles(
            session, canonical_symbol(args.symbol), args.timeframe, rows,
            venue="yahoo", instrument_type="equity",
        )
        _record_ingest_run(session, canonical_symbol(args.symbol), args.timeframe, "yahoo", rows, inserted, source="yfinance")
    engine.dispose()
    print(json.dumps({"ingested": inserted, "venue": "yahoo", "symbol": canonical_symbol(args.symbol),
                      "timeframe": args.timeframe, "days": args.days, "db": args.db}))
    return 0


def cmd_ingest(args: argparse.Namespace) -> int:
    inserted, venue = asyncio.run(_ingest(args.symbol, args.timeframe, args.days, args.db, market=args.market))
    print(
        json.dumps(
            {
                "ingested": inserted,
                "venue": venue,
                "symbol": canonical_symbol(args.symbol),
                "market": args.market,
                "timeframe": args.timeframe,
                "days": args.days,
                "db": args.db,
            }
        )
    )
    return 0


# ----------------------------------------------------------------- validate


def trades_to_records(trades: list[dict], symbol: str) -> list[TradeRecord]:
    """Adapt the engine's trade dicts to the validation trio's TradeRecord shape.

    The trio consumes pnl ordering, timestamps, sizes and prices; leverage is
    1.0 because the ported engine's risk sizing is already in the quantities.
    """
    out = []
    for t in trades:
        notional = t["qty"] * t["entry_price"]
        pnl_pct = t["pnl"] / notional if notional else 0.0
        out.append(
            TradeRecord(
                symbol=symbol,
                direction=1 if t["side"] == "long" else -1,
                entry_price=float(t["entry_price"]),
                exit_price=float(t["exit_price"]),
                entry_time=pd.Timestamp(t["entry_time"]),
                exit_time=pd.Timestamp(t["exit_time"]),
                size=float(t["qty"]),
                leverage=1.0,
                pnl=float(t["pnl"]),
                pnl_pct=float(pnl_pct),
                exit_reason=str(t.get("reason", "")),
                holding_bars=float(t.get("bars_held", 0)),
                commission=float(t.get("fees", 0.0)),
                entry_margin=float(notional),
            )
        )
    return out


class ResearchSchemaMigrationRequired(RuntimeError):
    """The research store predates a provenance column required for truthful validation."""


def join_funding(df: pd.DataFrame, research_db: str, symbol: str, timeframe: str) -> pd.DataFrame:
    """Attach settlement history only to perpetual venues whose tape it belongs to."""
    if FUNDING_COLUMN in df or df.empty:
        return df
    instrument_type = df.attrs.get("instrument_type")
    venue = df.attrs.get("venue")
    is_perp = instrument_type == "perp" or str(instrument_type).endswith("_perp")
    if not is_perp or venue not in ("binance-usdm", "hyperliquid"):
        return df
    engine = make_engine(research_db)
    try:
        with engine.connect() as conn:
            inspector = inspect(conn)
            if not inspector.has_table("funding_rates"):
                return df
            funding_columns = {column["name"] for column in inspector.get_columns("funding_rates")}
            if "venue" not in funding_columns:
                raise ResearchSchemaMigrationRequired(
                    "research store predates funding venue provenance; "
                    f"run `python -m trading.research migrate --db {research_db}` before validating"
                )
            tape = pd.read_sql(
                "SELECT funding_time, rate, mark_price FROM funding_rates WHERE symbol = ? AND venue = ? ORDER BY funding_time",
                conn, params=(canonical_symbol(symbol), venue),
            )
    finally:
        engine.dispose()
    tape.index = pd.DatetimeIndex(pd.to_datetime(tape["funding_time"], utc=True, format="mixed"))
    marked_window = tape.loc[tape.index >= CERTIFIABLE_FUNDING_START]
    return attach_funding(df, marked_window, TIMEFRAME_NS[timeframe])

def clip_certifiable_window(df: pd.DataFrame) -> tuple[pd.DataFrame, bool]:
    """Restrict a funding-bearing frame to the window where settlement marks
    are venue truth. Returns (frame, clipped). A window that never crosses
    the boundary passes through untouched — it may still certify untestable
    for missing events or short coverage, which is the coverage check's
    verdict to give, never this helper's. A window entirely before the
    boundary is also untouched: the verdict must be 'untestable', not a
    silent empty measurement.

    Comparison goes through integer epoch nanoseconds: the candle store
    round-trips naive UTC and tz-aware comparisons raise, while the kernel
    contract downstream expects the frame's original (naive-UTC) shape —
    the output index keeps whatever the input carried."""
    if FUNDING_COLUMN not in df.columns or df.empty:
        return df, False
    first_ns = df.index[0].value
    last_ns = df.index[-1].value
    bound_ns = CERTIFIABLE_FUNDING_START.value
    if first_ns >= bound_ns or last_ns < bound_ns:
        return df, False
    mask = df.index.values.astype("datetime64[ns]").view("int64") >= bound_ns
    out = df[mask]
    out.attrs.update(df.attrs)
    return out, True


def load_exec_frame(
    research_db: str,
    symbol: str,
    timeframe: str,
    venue: str | None,
    window: pd.DataFrame | None = None,
) -> tuple[pd.DataFrame | None, str | None]:
    """Load the most useful raw execution tape for one measurement — the
    candles protective orders actually fill against, strictly finer than the
    signal timeframe. Raw OHLCV only: no features (the strategy never sees
    them) and no funding join (settlements live on the signal frame). The
    finest covering tape wins; when every tape is partial, the one covering
    the most signal bars wins so a tiny 1m fragment cannot displace a much
    more useful 15m tape. Returns (frame, exec_timeframe) or (None, None)
    when no finer tape exists — the caller then measures coarse and says so,
    because hidden degradation is the failure mode this wiring exists to end."""
    if timeframe not in TIMEFRAME_NS:
        return None, None
    signal_ns = TIMEFRAME_NS[timeframe]
    engine = make_engine(research_db)
    try:
        with engine.connect() as conn:
            if not inspect(conn).has_table("candles"):
                return None, None
        sf = make_session_factory(engine)
        with sf() as session:
            params = {"symbol": canonical_symbol(symbol)}
            sql = "SELECT DISTINCT timeframe FROM candles WHERE symbol = :symbol"
            if venue:
                sql += " AND venue = :venue"
                params["venue"] = venue
            stored = {
                row[0]
                for row in session.execute(text(sql), params)
                if row[0] in TIMEFRAME_NS and TIMEFRAME_NS[row[0]] < signal_ns
            }
            best_usable = -1
            best = None
            signal_ns = TIMEFRAME_NS[timeframe]
            for exec_tf in sorted(stored, key=lambda item: TIMEFRAME_NS[item]):
                tape = load_candles_df(session, canonical_symbol(symbol), exec_tf, venue=venue)
                if tape.empty:
                    continue
                if window is None or window.empty:
                    return tape, exec_tf
                if exec_covering(tape, window, timeframe, exec_tf):
                    return tape, exec_tf
                exec_ns = TIMEFRAME_NS[exec_tf]
                tape_start_ns = tape.index[0].value
                tape_end_ns = tape.index[-1].value + exec_ns
                idx_ns = window.index.values.astype("datetime64[ns]").view("int64")
                usable = int(((idx_ns >= tape_start_ns) & (idx_ns + signal_ns <= tape_end_ns)).sum())
                if usable > best_usable:
                    best_usable = usable
                    best = (tape, exec_tf)
            if best is not None:
                return best
    finally:
        engine.dispose()
    return None, None


def exec_covering(
    tape: pd.DataFrame | None,
    window: pd.DataFrame,
    timeframe: str,
    exec_timeframe: str | None = EXEC_TIMEFRAME,
) -> bool:
    """The exact coverage predicate FineExecutionFrame raises on: the exec
    tape must span the signal window's first open through its last close.
    Checked before the kernel so an under-covered tape degrades the run to
    coarse honestly instead of erroring the cell — coverage gaps are data
    properties, not wiring mistakes, when the store simply does not reach."""
    if tape is None or tape.empty or window.empty:
        return False
    if exec_timeframe not in TIMEFRAME_NS:
        return False
    exec_ns = TIMEFRAME_NS[exec_timeframe]
    sig_ns = TIMEFRAME_NS[timeframe]
    return (
        tape.index[0].value <= window.index[0].value
        and tape.index[-1].value + exec_ns >= window.index[-1].value + sig_ns
    )


def clip_frame_to_exec_coverage(
    window: pd.DataFrame,
    tape: pd.DataFrame | None,
    timeframe: str,
    exec_timeframe: str | None,
) -> tuple[pd.DataFrame, bool]:
    """Restrict signal bars to the span the fine tape covers end to end.

    Hyperliquid publishes only a bounded number of fine candles through REST,
    while coarse signal tapes reach much farther back. Measuring the uncovered
    prefix at coarse closes is not a finer measurement — it is a different,
    less certifiable one — so validation uses the fixed intersection whenever
    it is non-empty and records the clip in the payload. The rule is venue/data
    driven, not outcome driven: it never inspects trades or returns.
    """
    if tape is None or tape.empty or window.empty or exec_timeframe not in TIMEFRAME_NS:
        return window, False
    signal_ns = TIMEFRAME_NS[timeframe]
    exec_ns = TIMEFRAME_NS[exec_timeframe]
    tape_start_ns = tape.index[0].value
    tape_end_ns = tape.index[-1].value + exec_ns
    idx_ns = window.index.values.astype("datetime64[ns]").view("int64")
    mask = (idx_ns >= tape_start_ns) & (idx_ns + signal_ns <= tape_end_ns)
    if not mask.any() or bool(mask.all()):
        return window, False
    out = window.loc[mask].copy()
    out.attrs.update(window.attrs)
    return out, True


def exec_window_span(tape: pd.DataFrame, window: pd.DataFrame, timeframe: str) -> pd.DataFrame:
    """Fine rows whose opens belong to one signal window, preserving tape attrs."""
    end_ns = window.index[-1].value + TIMEFRAME_NS[timeframe]
    tape_ns = tape.index.values.astype("datetime64[ns]").view("int64")
    span = tape[(tape_ns >= window.index[0].value) & (tape_ns < end_ns)]
    span.attrs.update(tape.attrs)
    return span



def load_certified_tick_tape(
    research_db: str,
    symbol: str,
    timeframe: str,
    venue: str | None,
    start_ns: int,
    end_ns: int,
) -> tuple[pd.DataFrame | None, dict]:
    """Load the execution tape only when it reconciles as complete evidence.

    The certification window is measured in whole signal bars. The tape is not
    partially trusted: one bar whose websocket collection cannot reconcile to
    the venue's official trade count/volume means no exact execution mode for
    that validation window, preserving the fail-closed OHLC funding check.
    """
    if not venue:
        return None, {"certified": False, "reason": "candle venue unknown"}
    engine = make_engine(research_db)
    try:
        sf = make_session_factory(engine)
        with sf() as session:
            canonical = canonical_symbol(symbol)
            certification = certify_orderflow_event_tape(
                session, canonical, timeframe, venue=venue, start_ns=start_ns, end_ns=end_ns,
            )
            if not certification.get("certified"):
                return None, certification
            events = load_orderflow_events_df(
                session, canonical, venue=venue, start_ns=start_ns, end_ns=end_ns, event_type="trade",
            )
    finally:
        engine.dispose()
    if events.empty:
        return None, {**certification, "certified": False, "reason": "certified window contains no trade events"}
    return events, certification


def mandatory_input_coverage(strategy, df: pd.DataFrame) -> dict[str, float]:
    """Measured-input coverage for inputs a strategy cannot infer from candles."""
    out: dict[str, float] = {}
    for column in getattr(strategy, "mandatory_input_columns", ()):
        if df.empty or column not in df.columns:
            out[column] = 0.0
        else:
            out[column] = round(float(df[column].notna().mean()), 6)
    return out


def validate_core(
    strategy,
    bot_key: str,
    symbol: str,
    timeframe: str,
    research_db: str,
    seed: int = DEFAULT_SEED,
    min_trades: int = MIN_TRADES,
    cfg: BTConfig | None = None,
    df: pd.DataFrame | None = None,
    risk_profile: str | None = None,
    approved_leverage: float | None = None,
) -> dict:
    """Backtest + the three statistical checks, nothing written anywhere.

    The composable core the search machinery consumes: pass any constructed
    strategy instance (catalog default or a parameterized candidate), get the
    verdict payload back. `validate_strategy` is the persistence wrapper —
    one function owns statistics, one owns rows, and a swept candidate never
    inherits the catalog's write path by accident.

    `df` optionally supplies a pre-windowed feature frame: the search slices
    in-sample / out-of-sample windows once per symbol-timeframe instead of
    reloading candles per candidate. The caller then owns the window's
    honesty — the function trusts the frame it is given and reports its
    actual range.
    """
    series_last = None
    freshness: dict = {}
    if df is None:
        data_engine = make_engine(research_db)
        data_sf = make_session_factory(data_engine)
        with data_sf() as session:
            raw = load_candles_df(session, canonical_symbol(symbol), timeframe)
            raw = attach_orderflow(raw, session, canonical_symbol(symbol), timeframe)
            raw = attach_quant_context(raw, session, canonical_symbol(symbol))
        data_engine.dispose()
        if raw.empty:
            raise SystemExit(
                f"no candles for {symbol} {timeframe} in {research_db} — run ingest first"
            )
        # freshness precondition (plan weeks 3-4, analysis F-8): a series
        # whose newest stored bar is older than twice the bar length is a
        # series that stopped updating — warn loudly in the payload, never
        # block: in-sample windows are supposed to end in the past, so the
        # check reads the SERIES head (max stored open_time), not the window.
        series_last = raw.index[-1]
        freshness = {"series_last": str(series_last)}
        df = build_features(raw)
        # causal injection hook, same contract as the search worker: a
        # strategy that reshapes its frame (model-decision's rolling
        # predictions, basket alpha columns) must see them in validation
        # too — without this the model layer is absent, every entry is
        # vetoed at confidence 0 and the verdict row is a measurement of
        # the harness, not the strategy.
        injector = getattr(strategy, "inject_frame", None)
        if callable(injector):
            df = injector(df, canonical_symbol(symbol))
    elif len(df) == 0:
        raise SystemExit(f"empty frame passed for {symbol} {timeframe} — a window with no bars validates nothing")
    tf_ms = TF_MS_FRESHNESS.get(timeframe)
    if tf_ms and isinstance(series_last, pd.Timestamp):
        # the candle store's UTC contract means a naive stamp IS utc — tz_localize,
        # never assume local time (sqlite round-trips drop tzinfo silently)
        if series_last.tzinfo is None:
            series_last = series_last.tz_localize("UTC")
        age_s = (pd.Timestamp.now(tz="UTC") - series_last).total_seconds()
        if age_s > 2 * tf_ms / 1000:
            freshness["stale"] = True
            freshness["age_hours"] = round(age_s / 3600, 1)
            log.warning(
                "validate_core: %s %s series is stale — last bar %s (%.1f h old); "
                "a validation on a series that stopped updating measures the past, not the market",
                symbol, timeframe, series_last, age_s / 3600,
            )
        else:
            freshness["stale"] = False

    df = join_funding(df, research_db, symbol, timeframe)

    # Instrument revision (quantitative-audit 2026-11-28): funding-bearing
    # tapes measure only the window whose settlement marks are venue truth,
    # and protective execution streams the finest candle tape that covers
    # it. Both degrade loudly in the payload — a measurement that cannot
    # certify its domain is 'untestable' by the coverage check downstream,
    # and a measurement without fine execution says 'coarse', never nothing.
    df, clipped = clip_certifiable_window(df)
    if getattr(strategy, "inject_after_funding", False):
        injector = getattr(strategy, "inject_frame", None)
        if callable(injector):
            df = injector(df, canonical_symbol(symbol))
    if df.empty:
        raise SystemExit(
            f"certifiable window leaves no bars for {symbol} {timeframe} — "
            "a measurement outside the marks' domain validates nothing"
        )
    exec_note: str | None = None
    exec_df = exec_tf = None
    exec_ticks = None
    tape, tape_tf = load_exec_frame(research_db, symbol, timeframe, df.attrs.get("venue"), window=df)
    execution_window_clipped = False
    if tape is not None and not exec_covering(tape, df, timeframe, tape_tf):
        covered_df, execution_window_clipped = clip_frame_to_exec_coverage(df, tape, timeframe, tape_tf)
        if execution_window_clipped and len(covered_df) >= HOLDOUT_MIN_WINDOW_BARS and exec_covering(tape, covered_df, timeframe, tape_tf):
            df = covered_df
        else:
            execution_window_clipped = False
    window_start_ns = int(df.index[0].value)
    window_end_ns = int(df.index[-1].value) + TIMEFRAME_NS[timeframe]
    exec_ticks, tick_certification = load_certified_tick_tape(
        research_db, symbol, timeframe, df.attrs.get("venue"), window_start_ns, window_end_ns,
    )
    if exec_ticks is not None:
        exec_note = None
    elif exec_covering(tape, df, timeframe, tape_tf):
        # the exec span must reach the last signal CLOSE, not just the last
        # open: FineExecutionFrame validates end coverage on close instants,
        # and the revealing close of the final coarse bar is the close after
        # its final fine bar. Trailing rows beyond it are harmless — the
        # kernel records post-window fills without booking them.
        exec_df, exec_tf = exec_window_span(tape, df, timeframe), tape_tf
    else:
        if timeframe == "1m":
            exec_note = (
                "exec_floor: the signal timeframe is already 1m-fine — "
                "the store holds no finer tape, so this run is at the execution floor"
            )
        else:
            exec_note = (
                "exec_fallback: no covering fine tape — protective exits fill at "
                "coarse closes and the settlement ambiguity window stays coarse-wide"
            )
            log.warning("validate_core: %s %s %s", symbol, timeframe, exec_note)

    input_coverage = mandatory_input_coverage(strategy, df)

    bars_per_year = BarsPerYear.get(timeframe, 8_760)
    if cfg is not None and (risk_profile is not None or approved_leverage is not None):
        raise ValueError("pass either cfg or risk_profile/approved_leverage, not both")
    if cfg is None:
        _, cfg = resolve_risk_config(
            risk_profile, leverage=approved_leverage, symbols=[canonical_symbol(symbol)]
        )
    if risk_profile is not None:
        risk_policy_info = version_risk_summary(risk_profile, cfg.leverage, [canonical_symbol(symbol)])
    else:
        risk_policy_info = {
            "declared": False,
            "risk_profile": None,
            "label": "Engine default",
            "approved_leverage": cfg.leverage,
            "max_leverage": cfg.leverage,
            "risk_per_trade": cfg.risk_per_trade,
            "max_symbol_exposure": cfg.max_symbol_exposure,
            "max_gross_exposure": cfg.max_gross_exposure,
            "killswitch_dd_pct": cfg.killswitch_dd_pct,
            "daily_loss_pct": cfg.daily_loss_pct,
            "flatten_on_kill": cfg.flatten_on_kill,
        }
    result = run_kernel_backtest(
        df, strategy, cfg, timeframe, symbol=canonical_symbol(symbol),
        exec_df=exec_df, exec_timeframe=exec_tf, exec_ticks=exec_ticks,
    )

    records = trades_to_records(result.trades, canonical_symbol(symbol))
    initial = float(cfg.initial_equity)
    validation_payload_extra = {
        "freshness": freshness,
        "venue": df.attrs.get("venue", ""),
        "certifiable_window_clipped": clipped,
        "execution_window_clipped": execution_window_clipped,
        "input_coverage": input_coverage,
        "risk_policy": risk_policy_info,
        "funding": {key: result.metrics[key] for key in (
            "funding_pnl", "funding_events", "funding_ambiguous_exits", "funding_issue",
        )},
        # how protective orders actually filled in this run — the audit's
        # execution provenance. `execution_stream` inside metrics is the
        # kernel's own tape-quality report (gaps, late reveals); this block
        # is the wiring's: what tape was offered, what mode ran, and any
        # degradation stated in words.
        "execution": {
            "mode": "certified_ticks" if exec_ticks is not None else ("fine" if exec_df is not None else "coarse"),
            "timeframe": exec_tf,
            "note": exec_note,
            "tick_certification": tick_certification,
            **(result.metrics.get("execution_stream") or {}),
        },
    }
    gate = gate_stats(records, result.equity, initial, seed, bars_per_year, min_trades, len(result.trades))
    mc = gate["mc"]
    bs = gate["bs"]
    wf_pos = gate["wf_pos"]
    wf_total = gate["wf_total"]
    p_sharpe = gate["p_sharpe"]
    n_trades = gate["n_trades"]
    reasons = gate["reasons"]
    verdict = gate["verdict"]
    missing_inputs = [column for column, coverage in input_coverage.items() if coverage <= 0.0]
    if missing_inputs:
        verdict = "untestable"
        reasons = [
            f"mandatory measured input {column} has 0% coverage — it cannot be inferred from candles"
            for column in missing_inputs
        ] + reasons
    if issue := result.metrics["funding_issue"]:
        verdict = "untestable"
        reasons = [*reasons, f"funding: {issue}"]
    validation_payload = gate["validation_payload"]
    validation_payload.update(validation_payload_extra)

    # Held-out tail measurement (evidence hygiene, 2026-12-10): the final
    # fifth of the frame is replayed with the identical strategy and risk
    # config, untouched by any parameter choice the search made on the
    # estimation window. Reported in the payload — a visibility tier like
    # the entries-null confirmation, never a veto. Its execution tape is
    # sliced to the tail: rows before the holdout cannot fill a holdout order.
    if df is not None and len(df) >= HOLDOUT_MIN_WINDOW_BARS:
        try:
            split_at = int(len(df) * 0.8)
            tail = df.iloc[split_at:]
            if len(tail) >= 40:
                hold_exec_df = exec_window_span(exec_df, tail, timeframe) if exec_df is not None else None
                hold_result = run_kernel_backtest(
                    tail, strategy, cfg, timeframe, symbol=canonical_symbol(symbol),
                    exec_df=hold_exec_df, exec_timeframe=exec_tf, exec_ticks=exec_ticks,
                )
                hold_initial = float(cfg.initial_equity)
                validation_payload["holdout"] = {
                    "window_start": str(tail.index[0]),
                    "window_end": str(tail.index[-1]),
                    "estimation_window_end": str(df.index[split_at - 1]),
                    "bars": int(len(tail)),
                    "trades_n": len(hold_result.trades),
                    "return_pct": round((float(hold_result.equity.iloc[-1]) / hold_initial - 1.0) * 100.0, 2),
                    "note": "untouched tail — identical parameters, reported not vetoed",
                }
        except Exception as exc:  # noqa: BLE001 — a failed tail never kills the row
            validation_payload["holdout"] = {"error": str(exc)[:200]}

    # Entries-null confirmation tier (stats repair, 2026-11-27): runs ONLY
    # on survivors — the cells the gate just validated. The hardened
    # random-entries control answers the question the permutation statistic
    # cannot (ordering luck is not entry luck): are the ENTRIES informative,
    # or would random entries with matched count, direction mix, spacing,
    # and holds do as well? It is a confirmation tier, not a veto: reported
    # in the payload and the reasons, while the doctrine for vetoing on it
    # is declared before use.
    if verdict == "validated" and df is not None:
        try:
            from trading.validation.random_entries import random_entries_test

            entries_null = random_entries_test(
                df, strategy, cfg, timeframe, seed=seed, symbol=canonical_symbol(symbol),
                exec_df=exec_df, exec_timeframe=exec_tf, exec_ticks=exec_ticks,
            )
            validation_payload["entries_null"] = entries_null
            p_entries = entries_null.get("p_value_entries")
            if p_entries is not None:
                reasons = list(reasons) + [
                    f"entries-null confirmation: p {p_entries} (random entries matched on count/direction/spacing/holds)"
                ]
        except Exception as exc:  # confirmation failure never voids a validation
            validation_payload["entries_null"] = {"error": str(exc)}

    # Synthetic-path generalization tier (owner request 2026-11-28): the same
    # survivors-only discipline as entries-null — every prior tier replays the
    # SAME tape, this one pays the kernel for price paths that did not happen.
    # Compute honesty: one simulation is one full backtest, so the survivor
    # tier runs n_simulations=16 (a floor for a distribution shape, not a
    # measurement) and the CLI post-hoc path owns deep ensembles. A failure
    # here never voids a validation — the tier reports, the verdict stands on
    # the same-tape gates as before.
    if verdict == "validated" and df is not None:
        try:
            from trading.validation.synthetic_paths import synthetic_path_mc

            strat_params = getattr(strategy, "__dict__", {})
            strat_cls = type(strategy)

            def _fresh():
                try:
                    return strat_cls(**{k: v for k, v in strat_params.items()
                                        if not k.startswith("_") and isinstance(v, (int, float, str, bool))})
                except TypeError:
                    return strat_cls()

            observed = float(result.metrics.get("sharpe", 0.0))
            # cadence honesty: synthetic paths regenerate price action at the
            # SIGNAL cadence — the fine exec tape the real measurement used
            # does not exist for a path that never happened, so threading it
            # in would fill protective exits against prices the synthetic
            # tape never printed. The tier measures coarse within itself and
            # the exceedance compares a fine-measured observation against a
            # coarse-measured null; stated here, never hidden.
            gen = synthetic_path_mc(
                df, _fresh, cfg, timeframe,
                symbol=canonical_symbol(symbol),
                n_simulations=16, seed=seed, observed_sharpe=observed,
            )
            validation_payload["synthetic_mc"] = gen
            p_gen = gen.get("p_value_generalization")
            if p_gen is not None:
                reasons = list(reasons) + [
                    f"synthetic-path exceedance: {p_gen} over {gen.get('n_simulations')} paths (mean {gen.get('synth_mean')})"
                ]
        except Exception as exc:  # same non-voiding discipline as entries-null
            validation_payload["synthetic_mc"] = {"error": str(exc)}

    return {
        "verdict": verdict,
        "result": result,
        "metrics": result.metrics,
        "df": df,
        "mc": mc,
        "bs": bs,
        "wf_pos": wf_pos,
        "wf_total": wf_total,
        "p_sharpe": p_sharpe,
        "n_trades": n_trades,
        "reasons": reasons,
        "validation_payload": validation_payload,
    }


def _probabilistic_sharpe_ratio(sr: float, n_obs: int, skew: float, kurtosis: float) -> float:
    variance = 1.0 - skew * sr + (kurtosis - 1.0) / 4.0 * sr**2
    if n_obs < 2 or variance <= 0 or not math.isfinite(variance):
        raise ValueError("invalid moments for this Sharpe")
    z = sr * math.sqrt(n_obs - 1) / math.sqrt(variance)
    return 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))


def gate_stats(records, equity, initial, seed, bars_per_year, min_trades, n_trades) -> dict:
    """The gate over arbitrary trade records and an equity series — the
    basket path composes its inputs across symbols and still answers to the
    same statistics. Nothing here knows where the records came from; that
    provenance belongs to the caller's ledger row."""
    np.random.seed(seed)  # any consumer of the global RNG reproduces
    mc = monte_carlo_test(
        records, initial, n_simulations=N_SIMULATIONS, seed=seed, bars_per_year=bars_per_year
    )
    bs = bootstrap_sharpe_ci(
        equity,
        bars_per_year=bars_per_year,
        n_bootstrap=N_BOOTSTRAP,
        seed=seed,
        initial_capital=initial,
    )
    wf = walk_forward_analysis(
        equity,
        records,
        n_windows=N_WINDOWS,
        bars_per_year=bars_per_year,
        initial_capital=initial,
    )

    reasons: list[str] = []
    if n_trades < min_trades:
        reasons.append(f"trades {n_trades} < minimum {min_trades}")
    p_sharpe = mc.get("p_value_sharpe")
    # Invariant #14 (AGENTS.local.md) requires the permutation Sharpe p-value
    # < PERMUTATION_P_MAX. The statistic measures ORDERING luck, never entry
    # luck: simulated dispersion can be structurally ~zero for a steady edge,
    # which flattens p and fails a genuinely good strategy
    # (permutation-methodology-2026-11-26.md). That false-negative is a known
    # cost, not a licence to loosen the gate — fail-closed: a missing,
    # non-finite or >= threshold p-value rejects. Reconciliation:
    # docs/research/gate-policy-reconciliation-2026-12-20.md.
    if "error" in mc:
        reasons.append(f"permutation test inconclusive: {mc['error']}")
    elif p_sharpe is None or not math.isfinite(float(p_sharpe)):
        reasons.append("permutation p-value missing — edge cannot be certified (fail-closed)")
    elif float(p_sharpe) >= PERMUTATION_P_MAX:
        reasons.append(
            f"permutation p {p_sharpe} >= {PERMUTATION_P_MAX} (ordering indistinguishable from luck)"
        )
    ci_lo = bs.get("ci_lower")
    if "error" in bs:
        reasons.append(f"bootstrap inconclusive: {bs['error']}")
    elif ci_lo is None or not math.isfinite(ci_lo):
        reasons.append("bootstrap inconclusive: missing or non-finite Sharpe confidence bound")
    elif ci_lo <= 0:
        reasons.append(f"bootstrap Sharpe CI lower {ci_lo} <= 0")
    wf_pos = wf.get("profitable_windows", 0)
    wf_total = wf.get("n_windows", 0)
    if "error" in wf:
        reasons.append(f"walk-forward inconclusive: {wf['error']}")
    elif not wf_total:
        reasons.append("walk-forward inconclusive: no windows")
    elif wf_pos <= wf_total / 2:
        reasons.append(f"walk-forward consistency {wf_pos}/{wf_total} windows profitable (majority required)")

    verdict = "validated" if not reasons else "rejected"
    validation_payload = {"monte_carlo": mc, "bootstrap": bs, "walk_forward": wf}

    # Multiple-testing context:
    # the ledger measures many candidates, so a raw Sharpe is not the whole
    # evidence. The payload carries the probabilistic Sharpe ratio against a
    # zero benchmark with the return distribution's own skew/kurtosis — a
    # measurement, never a veto. Deflated Sharpe belongs to the search layer
    # that knows the trial count; the gate never invents one.
    try:
        rets = []
        for record in records:
            if isinstance(record, dict):
                value = record.get("return_pct", record.get("pnl_pct", 0.0))
            else:
                value = getattr(record, "return_pct", getattr(record, "pnl_pct", 0.0))
            rets.append(float(value or 0.0))
        if len(rets) >= 8:
            arr = np.asarray(rets, dtype=float)
            centered = arr - arr.mean()
            m2 = float(np.mean(centered**2))
            if m2 > 0:
                skew = float(np.mean(centered**3) / m2**1.5)
                kurt = float(np.mean(centered**4) / m2**2)
                sr_actual = bs.get("sharpe") or bs.get("sharpe_actual") or bs.get("observed_sharpe")
                if sr_actual is not None and math.isfinite(float(sr_actual)):
                    validation_payload["multiple_testing"] = {
                        "probabilistic_sharpe": round(
                            _probabilistic_sharpe_ratio(float(sr_actual), len(arr), skew, kurt), 4),
                        "skew": round(skew, 3),
                        "kurtosis": round(kurt, 3),
                        "note": "PSR vs zero benchmark; deflated Sharpe needs the search layer's trial count",
                    }
    except Exception:
        pass  # evidence enrichment never vetoes, never breaks the gate
    return {
        "verdict": verdict,
        "mc": mc,
        "bs": bs,
        "wf_pos": wf_pos,
        "wf_total": wf_total,
        "p_sharpe": p_sharpe,
        "n_trades": n_trades,
        "reasons": reasons,
        "validation_payload": validation_payload,
    }


def validate_strategy(
    bot_key: str,
    symbol: str,
    timeframe: str,
    research_db: str,
    app_db: str,
    seed: int = DEFAULT_SEED,
    min_trades: int = MIN_TRADES,
    cfg: BTConfig | None = None,
    strategy=None,
    risk_profile: str | None = None,
    approved_leverage: float | None = None,
) -> dict:
    """Run backtest + the three statistical checks, write both provenance rows.

    Returns the verdict payload; the same content lands in
    backtest_validations.validation_json, so the database row is the verdict.
    `strategy` overrides the catalog default instance — the search passes its
    candidates through here so every persisted row, swept or not, carries the
    parameters it actually ran in params_json.
    """
    spec = STRATEGIES.get(bot_key)
    if spec is None:
        raise SystemExit(f"unknown bot {bot_key!r}; choices: {sorted(STRATEGIES)}")

    strategy = strategy or spec["cls"]()
    try:
        core = validate_core(
            strategy, bot_key, symbol, timeframe, research_db,
            seed=seed, min_trades=min_trades, cfg=cfg,
            risk_profile=risk_profile, approved_leverage=approved_leverage,
        )
    except ResearchSchemaMigrationRequired as exc:
        raise SystemExit(str(exc)) from exc
    result = core["result"]
    df = core["df"]
    mc = core["mc"]
    bs = core["bs"]
    wf_pos = core["wf_pos"]
    wf_total = core["wf_total"]
    p_sharpe = core["p_sharpe"]
    n_trades = core["n_trades"]
    reasons = core["reasons"]
    verdict = core["verdict"]
    validation_payload = core["validation_payload"]

    metrics = result.metrics
    # params = the instance's constructor knobs, not a scalp-shaped hardcoded
    # list: every bot stores its constructor kwargs as same-named scalar
    # attributes, so the provenance row carries exactly what the instance ran
    # — swept or default. Mutable runtime state never is a scalar set at
    # construction; what is not a number or a string does not belong in the row.
    params = {
        k: v
        for k, v in sorted(vars(strategy).items())
        if not k.startswith("_") and isinstance(v, (int, float, str, bool))
    }
    data_start = str(df.index[0])
    data_end = str(df.index[-1])

    app_engine = make_engine(app_db)
    init_schema(app_engine)
    app_sf = make_session_factory(app_engine)
    with app_sf() as session:
        # Evidence payloads the detail endpoint draws: the equity path,
        # downsampled to at most ~2000 points so the JSON stays small enough
        # to serve per run, and the full trade list with entry/exit times
        # and prices — the rows the fill-model audit reads.
        def _iso(value) -> str:
            # Candle timestamps load timezone-naive but are UTC by ingestion
            # contract — say so in the wire format instead of implying local time.
            ts = pd.Timestamp(value)
            if ts.tzinfo is None:
                ts = ts.tz_localize("UTC")
            return ts.isoformat()

        equity = result.equity
        max_points = 2000
        step = max(1, math.ceil(len(equity) / max_points))
        curve = [
            {"t": _iso(ts), "equity": round(float(equity.iloc[j]), 4)}
            for j, ts in enumerate(equity.index)
            if j % step == 0 or j == len(equity) - 1
        ]
        trades_payload = [
            {
                "entry_time": _iso(t["entry_time"]),
                "exit_time": _iso(t["exit_time"]),
                "side": t["side"],
                "qty": float(t["qty"]),
                "entry_price": float(t["entry_price"]),
                "exit_price": float(t["exit_price"]),
                "pnl": float(t["pnl"]),
            }
            for t in result.trades
        ]
        run = BacktestRun(
            bot=bot_key,
            symbol=canonical_symbol(symbol),
            timeframe=timeframe,
            strategy=spec["name"],
            params_json=json.dumps(params),
            trades_n=int(metrics.get("trades_n", 0)),
            win_rate=float(metrics.get("win_rate", 0.0)),
            profit_factor=float(metrics.get("profit_factor", 0.0) or 0.0),
            sharpe=float(bs.get("observed_sharpe") or 0.0),
            max_dd_pct=float(metrics.get("max_dd_pct", 0.0)),
            total_return_pct=float(metrics.get("total_return_pct", 0.0)),
            equity_curve_json=json.dumps(curve),
            trades_json=json.dumps(trades_payload),
            engine_version=ENGINE_VERSION,
        )
        session.add(run)
        session.flush()
        row = BacktestValidation(
            bot=bot_key,
            symbol=canonical_symbol(symbol),
            timeframe=timeframe,
            strategy=spec["name"],
            params_json=json.dumps(params),
            seed=seed,
            data_source=df.attrs.get("venue") or "unknown",
            data_rows=len(df),
            data_start=data_start,
            data_end=data_end,
            trades_n=n_trades,
            min_trades_required=min_trades,
            permutation_p=p_sharpe,
            sharpe_actual=bs.get("observed_sharpe"),
            sharpe_ci_lo=bs.get("ci_lower"),
            sharpe_ci_hi=bs.get("ci_upper"),
            prob_positive=bs.get("prob_positive"),
            wf_positive_folds=int(wf_pos),
            wf_total_folds=int(wf_total),
            verdict=verdict,
            reasons_json=json.dumps(reasons),
            validation_json=json.dumps(validation_payload, default=str),
            run_id=run.id,
            engine_version=ENGINE_VERSION,
        )
        session.add(row)
        session.commit()
        validation_id = row.id
        run_id = run.id
    app_engine.dispose()

    return {
        "verdict": verdict,
        "bot": bot_key,
        "strategy": spec["name"],
        "symbol": canonical_symbol(symbol),
        "timeframe": timeframe,
        "seed": seed,
        "trades": n_trades,
        "min_trades_required": min_trades,
        "metrics": metrics,
        "permutation_p": p_sharpe,
        "sharpe_actual": bs.get("observed_sharpe"),
        "sharpe_ci": [bs.get("ci_lower"), bs.get("ci_upper")],
        "prob_positive": bs.get("prob_positive"),
        "walk_forward": {"profitable_windows": wf_pos, "n_windows": wf_total},
        "reasons": reasons,
        "risk_policy": validation_payload.get("risk_policy"),
        "data": {"rows": len(df), "start": data_start, "end": data_end},
        "run_id": run_id,
        "validation_id": validation_id,
    }


# ---------------------------------------------------------------- register


def cmd_register(args: argparse.Namespace) -> int:
    """Register a strategy version into the lifecycle and walk it as far as
    the evidence allows. This is how the roster ever becomes non-empty:
    validate produces the verdict row, register turns the row into lifecycle.

    Params default to the validation row's own — what was validated is what
    gets registered, never a nearby variant. Anything short of a validated
    verdict row leaves the version in research and the output says exactly
    what the guard refused.
    """
    from trading.registry import TransitionRefused, register_version, roster, validate_and_promote

    spec = STRATEGIES.get(args.bot)
    if spec is None:
        raise SystemExit(f"unknown bot {args.bot!r}; choices: {sorted(STRATEGIES)}")

    app_engine = make_engine(args.app_db)
    init_schema(app_engine)
    app_sf = make_session_factory(app_engine)
    with app_sf() as session:
        validation = session.get(BacktestValidation, args.validation_id)
        if validation is None:
            raise SystemExit(f"validation row {args.validation_id} not found in {args.app_db}")
        params = json.loads(args.params) if args.params else json.loads(validation.params_json or "{}")
        universe = [s.strip().upper() for s in args.universe.split(",") if s.strip()] or [validation.symbol]
        val_risk = (json.loads(validation.validation_json or "{}") or {}).get("risk_policy") or {}
        reg_profile = args.risk_profile if args.risk_profile is not None else val_risk.get("risk_profile")
        reg_leverage = (
            args.leverage
            if args.leverage is not None
            else (val_risk.get("approved_leverage") if reg_profile is not None else None)
        )
        try:
            version = register_version(
                session,
                args.bot,
                spec["name"],
                spec["cls"],
                timeframe=args.timeframe or validation.timeframe,
                universe=universe,
                params=params,
                risk_profile=reg_profile,
                approved_leverage=reg_leverage,
            )
            states = []
            failure = None
            try:
                states = validate_and_promote(session, version.id, validation.id)
            except TransitionRefused as exc:
                failure = str(exc)
            session.commit()
        except TransitionRefused as exc:
            session.rollback()
            print(json.dumps({"registered": False, "reason": str(exc)}))
            return 1
        out = {
            "registered": True,
            "version_id": version.id,
            "bot": f"{args.bot}-v{version.version}",
            "state": states[-1].state if states else "research",
            "roster_size": len(roster(session)),
        }
        if failure:
            out["promotion_refused"] = failure
        print(json.dumps(out, indent=2))
        return 0 if states else 1
    app_engine.dispose()


def cmd_validate(args: argparse.Namespace) -> int:
    payload = validate_strategy(
        bot_key=args.bot,
        symbol=args.symbol,
        timeframe=args.timeframe,
        research_db=args.db,
        app_db=args.app_db,
        seed=args.seed,
        min_trades=args.min_trades,
        risk_profile=args.risk_profile,
        approved_leverage=args.leverage,
    )
    print(json.dumps(payload, indent=2, default=str))
    return 0 if payload["verdict"] == "validated" else 1


def cmd_validate_grid(args: argparse.Namespace) -> int:
    """Validate a small cartesian grid in one process.

    The per-cell measurement is still the ordinary validation gate; batching
    only avoids paying the native Nautilus import in every cell. Frames are
    explicitly released between cells because one Pi process must not retain
    a dozen market tapes at once.
    """
    bots = [x.strip() for x in args.bots.split(",") if x.strip()]
    symbols = [canonical_symbol(x.strip()) for x in args.symbols.split(",") if x.strip()]
    if not bots or not symbols:
        raise SystemExit("validate-grid requires at least one bot and symbol")
    unknown = sorted(set(bots) - set(STRATEGIES))
    if unknown:
        raise SystemExit(f"unknown bots {unknown!r}; choices: {sorted(STRATEGIES)}")
    timeframes = {}
    for item in args.bot_timeframe or []:
        try:
            bot, tf = item.split("=", 1)
        except ValueError as exc:
            raise SystemExit("--bot-timeframe entries must use bot=timeframe") from exc
        if bot not in STRATEGIES:
            raise SystemExit(f"unknown bot in --bot-timeframe: {bot!r}")
        timeframes[bot] = tf

    errors = 0
    for bot in bots:
        tf = timeframes.get(bot, args.timeframe)
        for symbol in symbols:
            try:
                payload = validate_strategy(
                    bot_key=bot,
                    symbol=symbol,
                    timeframe=tf,
                    research_db=args.db,
                    app_db=args.app_db,
                    seed=args.seed,
                    min_trades=args.min_trades,
                    risk_profile=args.risk_profile,
                    approved_leverage=args.leverage,
                )
                row = {
                    "bot": bot,
                    "symbol": payload["symbol"],
                    "timeframe": tf,
                    "verdict": payload["verdict"],
                    "trades": payload["trades"],
                    "validation_id": payload["validation_id"],
                }
            except (Exception, SystemExit) as exc:  # validate_core uses SystemExit for missing tapes
                errors += 1
                row = {"bot": bot, "symbol": symbol, "timeframe": tf, "error": str(exc)[:300]}
            print(json.dumps(row, default=str), flush=True)
            gc.collect()
    return 1 if errors else 0


def cmd_certify_tape(args) -> int:
    """Inspect a bounded interval without creating or updating either database."""
    path = Path(args.db).expanduser().resolve()
    if not path.is_file():
        raise SystemExit(f"research database not found: {path}")

    def boundary(value: str) -> int:
        try:
            stamp = pd.Timestamp(value)
            if pd.isna(stamp) or stamp.tzinfo is None or stamp != stamp.floor("h"):
                raise ValueError
            return int(stamp.value)
        except (ValueError, OverflowError) as exc:
            raise SystemExit("tape boundaries must be explicit, timezone-aware whole hours") from exc

    start, end = boundary(args.start), boundary(args.end)
    hour_ns = 3_600_000_000_000
    if not 0 < end - start <= 24 * hour_ns or start % hour_ns or end % hour_ns:
        raise SystemExit("tape window must span 1-24 whole UTC hours")
    if end > pd.Timestamp.now(tz="UTC").floor("h").value:
        raise SystemExit("tape window must contain only closed bars")

    # Do not use make_engine: its SQLite tuning is for a writer-owned WAL DB.
    engine = create_engine(f"sqlite:///{path.as_uri()}?mode=ro&uri=true")
    try:
        with make_session_factory(engine)() as session:
            report = certify_orderflow_event_tape(
                session, args.symbol, "1h", venue="hyperliquid", start_ns=start, end_ns=end,
            )
    finally:
        engine.dispose()
    print(json.dumps({"symbol": args.symbol, **report}, indent=2))
    return 0 if report["certified"] else 1


async def _official_candles(venue: str, symbol: str, interval: str, start: dt.datetime, end: dt.datetime) -> list[dict] | None:
    """The venue's own print for the window, or None where this tool has no source."""
    if venue == "hyperliquid":
        from trading.feeds.hyperliquid import fetch_candles

        coin = symbol if ":" in symbol else (symbol.upper().replace("USDT", "").replace("USD", "") or "BTC")
        return await fetch_candles(coin=coin, interval=interval, start=start, end=end)
    if venue in ("binance", "binance-usdm"):
        from trading.feeds.binance import fetch_klines

        market = "perp" if venue == "binance-usdm" else "spot"
        return await fetch_klines(symbol, interval, start=start, end=end, market=market)
    return None


def cmd_reconcile_candles(args) -> int:
    """Reconcile stored candles against each venue's official print, read-only.

    Every venue series found in the window is compared independently: gaps the
    venue printed but the store lacks, phantoms the venue never printed, and
    exact OHLC agreement on shared opens. Volume is venue truth but not part of
    exactness — downstream resampling legitimately rewrites it nowhere, so a
    mismatch there is reported as deviation, not counted in exact rows.
    """
    path = Path(args.db).expanduser().resolve()
    if not path.is_file():
        raise SystemExit(f"research database not found: {path}")
    tf_ms = TIMEFRAME_NS.get(args.timeframe)
    if tf_ms is None:
        raise SystemExit(f"unsupported timeframe {args.timeframe}")
    tf_ms //= 1_000_000
    end = dt.datetime.now(dt.UTC).replace(minute=0, second=0, microsecond=0)
    start = end - dt.timedelta(days=args.days)
    end_ms, start_ms = int(end.timestamp() * 1000), int(start.timestamp() * 1000)

    engine = create_engine(f"sqlite:///{path.as_uri()}?mode=ro&uri=true")
    try:
        with make_session_factory(engine)() as session:
            rows = session.execute(
                text(
                    "SELECT venue, open_time, open, high, low, close, volume FROM candles"
                    " WHERE symbol = :symbol AND timeframe = :tf"
                    " AND open_time >= :start AND open_time < :end ORDER BY venue, open_time"
                ),
                {"symbol": canonical_symbol(args.symbol), "tf": args.timeframe,
                 "start": str(start), "end": str(end)},
            ).fetchall()
    finally:
        engine.dispose()

    stored: dict[str, dict[int, dict]] = {}
    for venue, open_time, o, h, lo, c, v in rows:
        stamp = pd.Timestamp(open_time)
        if stamp.tzinfo is None:
            stamp = stamp.tz_localize("UTC")
        stored.setdefault(venue, {})[int(stamp.value // 1_000_000)] = {
            "o": float(o), "h": float(h), "l": float(lo), "c": float(c), "v": float(v),
        }

    if not stored:
        print(json.dumps({"symbol": args.symbol, "reconciled": False, "error": "no stored candles in window"}))
        return 1

    reports = []
    all_ok = True
    for venue, series in sorted(stored.items()):
        official_rows = asyncio.run(_official_candles(venue, canonical_symbol(args.symbol), args.timeframe, start, end))
        if official_rows is None:
            reports.append({"venue": venue, "skipped": f"no official source for {venue}"})
            continue
        official: dict[int, dict] = {}
        for row in official_rows:
            stamp = pd.Timestamp(row["open_time"])
            if stamp.tzinfo is None:
                stamp = stamp.tz_localize("UTC")
            opened_ms = int(stamp.value // 1_000_000)
            if opened_ms + tf_ms <= end_ms and opened_ms >= start_ms:
                official[opened_ms] = {"o": float(row["open"]), "h": float(row["high"]),
                                       "l": float(row["low"]), "c": float(row["close"]), "v": float(row["volume"])}
        off_t, pi_t = set(official), set(series)
        shared = sorted(off_t & pi_t)
        missing = sorted(off_t - pi_t)
        phantom = sorted(pi_t - off_t)

        def hour(t_ms: int) -> str:
            return dt.datetime.fromtimestamp(t_ms / 1000, dt.UTC).strftime("%m-%d %H:%M")

        exact = sum(1 for t in shared if all(abs(series[t][k] - official[t][k]) < 1e-9 for k in "ohlc"))
        close_dev = [abs(series[t]["c"] - official[t]["c"]) / official[t]["c"] for t in shared if official[t]["c"]]
        report = {
            "venue": venue,
            "window": f"{start:%Y-%m-%d %H:%M}Z … {end:%Y-%m-%d %H:%M}Z",
            "official_count": len(off_t), "stored_count": len(pi_t), "shared": len(shared),
            "missing": len(missing), "phantom": len(phantom),
            "missing_hours": [hour(t) for t in missing[:10]],
            "phantom_hours": [hour(t) for t in phantom[:10]],
            "ohlc_exact_pct": round(100 * exact / len(shared), 2) if shared else 0.0,
            "close_dev_max_bps": round(10_000 * max(close_dev), 3) if close_dev else 0.0,
        }
        report["reconciled"] = not missing and not phantom and len(shared) > 0 and exact == len(shared)
        all_ok = all_ok and report["reconciled"]
        reports.append(report)

    print(json.dumps({"symbol": canonical_symbol(args.symbol), "timeframe": args.timeframe,
                      "reconciled": all_ok, "series": reports}, indent=2))
    return 0 if all_ok else 1


def cmd_repair_orderflow_signed(args) -> int:
    """Re-aggregate signed flow from the certified event tape for bars that lack it.

    Bars written while the live tick capture was interrupted carry NULL signed
    fields — the design forbids inferring flow from candles, so they stay holes
    forever unless the stored event tape can re-derive them. Re-aggregation
    from measured events is not inference: it is the same evidence the live
    path would have written, recomputed. The gate is strict — a bar is
    repaired only when its one-hour tape certifies complete (exact trade-count
    match, volume tolerance, price range) against the official candle, the
    same standard certify-tradflow-tape applies. Partial or absent tapes stay
    NULL, honestly.
    """
    path = Path(args.db).expanduser().resolve()
    if not path.is_file():
        raise SystemExit(f"research database not found: {path}")
    interval_ns = TIMEFRAME_NS.get(args.timeframe)
    if interval_ns is None:
        raise SystemExit(f"unsupported timeframe {args.timeframe}")

    if args.days < 0:
        raise SystemExit("--days must be non-negative")
    mode = "ro" if args.dry_run else "rw"
    engine = create_engine(f"sqlite:///{path.as_uri()}?mode={mode}&uri=true")
    now = dt.datetime.now(dt.UTC).replace(tzinfo=None)
    cutoff = now - dt.timedelta(microseconds=interval_ns // 1000)
    repaired, skipped, candidates = 0, 0, 0
    try:
        with make_session_factory(engine)() as session:
            q = (
                select(OrderFlowBar)
                .where(
                    OrderFlowBar.symbol == canonical_symbol(args.symbol),
                    OrderFlowBar.timeframe == args.timeframe,
                    OrderFlowBar.venue == "hyperliquid",
                    OrderFlowBar.instrument_type == "perp",
                    OrderFlowBar.open_time <= cutoff,
                    OrderFlowBar.signed_volume.is_(None),
                    OrderFlowBar.buy_volume.is_(None),
                    OrderFlowBar.sell_volume.is_(None),
                    OrderFlowBar.signed_coverage.is_(None),
                    OrderFlowBar.trade_count > 0,
                    OrderFlowBar.volume > 0,
                )
                .order_by(OrderFlowBar.open_time)
            )
            if args.days:
                since = now - dt.timedelta(days=args.days)
                q = q.where(OrderFlowBar.open_time >= since)
            ids = session.scalars(q.with_only_columns(OrderFlowBar.id)).all()
            candidates = len(ids)
            session.rollback()
            for bar_id in ids:
                # SQLite legacy mode does not start a snapshot for SELECT.
                # Certify and aggregate the same snapshot, then release it
                # before the next bar. A concurrent writer wins on conflict.
                session.execute(text("BEGIN"))
                bar = session.scalar(q.where(OrderFlowBar.id == bar_id))
                if bar is None:
                    session.rollback()
                    skipped += 1
                    continue
                open_ns = int(pd.Timestamp(bar.open_time).value)
                report = certify_orderflow_event_tape(
                    session, bar.symbol, args.timeframe, venue="hyperliquid",
                    start_ns=open_ns, end_ns=open_ns + interval_ns,
                )
                if not report["certified"]:
                    session.rollback()
                    skipped += 1
                    continue
                events = load_orderflow_events_df(
                    session, bar.symbol, venue="hyperliquid",
                    start_ns=open_ns, end_ns=open_ns + interval_ns, event_type="trade",
                )
                if (events.empty or not events["side"].isin(["buyer", "seller"]).all()
                        or not np.isfinite(events[["price", "size"]]).all().all()
                        or (events[["price", "size"]] <= 0).any().any()):
                    session.rollback()
                    skipped += 1
                    continue
                buy = float(events.loc[events["side"] == "buyer", "size"].sum())
                sell = float(events.loc[events["side"] == "seller", "size"].sum())
                coverage = (buy + sell) / bar.volume
                if not 0.999999 <= coverage <= 1.000001:
                    session.rollback()
                    skipped += 1
                    continue
                if args.dry_run:
                    session.rollback()
                else:
                    bar.buy_volume = buy
                    bar.sell_volume = sell
                    bar.signed_volume = buy - sell
                    bar.signed_coverage = coverage
                    bar.source = "hyperliquid_certified:trades"
                    session.commit()
                repaired += 1
    finally:
        engine.dispose()

    print(json.dumps({
        "symbol": canonical_symbol(args.symbol), "timeframe": args.timeframe,
        "candidates": candidates, "repaired": 0 if args.dry_run else repaired,
        "would_repair": repaired, "skipped_uncertified": skipped,
        "dry_run": bool(args.dry_run),
    }))
    return 0


def cmd_migrate(args: argparse.Namespace) -> int:
    """Apply the research store's idempotent schema migration."""
    engine = make_engine(args.db)
    init_schema(engine)
    engine.dispose()
    print(json.dumps({"migrated": True, "db": args.db}))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="trading.research", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_migrate = sub.add_parser("migrate", help="apply the research database's idempotent schema migration")
    p_migrate.add_argument("--db", default=DEFAULT_RESEARCH_DB, help="research candle store (never data.db)")
    p_migrate.set_defaults(fn=cmd_migrate)

    p_ing = sub.add_parser("ingest", help="backfill candles into the research database")
    p_ing.add_argument("--symbol", default="BTCUSDT")
    p_ing.add_argument("--timeframe", default="4h")
    p_ing.add_argument("--market", default="perp", choices=["perp", "spot"],
                       help="binance instrument — perp is the trading truth (the desk trades perps); spot exists for comparison research only")
    p_ing.add_argument("--days", type=int, default=365)
    p_ing.add_argument("--db", default=DEFAULT_RESEARCH_DB, help="candle store (never data.db)")
    p_ing.set_defaults(fn=cmd_ingest)

    p_fund = sub.add_parser("ingest-funding", help="backfill funding-rate history into the research database")
    p_fund.add_argument("--symbol", required=True)
    p_fund.add_argument("--days", type=int, default=365)
    p_fund.add_argument("--db", default=DEFAULT_RESEARCH_DB)
    p_fund.set_defaults(fn=cmd_ingest_funding)

    p_yf = sub.add_parser("ingest-yahoo", help="backfill stocks/indexes/metals via Yahoo Finance")
    p_yf.add_argument("--symbol", required=True)
    p_yf.add_argument("--timeframe", default="1h")
    p_yf.add_argument("--days", type=int, default=729)
    p_yf.add_argument("--db", default=DEFAULT_RESEARCH_DB)
    p_yf.set_defaults(fn=cmd_ingest_yahoo)

    p_cx = sub.add_parser("ingest-ccxt", help="multi-venue crypto ingestion through ccxt")
    p_cx.add_argument("--symbol", required=True, help="ccxt unified symbol, e.g. BTC/USDT:USDT")
    p_cx.add_argument("--venue", default="binanceusdm")
    p_cx.add_argument("--timeframe", default="1h")
    p_cx.add_argument("--days", type=int, default=365)
    p_cx.add_argument("--db", default=DEFAULT_RESEARCH_DB)
    p_cx.set_defaults(fn=cmd_ingest_ccxt)

    p_pred = sub.add_parser("predict", help="forward-return prediction for one symbol (F9 artifact)")
    p_pred.add_argument("--symbol", required=True)
    p_pred.add_argument("--timeframe", default="1h")
    p_pred.add_argument("--db", default=DEFAULT_RESEARCH_DB)
    p_pred.add_argument("--rolling", action="store_true", help="use the F12 rolling-regime artifact instead of the frozen F9 one")
    p_pred.set_defaults(fn=cmd_predict)

    p_val = sub.add_parser("validate", help="backtest + validation gate + verdict row")
    p_val.add_argument("--bot", required=True, choices=sorted(STRATEGIES))
    p_val.add_argument("--symbol", default="BTCUSDT")
    p_val.add_argument("--timeframe", default="4h")
    p_val.add_argument("--db", default=DEFAULT_RESEARCH_DB, help="candle store the backtest reads")
    p_val.add_argument("--app-db", default=DEFAULT_APP_DB, help="database the verdict rows land in")
    p_val.add_argument("--seed", type=int, default=DEFAULT_SEED)
    p_val.add_argument("--min-trades", type=int, default=MIN_TRADES)
    p_val.add_argument("--risk-profile", choices=PROFILE_ORDER, default=None,
                       help="asset-class risk budget profile (default: unprofiled BTConfig defaults)")
    p_val.add_argument("--leverage", type=float, default=None,
                       help="approved modest leverage within the chosen risk profile")
    p_val.set_defaults(fn=cmd_validate)

    p_grid = sub.add_parser("validate-grid", help="run a bot-by-symbol validation grid in one process")
    p_grid.add_argument("--bots", default=",".join(sorted(STRATEGIES)), help="comma-separated bot keys")
    p_grid.add_argument("--symbols", default="BTCUSDT,ETHUSDT,SOLUSDT")
    p_grid.add_argument("--timeframe", default="4h")
    p_grid.add_argument("--bot-timeframe", action="append", default=[],
                        help="per-bot override as bot=timeframe; may be repeated")
    p_grid.add_argument("--db", default=DEFAULT_RESEARCH_DB, help="candle store the backtests read")
    p_grid.add_argument("--app-db", default=DEFAULT_APP_DB, help="database the verdict rows land in")
    p_grid.add_argument("--seed", type=int, default=DEFAULT_SEED)
    p_grid.add_argument("--min-trades", type=int, default=MIN_TRADES)
    p_grid.add_argument("--risk-profile", choices=PROFILE_ORDER, default=None)
    p_grid.add_argument("--leverage", type=float, default=None)
    p_grid.set_defaults(fn=cmd_validate_grid)

    p_tape = sub.add_parser("certify-tradflow-tape", help="check a stored 1-24h tape window read-only")
    p_tape.add_argument("--symbol", required=True, choices=("xyz:GOLD", "xyz:SILVER", "xyz:XYZ100"))
    p_tape.add_argument("--db", required=True, help="path to the research SQLite database")
    p_tape.add_argument("--start", required=True, help="inclusive whole hour with timezone")
    p_tape.add_argument("--end", required=True, help="exclusive whole hour with timezone")
    p_tape.set_defaults(fn=cmd_certify_tape)

    p_rec = sub.add_parser(
        "reconcile-candles",
        help="reconcile stored candles against the venue's official print, read-only",
    )
    p_rec.add_argument("--symbol", required=True)
    p_rec.add_argument("--timeframe", default="1h")
    p_rec.add_argument("--days", type=int, default=4, help="trailing window length in days, ending at the current hour")
    p_rec.add_argument("--db", required=True, help="path to the research SQLite database")
    p_rec.set_defaults(fn=cmd_reconcile_candles)

    p_rep = sub.add_parser(
        "repair-orderflow-signed",
        help="re-aggregate signed flow from the certified event tape for bars that lack it",
    )
    p_rep.add_argument("--symbol", required=True)
    p_rep.add_argument("--timeframe", default="1h")
    p_rep.add_argument("--days", type=int, default=0, help="limit to bars newer than N days; 0 means all")
    p_rep.add_argument("--dry-run", action="store_true", help="report what would change without writing")
    p_rep.add_argument("--db", required=True, help="path to the research SQLite database")
    p_rep.set_defaults(fn=cmd_repair_orderflow_signed)

    p_reg = sub.add_parser(
        "register",
        help="register a validated strategy version into the lifecycle registry",
    )
    p_reg.add_argument("--bot", required=True, choices=sorted(STRATEGIES))
    p_reg.add_argument("--validation-id", type=int, required=True,
                       help="the backtest_validations row this registration stands on")
    p_reg.add_argument("--timeframe", default=None, help="defaults to the validation row's")
    p_reg.add_argument("--universe", default="", help="comma-separated symbols; defaults to the validation row's symbol")
    p_reg.add_argument("--params", default=None, help="JSON object; defaults to the validation row's own params")
    p_reg.add_argument("--risk-profile", choices=PROFILE_ORDER, default=None,
                       help="defaults to the validation row's risk profile")
    p_reg.add_argument("--leverage", type=float, default=None,
                       help="defaults to the validation row's approved leverage")
    p_reg.add_argument("--app-db", default=DEFAULT_APP_DB, help="database the lifecycle rows land in")
    p_reg.set_defaults(fn=cmd_register)

    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
