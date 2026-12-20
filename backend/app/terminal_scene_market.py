"""Read-only linkage between one public dated scene and sourced market history."""

from __future__ import annotations

import datetime as dt
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from app.geospatial.catalogue import SceneRecord
from app.schemas_terminal import (
    AlignedComparisonPoint,
    ComparisonBar,
    Instrument,
    InstrumentResolution,
    TerminalBarSeries,
    TerminalProvenance,
    TerminalQuery,
)


class SceneMarketModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SceneMarketTiming(SceneMarketModel):
    """Session-level market bars around the distinct scene knowledge times.

    Daily bars describe a trading session, not a price known inside the scene's
    observation minute.
    """

    prior_session_bar_observation: ComparisonBar | None = None
    next_session_bar_observation: ComparisonBar | None = None
    prior_session_bar_publication: ComparisonBar | None = None
    next_session_bar_publication: ComparisonBar | None = None


class SceneMarketLink(SceneMarketModel):
    """A descriptive juxtaposition of public scene timing and public market history."""

    scene: SceneRecord
    instrument: Instrument
    resolution: InstrumentResolution
    window_start: AwareDatetime
    window_end: AwareDatetime
    points: list[AlignedComparisonPoint] = Field(min_length=1)
    unknown_times: list[AwareDatetime] = Field(default_factory=list)
    coverage_status: Literal["complete", "partial", "unavailable"]
    timing: SceneMarketTiming
    provenance: TerminalProvenance
    warnings: list[str] = Field(default_factory=list)


def bar_day(value: dt.datetime) -> dt.datetime:
    return dt.datetime.combine(value.astimezone(dt.UTC).date(), dt.time.min, tzinfo=dt.UTC)


def expected_session_days(center: dt.date, window_days: int, calendar: str | None) -> list[dt.datetime]:
    days = [center + dt.timedelta(days=offset) for offset in range(-window_days, window_days + 1)]
    if calendar is None or "24x7" not in calendar.lower():
        days = [day for day in days if day.weekday() < 5]
    return [dt.datetime.combine(day, dt.time.min, tzinfo=dt.UTC) for day in days]


def session_bars_around(bars: list[ComparisonBar], target: dt.date) -> tuple[ComparisonBar | None, ComparisonBar | None]:
    ordered = sorted(bars, key=lambda bar: bar.time)
    prior = next((bar for bar in reversed(ordered) if bar_day(bar.time).date() < target), None)
    following = next((bar for bar in ordered if bar_day(bar.time).date() >= target), None)
    return prior, following


def format_lag(value: dt.timedelta) -> str:
    seconds = int(value.total_seconds())
    days, seconds = divmod(seconds, 86_400)
    hours, seconds = divmod(seconds, 3_600)
    minutes = seconds // 60
    parts = []
    if days:
        parts.append(f"{days}d")
    if hours:
        parts.append(f"{hours}h")
    if minutes or not parts:
        parts.append(f"{minutes}m")
    return " ".join(parts)


def combined_provenance(
    scene: SceneRecord,
    series: TerminalBarSeries,
    endpoint: str,
    parameters: dict,
) -> TerminalProvenance:
    market = series.provenance
    providers = {market.provider, scene.provider}
    licenses = {market.license, scene.license or "unknown"}
    access = {market.access_tier, scene.access_tier}
    publication_values = [value for value in (market.publication_time, scene.publication_time) if value is not None]
    availability_values = [value for value in (market.availability_time, scene.availability_time) if value is not None]
    ingestion = max(market.ingestion_time, scene.ingestion_time)
    first_known = max(market.first_known_time, scene.first_known_time)
    if first_known < ingestion:
        first_known = ingestion
    publication = max(publication_values) if len(publication_values) == 2 else (publication_values[0] if publication_values else None)
    availability = max(availability_values) if len(availability_values) == 2 else (availability_values[0] if availability_values else None)
    if publication is not None and ingestion < publication:
        ingestion = publication
    if availability is not None and ingestion < availability:
        ingestion = availability
    if first_known < ingestion:
        first_known = ingestion
    return TerminalProvenance(
        source="terminal-scene-market-link",
        provider=next(iter(providers)) if len(providers) == 1 else "mixed",
        license=next(iter(licenses)) if len(licenses) == 1 else "mixed",
        access_tier=next(iter(access)) if len(access) == 1 else "unknown",
        query=TerminalQuery(endpoint=endpoint, parameters=parameters),
        observation_time=scene.observation_time,
        publication_time=publication,
        availability_time=availability,
        ingestion_time=ingestion,
        first_known_time=first_known,
    )


def build_scene_market_link(
    scene: SceneRecord,
    resolution: InstrumentResolution,
    series: TerminalBarSeries,
    window_days: int,
    endpoint: str,
    parameters: dict,
) -> SceneMarketLink:
    instrument = resolution.instrument
    if instrument is None:
        raise ValueError("scene-market linkage requires a resolved instrument")
    center = scene.observation_time.astimezone(dt.UTC).date()
    session_times = expected_session_days(center, window_days, instrument.calendar)
    bars_by_session = {bar_day(bar.time): bar for bar in series.bars}
    points: list[AlignedComparisonPoint] = []
    unknown_times: list[dt.datetime] = []
    for session_time in session_times:
        bar = bars_by_session.get(session_time)
        if bar is None:
            unknown_times.append(session_time)
            points.append(AlignedComparisonPoint(time=session_time))
        else:
            points.append(AlignedComparisonPoint(time=session_time, close=bar.close, volume=bar.volume))
    known_count = sum(point.close is not None for point in points)
    coverage_status = "complete" if known_count == len(points) else ("partial" if known_count else "unavailable")

    publication_date = scene.publication_time.astimezone(dt.UTC).date() if scene.publication_time else None
    prior_observation, next_observation = session_bars_around(series.bars, center)
    prior_publication, next_publication = (
        session_bars_around(series.bars, publication_date) if publication_date is not None else (None, None)
    )
    warnings = [
        "Descriptive juxtaposition only: no causal or predictive claim is made.",
        "Daily bars are session-level evidence; they do not timestamp a close inside the scene observation minute.",
    ]
    if unknown_times:
        warnings.append("Some expected sessions in the window have unknown market coverage; missing bars are left null.")
    if coverage_status == "unavailable":
        warnings.append("The selected scene is outside the locally sourced market history coverage.")
    if scene.publication_time is None:
        warnings.append("Scene catalog publication time is unknown.")
    elif scene.publication_time > scene.observation_time:
        lag = scene.publication_time - scene.observation_time
        warnings.append(f"Catalog publication follows observation by {format_lag(lag)}; the scene was not public at observation time.")

    return SceneMarketLink(
        scene=scene,
        instrument=instrument,
        resolution=resolution,
        window_start=session_times[0],
        window_end=session_times[-1],
        points=points,
        unknown_times=unknown_times,
        coverage_status=coverage_status,
        timing=SceneMarketTiming(
            prior_session_bar_observation=prior_observation,
            next_session_bar_observation=next_observation,
            prior_session_bar_publication=prior_publication,
            next_session_bar_publication=next_publication,
        ),
        provenance=combined_provenance(scene, series, endpoint, parameters),
        warnings=warnings,
    )
