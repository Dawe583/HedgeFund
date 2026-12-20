"""Read-only linkage between one public dated scene and sourced market history."""

from __future__ import annotations

import datetime as dt
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from app.geospatial.catalogue import SceneRecord
from app.schemas_terminal import (
    ComparisonBar,
    Instrument,
    InstrumentResolution,
    TerminalBarSeries,
    TerminalProvenance,
    TerminalQuery,
)


class SceneMarketModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


PointStatus = Literal["complete", "unfinished", "unknown", "unavailable"]
Readiness = Literal["ready", "partial", "unknown", "unavailable"]


class SceneMarketPoint(SceneMarketModel):
    """One expected daily session, with the reason a missing close is missing."""

    time: AwareDatetime
    close: float | None = None
    volume: float | None = None
    status: PointStatus


class SceneMarketTiming(SceneMarketModel):
    """Date-nearest bars and the first daily bars usable after each scene time.

    Daily bars describe a trading session, not a price known inside the scene's
    observation minute. A first usable bar is the first bar whose session
    completes after the event time; it is distinct from the nearest closes.
    """

    prior_session_bar_observation: ComparisonBar | None = None
    next_session_bar_observation: ComparisonBar | None = None
    prior_session_bar_publication: ComparisonBar | None = None
    next_session_bar_publication: ComparisonBar | None = None
    first_usable_completed_bar_observation: ComparisonBar | None = None
    first_usable_completed_bar_publication: ComparisonBar | None = None
    observation_first_bar_status: PointStatus | None = None
    publication_first_bar_status: PointStatus | None = None


class SceneMarketAnalysis(SceneMarketModel):
    """When the evidence entered this system and whether event analysis is ready."""

    analysis_time: AwareDatetime
    scene_ingestion_time: AwareDatetime
    market_ingestion_time: AwareDatetime
    readiness: Readiness
    readiness_reason: str


class SceneMarketLink(SceneMarketModel):
    """A descriptive juxtaposition of public scene timing and public market history."""

    scene: SceneRecord
    instrument: Instrument
    resolution: InstrumentResolution
    window_start: AwareDatetime
    window_end: AwareDatetime
    points: list[SceneMarketPoint] = Field(min_length=1)
    unknown_times: list[AwareDatetime] = Field(default_factory=list)
    unfinished_times: list[AwareDatetime] = Field(default_factory=list)
    unavailable_times: list[AwareDatetime] = Field(default_factory=list)
    coverage_status: Literal["complete", "partial", "unavailable"]
    timing: SceneMarketTiming
    analysis: SceneMarketAnalysis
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

def bar_completion_time(bar: ComparisonBar) -> dt.datetime:
    return bar.time.astimezone(dt.UTC) + dt.timedelta(days=1)


def trading_session_day(day: dt.date, calendar: str | None) -> dt.date:
    if calendar is not None and "24x7" in calendar.lower():
        return day
    while day.weekday() >= 5:
        day += dt.timedelta(days=1)
    return day


def point_status_for_missing(
    session_time: dt.datetime,
    bars: list[ComparisonBar],
    market_ingestion_time: dt.datetime,
) -> PointStatus:
    session_date = session_time.date()
    if session_date >= market_ingestion_time.astimezone(dt.UTC).date():
        return "unfinished"
    if not bars:
        return "unavailable"
    days = [bar_day(bar.time).date() for bar in bars]
    return "unknown" if min(days) <= session_date <= max(days) else "unavailable"


def first_usable_completed_bar(
    bars: list[ComparisonBar],
    target: dt.datetime,
    calendar: str | None,
    market_ingestion_time: dt.datetime,
) -> tuple[ComparisonBar | None, PointStatus]:
    """Return the first daily bar completing after target, never a partial day."""
    target = target.astimezone(dt.UTC)
    ordered = sorted(bars, key=lambda bar: bar.time)
    candidate_index = next((index for index, bar in enumerate(ordered) if bar_completion_time(bar) > target), None)
    if candidate_index is None:
        session_date = trading_session_day(target.date(), calendar)
        session_time = dt.datetime.combine(session_date, dt.time.min, tzinfo=dt.UTC)
        return None, point_status_for_missing(session_time, ordered, market_ingestion_time)
    candidate = ordered[candidate_index]
    if candidate_index:
        bars_by_session = {bar_day(bar.time).date() for bar in ordered}
        day = trading_session_day(bar_day(ordered[candidate_index - 1].time).date() + dt.timedelta(days=1), calendar)
        candidate_day = bar_day(candidate.time).date()
        while day < candidate_day:
            if day not in bars_by_session:
                return None, "unknown"
            day = trading_session_day(day + dt.timedelta(days=1), calendar)
    return candidate, "complete"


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
    market_ingestion_time = series.provenance.ingestion_time
    points: list[SceneMarketPoint] = []
    unknown_times: list[dt.datetime] = []
    for session_time in session_times:
        bar = bars_by_session.get(session_time)
        if bar is None:
            status = point_status_for_missing(session_time, series.bars, market_ingestion_time)
            unknown_times.append(session_time)
            points.append(SceneMarketPoint(time=session_time, status=status))
        else:
            points.append(SceneMarketPoint(time=session_time, close=bar.close, volume=bar.volume, status="complete"))
    known_count = sum(point.close is not None for point in points)
    coverage_status = "complete" if known_count == len(points) else ("partial" if known_count else "unavailable")

    publication_date = scene.publication_time.astimezone(dt.UTC).date() if scene.publication_time else None
    prior_observation, next_observation = session_bars_around(series.bars, center)
    prior_publication, next_publication = (
        session_bars_around(series.bars, publication_date) if publication_date is not None else (None, None)
    )
    first_observation, observation_first_status = first_usable_completed_bar(
        series.bars, scene.observation_time, instrument.calendar, market_ingestion_time
    )
    if scene.publication_time is not None:
        first_publication, publication_first_status = first_usable_completed_bar(
            series.bars, scene.publication_time, instrument.calendar, market_ingestion_time
        )
    else:
        first_publication, publication_first_status = None, None
    analysis_time = dt.datetime.now(dt.timezone.utc)
    if coverage_status == "unavailable":
        readiness = "unavailable"
        readiness_reason = "No usable completed market bar is available in the sourced local history."
    elif scene.publication_time is None or publication_first_status in {None, "unknown", "unfinished"} or first_publication is None:
        readiness = "unknown"
        readiness_reason = "Catalog publication or the first completed bar after publication is unknown, unavailable, or not yet finished."
    elif unknown_times:
        readiness = "partial"
        readiness_reason = "The first completed publication bar is present, but some surrounding sessions are unfinished, unknown, or unavailable."
    else:
        readiness = "ready"
        readiness_reason = "Scene publication and the first completed publication bar are present in sourced history."
    warnings = [
        "Descriptive juxtaposition only: no causal or predictive claim is made.",
        "Daily bars are session-level evidence; they do not timestamp a close inside the scene observation minute.",
    ]
    if unknown_times:
        warnings.append("Some expected sessions in the window are not completed or known; missing bars are left null.")
    if any(point.status == "unknown" for point in points):
        warnings.append("Some expected sessions inside the sourced market history have unknown coverage; missing bars are left null.")
    if coverage_status == "unavailable":
        warnings.append("The selected scene is outside the locally sourced market history coverage.")
    if scene.publication_time is None:
        warnings.append("Scene catalog publication time is unknown.")
    elif scene.publication_time > scene.observation_time:
        lag = scene.publication_time - scene.observation_time
        warnings.append(f"Catalog publication follows observation by {format_lag(lag)}; the scene was not public at observation time.")
    if any(point.status == "unfinished" for point in points):
        warnings.append("One or more expected daily sessions were unfinished when the market history was ingested; they are not treated as completed closes.")
    if first_publication is not None:
        warnings.append("The first usable completed bar is the first daily bar whose session completes after the event time; it is not evidence of a price at that event minute.")
    else:
        warnings.append("The first usable completed bar after publication is unknown or unavailable.")

    return SceneMarketLink(
        scene=scene,
        instrument=instrument,
        resolution=resolution,
        window_start=session_times[0],
        window_end=session_times[-1],
        points=points,
        unknown_times=unknown_times,
        unfinished_times=[point.time for point in points if point.status == "unfinished"],
        unavailable_times=[point.time for point in points if point.status == "unavailable"],
        coverage_status=coverage_status,
        timing=SceneMarketTiming(
            prior_session_bar_observation=prior_observation,
            next_session_bar_observation=next_observation,
            prior_session_bar_publication=prior_publication,
            next_session_bar_publication=next_publication,
            first_usable_completed_bar_observation=first_observation,
            first_usable_completed_bar_publication=first_publication,
            observation_first_bar_status=observation_first_status,
            publication_first_bar_status=publication_first_status,
        ),
        analysis=SceneMarketAnalysis(
            analysis_time=analysis_time,
            scene_ingestion_time=scene.ingestion_time,
            market_ingestion_time=market_ingestion_time,
            readiness=readiness,
            readiness_reason=readiness_reason,
        ),
        provenance=combined_provenance(scene, series, endpoint, parameters),
        warnings=warnings,
    )
