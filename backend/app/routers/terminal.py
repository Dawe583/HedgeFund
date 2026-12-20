"""Read-only terminal evidence surface.

T0 exposes the frozen synthetic fixture pack. T1 adds canonical identity
resolution and an honestly aligned comparison read model over that pack plus a
real Hyperliquid replay slice; T2 adds read-only geospatial scene
catalogue/render endpoints. A missing replay cache is built once on demand from
keyless public history, then replayed locally; absent bars stay unknown instead
of becoming invented intersections.
"""

from __future__ import annotations

import copy
import datetime as dt
import hashlib
import json
import math
import os
import re
import statistics
import threading
import time
from pathlib import Path
from typing import Iterable

from datetime import date

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response

from app import market
from app.geospatial.catalogue import AOI, SceneCatalogue, SceneCompare, bbox_aoi, compare_scenes_for_aoi, get_aoi, search_scenes_for_aoi
from app.geospatial.geocode import GeocodeResult, search_places
from app.geospatial.render import render_scene
from app.terminal_scene_market import SceneMarketLink, build_scene_market_link
from app.schemas_terminal import (
    AlignedComparisonPoint,
    AlignedComparisonSeries,
    ComparisonAlignment,
    ComparisonBar,
    ComparisonMetrics,
    ComparisonSet,
    FundamentalFact,
    Instrument,
    InstrumentResolution,
    MacroHistory,
    MacroObservation,
    MacroSeries,
    ProviderSymbol,
    TERMINAL_CONTRACT_VERSION,
    TerminalBarSeries,
    TerminalComparison,
    TerminalFixturePack,
    TerminalFundamentals,
    TerminalMacroReplayPack,
    TerminalMarketReplayPack,
    TerminalProvenance,
    TerminalQuery,
)

router = APIRouter(tags=["terminal"])

FIXTURE_PATH = (
    Path(__file__).resolve().parents[3] / "fixtures" / "terminal" / "t0-contracts.json"
)
REAL_REPLAY_PATH = (
    Path(__file__).resolve().parents[3] / "fixtures" / "terminal" / "hyperliquid-real-replay.local.json"
)
MACRO_REPLAY_PATH = (
    Path(__file__).resolve().parents[3] / "fixtures" / "terminal" / "fred-macro-replay.local.json"
)


def load_fixture_pack() -> TerminalFixturePack:
    return TerminalFixturePack.model_validate(json.loads(FIXTURE_PATH.read_text(encoding="utf-8")))


def _owner_replay_path(env_var: str, default: Path) -> Path:
    return Path(os.getenv(env_var, str(default))).expanduser()


class ReplayBuildError(RuntimeError):
    """The keyless public replay cache could not be built locally."""


_REPLAY_BUILD_LOCK = threading.Lock()
_REPLAY_BUILD_RETRY_AFTER: dict[str, tuple[float, str]] = {}
REPLAY_BUILD_RETRY_SECONDS = 300


def build_market_replay_cache(path: Path) -> None:
    from scripts.build_hyperliquid_replay import DEFAULT_SYMBOLS, write_pack

    write_pack(path, list(DEFAULT_SYMBOLS), 30)


def build_macro_replay_cache(path: Path) -> None:
    from scripts.build_macro_replay import write_pack

    write_pack(path)


def _replay_autobuild_enabled() -> bool:
    return os.getenv("TERMINAL_REPLAY_AUTOBUILD", "1").strip().lower() not in {"0", "false", "no"}


def _build_replay_cache(path: Path, builder) -> None:
    key = str(path)
    now = time.monotonic()
    retry_after, cached_error = _REPLAY_BUILD_RETRY_AFTER.get(key, (0.0, ""))
    if now < retry_after:
        raise ReplayBuildError(cached_error)
    if not _replay_autobuild_enabled():
        raise ReplayBuildError("automatic public replay builds are disabled")
    with _REPLAY_BUILD_LOCK:
        if path.exists():
            return
        retry_after, cached_error = _REPLAY_BUILD_RETRY_AFTER.get(key, (0.0, ""))
        if time.monotonic() < retry_after:
            raise ReplayBuildError(cached_error)
        try:
            builder(path)
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
            _REPLAY_BUILD_RETRY_AFTER[key] = (time.monotonic() + REPLAY_BUILD_RETRY_SECONDS, error)
            raise ReplayBuildError(error) from exc
        _REPLAY_BUILD_RETRY_AFTER.pop(key, None)


def _load_replay_pack(path: Path, model, builder, *, strict: bool, error_sink: list[ReplayBuildError] | None = None):
    if not path.exists():
        try:
            _build_replay_cache(path, builder)
        except ReplayBuildError as exc:
            if error_sink is not None:
                error_sink.append(exc)
            if strict:
                raise
            return None
    return model.model_validate(json.loads(path.read_text(encoding="utf-8")))


def load_real_replay(*, strict: bool = False, error_sink: list[ReplayBuildError] | None = None) -> TerminalMarketReplayPack | None:
    path = _owner_replay_path("TERMINAL_MARKET_REPLAY_PATH", REAL_REPLAY_PATH)
    return _load_replay_pack(path, TerminalMarketReplayPack, build_market_replay_cache, strict=strict, error_sink=error_sink)


def load_macro_replay(*, strict: bool = False, error_sink: list[ReplayBuildError] | None = None) -> TerminalMacroReplayPack | None:
    path = _owner_replay_path("TERMINAL_MACRO_REPLAY_PATH", MACRO_REPLAY_PATH)
    return _load_replay_pack(path, TerminalMacroReplayPack, build_macro_replay_cache, strict=strict, error_sink=error_sink)


def load_universe() -> tuple[list[Instrument], list[TerminalBarSeries], ReplayBuildError | None]:
    pack = load_fixture_pack()
    errors: list[ReplayBuildError] = []
    replay = load_real_replay(error_sink=errors)
    error = errors[0] if errors else None
    if replay is None:
        return pack.instruments, pack.bar_series, error
    return [*pack.instruments, *replay.instruments], [*pack.bar_series, *replay.bar_series], error


def load_macro_universe() -> tuple[list[MacroSeries], list[MacroObservation], ReplayBuildError | None]:
    pack = load_fixture_pack()
    errors: list[ReplayBuildError] = []
    replay = load_macro_replay(error_sink=errors)
    error = errors[0] if errors else None
    if replay is None:
        return pack.macro_series, pack.macro_observations, error
    return [*pack.macro_series, *replay.macro_series], [*pack.macro_observations, *replay.macro_observations], error



def replay_pack_name(replay) -> str | None:
    return replay.replay_pack if replay is not None else None

def resolver_read_provenance(endpoint: str, parameters: dict) -> TerminalProvenance:
    now = dt.datetime.now(dt.timezone.utc)
    return TerminalProvenance(
        source="terminal-identity-resolver",
        provider="terminal",
        license="not-applicable",
        access_tier="public",
        query=TerminalQuery(endpoint=endpoint, parameters=parameters),
        ingestion_time=now,
        first_known_time=now,
    )


def normalize_spelling(value: str) -> str:
    return "".join(value.upper().split())


def is_public_market_replay_spelling(query: str) -> bool:
    from scripts.build_hyperliquid_replay import DEFAULT_SYMBOLS

    wanted = normalize_spelling(query)
    for symbol in DEFAULT_SYMBOLS:
        leaf = symbol.split(":", 1)[1]
        spellings = {
            symbol,
            f"xyz:{symbol}",
            f"instrument:hyperliquid:{leaf.lower().replace('_', '-')}",
            f"Hyperliquid {leaf} perpetual",
        }
        if wanted in {normalize_spelling(item) for item in spellings}:
            return True
    return False


def is_public_macro_replay_spelling(query: str) -> bool:
    from scripts.build_macro_replay import SERIES

    wanted = normalize_spelling(query)
    for provider_series_id, (title, _units) in SERIES.items():
        spellings = {
            provider_series_id,
            f"macro:fred:{provider_series_id.lower()}",
            f"fred:{provider_series_id}",
            title,
        }
        if wanted in {normalize_spelling(item) for item in spellings}:
            return True
    return False


def raise_market_replay_unavailable(error: ReplayBuildError | None, spellings: Iterable[str]) -> None:
    if error is not None and any(is_public_market_replay_spelling(spelling) for spelling in spellings):
        raise HTTPException(status_code=503, detail=f"Hyperliquid public replay is unavailable: {error}")


def raise_macro_replay_unavailable(error: ReplayBuildError | None, spellings: Iterable[str]) -> None:
    if error is not None and any(is_public_macro_replay_spelling(spelling) for spelling in spellings):
        raise HTTPException(status_code=503, detail=f"FRED public macro replay is unavailable: {error}")


def exact_matches(instruments: list[Instrument], query: str) -> list[tuple[Instrument, ProviderSymbol | None, float]]:
    wanted = normalize_spelling(query)
    matches: list[tuple[Instrument, ProviderSymbol | None, float]] = []
    for instrument in instruments:
        confidence = instrument.identity_confidence
        matched_symbol: ProviderSymbol | None = None
        direct_match = wanted in {
            normalize_spelling(instrument.instrument_id),
            normalize_spelling(instrument.canonical_symbol),
        } or bool(
            instrument.display_name and wanted == normalize_spelling(instrument.display_name)
        )
        if not direct_match:
            for provider_symbol in instrument.provider_symbols:
                spellings = {normalize_spelling(provider_symbol.symbol)}
                if provider_symbol.venue:
                    spellings.add(normalize_spelling(f"{provider_symbol.venue}:{provider_symbol.symbol}"))
                if wanted in spellings:
                    matched_symbol = provider_symbol
                    confidence *= provider_symbol.confidence
                    break
            else:
                continue
        matches.append((instrument, matched_symbol, confidence))
    return matches


def resolve_instrument(instruments: list[Instrument], query: str) -> InstrumentResolution:
    endpoint = "terminal://t1/identity-resolution"
    parameters = {"query": query}
    matches = exact_matches(instruments, query)
    provenance = resolver_read_provenance(endpoint, parameters)
    if len(matches) == 1:
        instrument, matched_symbol, confidence = matches[0]
        provenance = copy.deepcopy(instrument.provenance)
        provenance.source = "terminal-identity-resolver"
        provenance.query = TerminalQuery(endpoint=endpoint, parameters=parameters)
        return InstrumentResolution(
            schema_version=TERMINAL_CONTRACT_VERSION,
            query=query,
            status="resolved",
            instrument=instrument,
            matched_provider_symbol=matched_symbol,
            candidate_instrument_ids=[instrument.instrument_id],
            confidence=confidence,
            reason=None,
            provenance=provenance,
        )
    if len(matches) > 1:
        return InstrumentResolution(
            schema_version=TERMINAL_CONTRACT_VERSION,
            query=query,
            status="ambiguous",
            candidate_instrument_ids=[instrument.instrument_id for instrument, _, _ in matches],
            confidence=max(confidence for _, _, confidence in matches),
            reason="The spelling matches more than one canonical instrument exactly.",
            provenance=provenance,
        )
    return InstrumentResolution(
        schema_version=TERMINAL_CONTRACT_VERSION,
        query=query,
        status="unknown",
        candidate_instrument_ids=[],
        confidence=0.0,
        reason="No canonical instrument or provider spelling matches exactly.",
        provenance=provenance,
    )


def split_spellings(value: str) -> list[str]:
    spellings = []
    seen = set()
    for part in value.split(","):
        spelling = part.strip()
        key = normalize_spelling(spelling)
        if spelling and key not in seen:
            seen.add(key)
            spellings.append(spelling)
    return spellings


def exact_macro_matches(series_list: list[MacroSeries], query: str) -> list[MacroSeries]:
    wanted = normalize_spelling(query)
    matches = []
    for series in series_list:
        provider = series.provenance.provider
        spellings = {
            normalize_spelling(series.series_id),
            normalize_spelling(series.provider_series_id),
            normalize_spelling(series.title),
            normalize_spelling(f"{provider}:{series.provider_series_id}"),
        }
        if wanted in spellings:
            matches.append(series)
    return matches


def resolve_macro_series_or_422(series_list: list[MacroSeries], query: str) -> MacroSeries:
    matches = exact_macro_matches(series_list, query)
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        raise HTTPException(status_code=422, detail=f"Ambiguous macro series spelling: {query}")
    raise HTTPException(status_code=422, detail=f"Unresolved macro series spelling: {query}")


def macro_history_provenance(
    series: MacroSeries,
    observations: list[MacroObservation],
    endpoint: str,
    parameters: dict,
) -> TerminalProvenance:
    provenances = [series.provenance, *[point.provenance for point in observations]]

    def shared(values: list[str]) -> str:
        return values[0] if all(value == values[0] for value in values) else "mixed"

    def optional_time(name: str):
        values = [getattr(provenance, name) for provenance in provenances]
        return max(values) if all(value is not None for value in values) else None

    return TerminalProvenance(
        source="terminal-macro-history",
        provider=shared([provenance.provider for provenance in provenances]),
        license=shared([provenance.license for provenance in provenances]),
        access_tier=provenances[0].access_tier
        if all(provenance.access_tier == provenances[0].access_tier for provenance in provenances)
        else "unknown",
        query=TerminalQuery(endpoint=endpoint, parameters=parameters),
        publication_time=optional_time("publication_time"),
        availability_time=optional_time("availability_time"),
        ingestion_time=max(provenance.ingestion_time for provenance in provenances),
        first_known_time=max(provenance.first_known_time for provenance in provenances),
    )


def build_macro_history(
    series: MacroSeries,
    observations: list[MacroObservation],
    start_time: dt.datetime | None,
    end_time: dt.datetime | None,
    endpoint: str,
    parameters: dict,
) -> MacroHistory:
    points = [point for point in observations if point.series_id == series.series_id]
    if start_time is not None:
        points = [point for point in points if point.observation_time >= start_time]
    if end_time is not None:
        points = [point for point in points if point.observation_time <= end_time]
    points = sorted(points, key=lambda point: point.observation_time)
    return MacroHistory(
        schema_version=TERMINAL_CONTRACT_VERSION,
        series=series,
        observations=points,
        requested_start_time=start_time,
        requested_end_time=end_time,
        provenance=macro_history_provenance(series, points, endpoint, parameters),
    )


def comparison_day(value: dt.datetime) -> dt.datetime:
    return dt.datetime.combine(value.astimezone(dt.UTC).date(), dt.time.min, tzinfo=dt.UTC)


def bars_by_day(series: TerminalBarSeries) -> dict[dt.datetime, ComparisonBar]:
    return {comparison_day(bar.time): bar for bar in series.bars}


def consecutive_returns(points: list[AlignedComparisonPoint]) -> list[float]:
    returns: list[float] = []
    for previous, current in zip(points, points[1:]):
        if previous.close is not None and current.close is not None:
            returns.append(current.close / previous.close - 1.0)
    return returns


def annualization_sessions(calendar: str | None, points: list[AlignedComparisonPoint]) -> int:
    if calendar is not None and "24x7" in calendar.lower():
        return 365
    valid = [point for point in points if point.close is not None]
    return 365 if any(point.time.weekday() >= 5 for point in valid) else 252


def comparison_metrics(points: list[AlignedComparisonPoint], calendar: str | None = None) -> ComparisonMetrics:
    valid = [point for point in points if point.close is not None]
    if len(valid) < 2:
        return ComparisonMetrics(
            average_volume=statistics.fmean([p.volume for p in valid if p.volume is not None])
            if any(p.volume is not None for p in valid)
            else None
        )

    total_return = valid[-1].close / valid[0].close - 1.0 if valid[0].close else None
    returns = consecutive_returns(points)
    sessions_per_year = annualization_sessions(calendar, points)
    volatility = statistics.stdev(returns) * math.sqrt(sessions_per_year) if len(returns) >= 2 else None

    peak = valid[0].close
    max_drawdown = 0.0
    for point in valid[1:]:
        peak = max(peak, point.close)
        max_drawdown = max(max_drawdown, (peak - point.close) / peak)

    volumes = [point.volume for point in valid if point.volume is not None]
    return ComparisonMetrics(
        total_return=total_return,
        max_drawdown=max_drawdown,
        annualized_volatility=volatility,
        average_volume=statistics.fmean(volumes) if volumes else None,
    )


def align_series(series: TerminalBarSeries, times: Iterable[dt.datetime], calendar: str | None = None) -> AlignedComparisonSeries:
    by_time = bars_by_day(series)
    ordered_times = list(times)
    first_close = next((by_time[time].close for time in ordered_times if time in by_time), None)
    points: list[AlignedComparisonPoint] = []
    unknown_times = []
    for time in ordered_times:
        bar = by_time.get(time)
        if bar is None:
            unknown_times.append(time)
            points.append(AlignedComparisonPoint(time=time))
            continue
        points.append(
            AlignedComparisonPoint(
                time=time,
                close=bar.close,
                normalized_close=bar.close / first_close if first_close else None,
                period_return=None,
                volume=bar.volume,
            )
        )
    for previous, current in zip(points, points[1:]):
        if previous.close is not None and current.close is not None:
            current.period_return = current.close / previous.close - 1.0
    return AlignedComparisonSeries(
        schema_version=TERMINAL_CONTRACT_VERSION,
        instrument_id=series.instrument_id,
        points=points,
        metrics=comparison_metrics(points, calendar),
        unknown_times=unknown_times,
    )


def comparison_read_provenance(
    inputs: list[TerminalBarSeries], endpoint: str, parameters: dict
) -> TerminalProvenance:
    provenances = [series.provenance for series in inputs]

    def shared(values: list[str]) -> str:
        return values[0] if all(value == values[0] for value in values) else "mixed"

    def optional_time(name: str):
        values = [getattr(provenance, name) for provenance in provenances]
        return max(values) if all(value is not None for value in values) else None

    revisions = [provenance.revision for provenance in provenances]
    revision_times = [provenance.revision_time for provenance in provenances]
    return TerminalProvenance(
        source="terminal-comparison",
        provider=shared([provenance.provider for provenance in provenances]),
        license=shared([provenance.license for provenance in provenances]),
        access_tier=provenances[0].access_tier
        if all(provenance.access_tier == provenances[0].access_tier for provenance in provenances)
        else "unknown",
        query=TerminalQuery(endpoint=endpoint, parameters=parameters),
        revision=revisions[0] if all(value == revisions[0] for value in revisions) else None,
        publication_time=optional_time("publication_time"),
        availability_time=optional_time("availability_time"),
        ingestion_time=max(provenance.ingestion_time for provenance in provenances),
        first_known_time=max(provenance.first_known_time for provenance in provenances),
        revision_time=revision_times[0] if all(value == revision_times[0] for value in revision_times) else None,
    )


FUNDAMENTAL_SCANNER_URL = "https://scanner.tradingview.com/america/scan"
FUNDAMENTAL_METRICS = {
    "market_cap": ("marketCap", "instant", "currency", None),
    "price_earnings_ttm": ("pe", "ratio", "ratio", "TTM"),
    "dividend_yield_current": ("dividendYieldPercent", "ratio", "percent", "current"),
    "beta_1_year": ("beta", "ratio", "ratio", "1Y"),
    "shares_outstanding": ("sharesOutstanding", "instant", "shares", None),
}



def screener_instrument(symbol: str, exchange: str, now: dt.datetime) -> tuple[Instrument, ProviderSymbol, str]:
    ticker_exchange = market._tv_to_exchange(exchange)
    provider_spelling = f"{ticker_exchange}:{symbol}"
    instrument_id = market.terminal_us_equity_instrument_id(symbol, ticker_exchange)
    provenance = TerminalProvenance(
        source="terminal-fundamentals",
        provider="tradingview",
        license="unknown",
        access_tier="public",
        query=TerminalQuery(
            endpoint=FUNDAMENTAL_SCANNER_URL,
            parameters={"tickers": [provider_spelling], "columns": market.TV_FUNDAMENTAL_COLUMNS},
        ),
        ingestion_time=now,
        first_known_time=now,
    )
    provider_symbol = ProviderSymbol(
        provider="tradingview",
        symbol=provider_spelling,
        venue="america",
        confidence=0.9,
    )
    return (
        Instrument(
            schema_version=TERMINAL_CONTRACT_VERSION,
            instrument_id=instrument_id,
            canonical_symbol=provider_spelling,
            display_name=None,
            asset_class="equity",
            currency="USD",
            exchange=ticker_exchange,
            venue="america",
            calendar="us-equity-calendar",
            market_timezone="America/New_York",
            provider_symbols=[provider_symbol],
            identity_confidence=0.9,
            provenance=provenance,
        ),
        provider_symbol,
        provider_spelling,
    )


@router.get("/api/terminal/fundamentals", response_model=TerminalFundamentals)
def read_terminal_fundamentals(
    symbol: str = Query(min_length=1, max_length=20),
    exchange: str = Query(default="NASDAQ", max_length=30),
) -> TerminalFundamentals:
    """W08: a screener-selected US equity's provider facts with exact lineage."""
    symbol = symbol.strip().upper()
    exchange = exchange.strip().upper() or "NASDAQ"
    if not re.fullmatch(r"[A-Z0-9][A-Z0-9.-]{0,19}", symbol):
        raise HTTPException(status_code=422, detail="Unsupported US equity symbol spelling.")
    observed_at = dt.datetime.now(dt.timezone.utc)
    instrument, provider_symbol, provider_spelling = screener_instrument(symbol, exchange, observed_at)
    try:
        rows = market._fetch_tv_fundamentals([{"symbol": symbol, "exchange": exchange}])
    except market.ProviderError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    row = rows.get(symbol)
    if row is None:
        raise HTTPException(status_code=404, detail=f"TradingView has no fundamental row for {provider_spelling}.")

    query = TerminalQuery(
        endpoint=FUNDAMENTAL_SCANNER_URL,
        parameters={"tickers": [provider_spelling], "columns": market.TV_FUNDAMENTAL_COLUMNS},
    )
    facts: list[FundamentalFact] = []
    currency = row.get("fundamentalCurrency") or "USD"
    for metric, (key, period_type, unit, fiscal_period) in FUNDAMENTAL_METRICS.items():
        value = row.get(key)
        if value is None:
            continue
        fact_provenance = TerminalProvenance(
            source="tradingview-scanner",
            provider="tradingview",
            license="unknown",
            access_tier="public",
            query=query,
            observation_time=observed_at,
            ingestion_time=observed_at,
            first_known_time=observed_at,
        )
        facts.append(
            FundamentalFact(
                schema_version=TERMINAL_CONTRACT_VERSION,
                fact_id=f"fact:{instrument.instrument_id.removeprefix('instrument:')}-{metric.replace('_', '-')}",
                instrument_id=instrument.instrument_id,
                metric=metric,
                value=value,
                unit=currency if unit == "currency" else unit,
                period_type=period_type,
                fiscal_period=fiscal_period,
                as_of_time=observed_at,
                provenance=fact_provenance,
            )
        )

    resolution = InstrumentResolution(
        schema_version=TERMINAL_CONTRACT_VERSION,
        query=provider_spelling,
        status="resolved",
        instrument=instrument,
        matched_provider_symbol=provider_symbol,
        candidate_instrument_ids=[instrument.instrument_id],
        confidence=0.9,
        reason=None,
        provenance=copy.deepcopy(instrument.provenance),
    )
    missing = sorted(set(FUNDAMENTAL_METRICS) - {fact.metric for fact in facts})
    return TerminalFundamentals(
        schema_version=TERMINAL_CONTRACT_VERSION,
        resolution=resolution,
        facts=facts,
        requested_metrics=list(FUNDAMENTAL_METRICS),
        missing_metrics=missing,
        provenance=TerminalProvenance(
            source="terminal-fundamentals",
            provider="tradingview",
            license="unknown",
            access_tier="public",
            query=query,
            ingestion_time=observed_at,
            first_known_time=observed_at,
        ),
    )


@router.get("/api/terminal/contracts/t0-fixture", response_model=TerminalFixturePack)
async def read_t0_fixture() -> TerminalFixturePack:
    """The synthetic public-CI fixture pack, exactly as committed."""
    return load_fixture_pack()


@router.get("/api/terminal/geospatial/places", response_model=list[AOI])
def read_places() -> list[AOI]:
    from app.geospatial.catalogue import AOIS

    return list(AOIS.values())


def _resolve_geosearch_aoi(place_id: str, bbox: str | None, name: str | None) -> AOI:
    if bbox is None:
        return get_aoi(place_id)
    try:
        bounds = tuple(float(value) for value in bbox.split(","))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="bbox must be four comma-separated numbers") from exc
    if len(bounds) != 4:
        raise HTTPException(status_code=422, detail="bbox must be four comma-separated numbers")
    west, south, east, north = bounds
    if not (-180 <= west < east <= 180 and -90 <= south < north <= 90):
        raise HTTPException(status_code=422, detail="bbox bounds are out of range")
    if (east - west) > 2 or (north - south) > 2:
        raise HTTPException(status_code=422, detail="bbox is too wide for scene rendering")
    label = (name or "Searched place").strip()[:80] or "Searched place"
    return bbox_aoi("place:searched", label, "public-place", bounds, "", "")


@router.get("/api/terminal/geospatial/geocode", response_model=GeocodeResult)
def geocode_place(q: str = Query(..., min_length=2, max_length=120)) -> GeocodeResult:
    return search_places(q)


@router.get("/api/terminal/geospatial/scenes", response_model=SceneCatalogue)
def read_scenes(
    place_id: str = "rotterdam-port",
    date_from: date = Query(...),
    date_to: date = Query(...),
    bbox: str | None = Query(None),
    name: str | None = Query(None),
) -> SceneCatalogue:
    if date_from > date_to:
        raise HTTPException(status_code=422, detail="date_from must not be later than date_to")
    return search_scenes_for_aoi(_resolve_geosearch_aoi(place_id, bbox, name), date_from, date_to)


@router.get("/api/terminal/geospatial/compare", response_model=SceneCompare)
def compare_scene_dates(
    place_id: str = "rotterdam-port",
    before: date = Query(...),
    after: date = Query(...),
    bbox: str | None = Query(None),
    name: str | None = Query(None),
    allow_nearest: bool = Query(False),
) -> SceneCompare:
    if before > after:
        raise HTTPException(status_code=422, detail="before must not be later than after")
    return compare_scenes_for_aoi(_resolve_geosearch_aoi(place_id, bbox, name), before, after, allow_nearest)


@router.get("/api/terminal/geospatial/market-link", response_model=SceneMarketLink)
def link_scene_to_market(
    item_id: str = Query(min_length=1, max_length=160),
    symbol: str = Query(min_length=1, max_length=80),
    place_id: str = "rotterdam-port",
    date_from: date = Query(...),
    date_to: date = Query(...),
    bbox: str | None = Query(None),
    name: str | None = Query(None),
    window_days: int = Query(5, ge=1, le=14),
) -> SceneMarketLink:
    """Join a verified public catalog scene to sourced market bars, leaving gaps unknown."""
    if date_from > date_to:
        raise HTTPException(status_code=422, detail="date_from must not be later than date_to")
    aoi = _resolve_geosearch_aoi(place_id, bbox, name)
    catalogue = search_scenes_for_aoi(aoi, date_from, date_to)
    scene = next((item for item in catalogue.scenes if item.item_id == item_id), None)
    if scene is None:
        detail = catalogue.unavailable_reason or "The selected scene is absent from the public catalog read for this place and date range."
        raise HTTPException(status_code=404, detail=detail)

    replay_errors: list[ReplayBuildError] = []
    replay = load_real_replay(error_sink=replay_errors)
    if replay is None:
        error = replay_errors[0] if replay_errors else ReplayBuildError("real market replay is absent")
        raise HTTPException(status_code=503, detail=f"Hyperliquid public replay is unavailable: {error}")
    resolution = resolve_instrument(replay.instruments, symbol)
    if resolution.status != "resolved" or resolution.instrument is None:
        raise HTTPException(status_code=422, detail=f"Unresolved real-market instrument spelling: {symbol}")
    instrument_id = resolution.instrument.instrument_id
    series = next((item for item in replay.bar_series if item.instrument_id == instrument_id), None)
    if series is None:
        raise HTTPException(status_code=422, detail=f"No sourced bar series for {symbol}")

    endpoint = "terminal://t2/scene-market-link"
    parameters = {
        "item_id": item_id,
        "symbol": symbol,
        "place_id": place_id,
        "date_from": date_from.isoformat(),
        "date_to": date_to.isoformat(),
        "window_days": window_days,
        "market_replay": replay_pack_name(load_real_replay()),
    }
    return build_scene_market_link(scene, resolution, series, window_days, endpoint, parameters)


@router.get("/api/terminal/geospatial/render")
def render_scene_window(
    item_id: str,
    asset_key: str = "visual",
    bbox: str = Query("4.3,51.8,4.6,52.0"),
    width: int = Query(960, ge=256, le=1600),
    height: int = Query(540, ge=256, le=1200),
) -> Response:
    try:
        bounds = tuple(float(value) for value in bbox.split(","))
        if len(bounds) != 4:
            raise ValueError
        payload = render_scene(item_id, asset_key, bounds, width, height)
    except (ValueError, KeyError) as exc:
        raise HTTPException(status_code=422, detail="Invalid scene render request") from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return Response(content=payload, media_type="image/jpeg", headers={"Cache-Control": "public, max-age=300"})

@router.get("/api/terminal/replay/hyperliquid", response_model=TerminalMarketReplayPack)
def read_real_replay() -> TerminalMarketReplayPack:
    """The locally cached public Hyperliquid replay slice used by comparison reads."""
    try:
        replay = load_real_replay(strict=True)
    except ReplayBuildError as exc:
        raise HTTPException(
            status_code=503,
            detail=f"Hyperliquid public replay is unavailable: {exc}",
        ) from exc
    assert replay is not None
    return replay


@router.get("/api/terminal/replay/macro/fred", response_model=TerminalMacroReplayPack)
def read_macro_replay() -> TerminalMacroReplayPack:
    """The locally cached keyless FRED replay slice used by macro history reads."""
    try:
        replay = load_macro_replay(strict=True)
    except ReplayBuildError as exc:
        raise HTTPException(
            status_code=503,
            detail=f"FRED public macro replay is unavailable: {exc}",
        ) from exc
    assert replay is not None
    return replay


@router.get("/api/terminal/macro/history", response_model=list[MacroHistory])
def read_macro_history(
    series: str = Query(min_length=1, description="Comma-separated macro series IDs or provider spellings"),
    start_time: dt.datetime | None = Query(default=None),
    end_time: dt.datetime | None = Query(default=None),
) -> list[MacroHistory]:
    """Read one or two chartable macro histories without filling missing observations."""
    if start_time is not None and start_time.tzinfo is None:
        raise HTTPException(status_code=422, detail="start_time must include a timezone offset")
    if end_time is not None and end_time.tzinfo is None:
        raise HTTPException(status_code=422, detail="end_time must include a timezone offset")
    if start_time is not None and end_time is not None and end_time < start_time:
        raise HTTPException(status_code=422, detail="end_time must not precede start_time")
    spellings = split_spellings(series)
    if not 1 <= len(spellings) <= 2:
        raise HTTPException(status_code=422, detail="Macro history reads one or two unique series.")
    series_list, observations, macro_error = load_macro_universe()
    raise_macro_replay_unavailable(macro_error, spellings)
    resolved: list[MacroSeries] = []
    for spelling in spellings:
        item = resolve_macro_series_or_422(series_list, spelling)
        if item.series_id not in {existing.series_id for existing in resolved}:
            resolved.append(item)
    endpoint = "terminal://t1/macro-history"
    parameters = {
        "series": series,
        "start_time": start_time.isoformat() if start_time else None,
        "end_time": end_time.isoformat() if end_time else None,
        "fixture_pack": "terminal-t0-v1",
        "macro_replay": replay_pack_name(load_macro_replay()),
    }
    return [
        build_macro_history(item, observations, start_time, end_time, endpoint, parameters)
        for item in resolved
    ]


@router.get("/api/terminal/instruments/resolve", response_model=InstrumentResolution)
def read_instrument_resolution(q: str = Query(min_length=1)) -> InstrumentResolution:
    """Resolve one canonical, display or provider spelling without inventing matches."""
    instruments, _bar_series, market_error = load_universe()
    resolution = resolve_instrument(instruments, q)
    if resolution.status == "unknown":
        raise_market_replay_unavailable(market_error, [q])
    return resolution


@router.get("/api/terminal/comparison", response_model=TerminalComparison)
def read_terminal_comparison(
    symbols: str = Query(min_length=1, description="Comma-separated canonical or provider spellings"),
    base: str | None = Query(default=None),
    macro: str | None = Query(default=None, description="Comma-separated macro series IDs or provider spellings"),
) -> TerminalComparison:
    """Align instruments and optional macro history without claiming causality."""
    universe_instruments, universe_bar_series, market_error = load_universe()
    spellings = split_spellings(symbols)
    all_resolutions = [resolve_instrument(universe_instruments, spelling) for spelling in spellings]
    unresolved = [resolution.query for resolution in all_resolutions if resolution.status != "resolved"]
    if unresolved:
        raise_market_replay_unavailable(market_error, unresolved)
        raise HTTPException(status_code=422, detail=f"Unresolved instrument spelling(s): {', '.join(unresolved)}")

    resolutions: list[InstrumentResolution] = []
    instruments: list[Instrument] = []
    for resolution in all_resolutions:
        instrument = resolution.instrument
        assert instrument is not None
        if instrument.instrument_id not in {item.instrument_id for item in instruments}:
            instruments.append(instrument)
            resolutions.append(resolution)
    if not 2 <= len(instruments) <= 5:
        raise HTTPException(status_code=422, detail="A comparison needs two to five unique instruments.")

    resolved_ids = [instrument.instrument_id for instrument in instruments]
    base_id = None
    if base:
        base_resolution = resolve_instrument(universe_instruments, base)
        if base_resolution.status != "resolved" or base_resolution.instrument is None:
            raise_market_replay_unavailable(market_error, [base])
            raise HTTPException(status_code=422, detail="The base instrument spelling is unresolved.")
        base_id = base_resolution.instrument.instrument_id
        if base_id not in resolved_ids:
            raise HTTPException(status_code=422, detail="The base instrument must be a comparison member.")

    bar_series = {series.instrument_id: series for series in universe_bar_series}
    missing_series = [instrument_id for instrument_id in resolved_ids if instrument_id not in bar_series]
    if missing_series:
        raise HTTPException(status_code=422, detail=f"No bar series for: {', '.join(missing_series)}")

    bar_times = sorted({bar.time for instrument_id in resolved_ids for bar in bar_series[instrument_id].bars})
    times = sorted({comparison_day(time) for time in bar_times})
    calendars = {instrument.instrument_id: instrument.calendar for instrument in instruments}
    aligned = [align_series(bar_series[instrument_id], times, calendars[instrument_id]) for instrument_id in resolved_ids]

    macro_histories: list[MacroHistory] = []
    macro_series_inputs: list[MacroSeries] = []
    if macro:
        macro_spellings = split_spellings(macro)
        if len(macro_spellings) > 2:
            raise HTTPException(status_code=422, detail="A comparison accepts at most two macro series.")
        all_macro_series, macro_observations, macro_error = load_macro_universe()
        raise_macro_replay_unavailable(macro_error, macro_spellings)
        resolved_macro: list[MacroSeries] = []
        for spelling in macro_spellings:
            item = resolve_macro_series_or_422(all_macro_series, spelling)
            if item.series_id not in {existing.series_id for existing in resolved_macro}:
                resolved_macro.append(item)
        macro_series_inputs = resolved_macro
        macro_endpoint = "terminal://t1/comparison-macro"
        macro_parameters = {
            "series": macro,
            "start_time": bar_times[0].isoformat(),
            "end_time": bar_times[-1].isoformat(),
            "fixture_pack": "terminal-t0-v1",
            "macro_replay": replay_pack_name(load_macro_replay()),
        }
        macro_histories = [
            build_macro_history(item, macro_observations, bar_times[0], bar_times[-1], macro_endpoint, macro_parameters)
            for item in resolved_macro
        ]

    macro_ids = [history.series.series_id for history in macro_histories]
    digest_input = "|".join(resolved_ids) + "|base:" + (base_id or "") + "|macro:" + ",".join(macro_ids)
    digest = hashlib.sha256(digest_input.encode("utf-8")).hexdigest()[:12]
    endpoint = "terminal://t1/comparison"
    parameters = {
        "symbols": symbols,
        "base": base,
        "macro": macro,
        "fixture_pack": "terminal-t0-v1",
        "market_replay": replay_pack_name(load_real_replay()),
        "macro_replay": replay_pack_name(load_macro_replay()) if macro else None,
    }
    provenance = comparison_read_provenance(
        [*[bar_series[instrument_id] for instrument_id in resolved_ids], *macro_series_inputs], endpoint, parameters
    )
    comparison_set = ComparisonSet(
        schema_version=TERMINAL_CONTRACT_VERSION,
        comparison_set_id=f"comparison:{digest}",
        instrument_ids=resolved_ids,
        base_instrument_id=base_id,
        alignment=ComparisonAlignment(
            timeframe="1d",
            price_basis="close",
            normalization="first-close",
            missing_data="unknown",
        ),
        provenance=copy.deepcopy(provenance),
    )
    return TerminalComparison(
        schema_version=TERMINAL_CONTRACT_VERSION,
        comparison_set=comparison_set,
        resolutions=resolutions,
        instruments=instruments,
        series=aligned,
        provenance=provenance,
        macro_histories=macro_histories,
    )
