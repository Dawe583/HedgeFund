"""Canonical terminal data contracts for the Bloomberg-style terminal phases.

These models are deliberately independent of the market provider facade: the
facade answers panel-shaped questions, while these objects are the shared
evidence vocabulary later terminal workflows pass between API, browser,
research and exports. The wire form is snake_case JSON with explicit nulls;
datetimes must be timezone-aware ISO-8601 values.

T0 freezes the contracts and validates the synthetic fixture pack so T1/T2
implementation work cannot drift into panel-specific timestamp or provenance
semantics. T1 adds read-only identity-resolution and comparison surfaces over
the same fixture pack.
"""

from __future__ import annotations

import datetime as dt
from typing import Any, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, FiniteFloat, model_validator

TERMINAL_CONTRACT_VERSION = "terminal-v1"
TerminalSchemaVersion = Literal["terminal-v1"]
TerminalAccessTier = Literal["public", "registered", "licensed", "internal", "unknown"]

TERMINAL_MODEL_CONFIG = ConfigDict(
    extra="forbid",
    json_schema_serialization_defaults_required=True,
)


class TerminalContractModel(BaseModel):
    model_config = TERMINAL_MODEL_CONFIG


class TerminalQuery(TerminalContractModel):
    """The exact reproducible read that produced an object.

    Endpoint is a URL or fixture URI. Parameters must never contain credentials
    or owner-private filters; credentialed access is represented only by
    access_tier.
    """

    endpoint: str = Field(min_length=1)
    parameters: dict[str, Any] = Field(default_factory=dict)


class TerminalProvenance(TerminalContractModel):
    """Shared lineage payload carried by every terminal evidence object."""

    source: str = Field(min_length=1)
    provider: str = Field(min_length=1)
    license: str = Field(min_length=1)
    access_tier: TerminalAccessTier
    query: TerminalQuery
    revision: str | None = None
    observation_time: AwareDatetime | None = None
    publication_time: AwareDatetime | None = None
    availability_time: AwareDatetime | None = None
    ingestion_time: AwareDatetime
    first_known_time: AwareDatetime
    market_close_time: AwareDatetime | None = None
    revision_time: AwareDatetime | None = None

    @model_validator(mode="after")
    def verify_knowledge_order(self):
        for label in ("publication_time", "availability_time"):
            earlier = getattr(self, label)
            if earlier is not None and self.ingestion_time < earlier:
                raise ValueError(f"ingestion_time cannot precede {label}")
        if self.first_known_time < self.ingestion_time:
            raise ValueError("first_known_time cannot precede ingestion_time")
        return self


class ProviderSymbol(TerminalContractModel):
    provider: str = Field(min_length=1)
    symbol: str = Field(min_length=1)
    venue: str | None = None
    confidence: FiniteFloat = Field(ge=0, le=1)


class Instrument(TerminalContractModel):
    schema_version: TerminalSchemaVersion
    instrument_id: str = Field(min_length=1, pattern=r"^[a-z0-9][a-z0-9:_-]*$")
    canonical_symbol: str = Field(min_length=1)
    display_name: str | None = None
    asset_class: Literal[
        "equity", "index", "commodity", "crypto", "fx", "bond", "fund", "rate", "other"
    ]
    currency: str | None = Field(default=None, pattern=r"^[A-Z0-9]{3,10}$")
    exchange: str | None = None
    venue: str | None = None
    calendar: str | None = None
    market_timezone: str | None = None
    provider_symbols: list[ProviderSymbol] = Field(min_length=1)
    identity_confidence: FiniteFloat = Field(ge=0, le=1)
    provenance: TerminalProvenance


class ComparisonAlignment(TerminalContractModel):
    timeframe: Literal["1m", "5m", "15m", "1h", "4h", "1d"]
    price_basis: Literal["close", "mid", "last"]
    normalization: Literal["none", "first-close", "percent-return", "log-return"]
    missing_data: Literal["unknown"]


class ComparisonSet(TerminalContractModel):
    schema_version: TerminalSchemaVersion
    comparison_set_id: str = Field(min_length=1, pattern=r"^[a-z0-9][a-z0-9:_-]*$")
    instrument_ids: list[str] = Field(min_length=2, max_length=5)
    base_instrument_id: str | None = None
    alignment: ComparisonAlignment
    provenance: TerminalProvenance

    @model_validator(mode="after")
    def verify_membership(self):
        if len(set(self.instrument_ids)) != len(self.instrument_ids):
            raise ValueError("comparison instruments must be unique")
        if self.base_instrument_id is not None and self.base_instrument_id not in self.instrument_ids:
            raise ValueError("base_instrument_id must be a comparison member")
        return self


class InstrumentResolution(TerminalContractModel):
    """The result of resolving one user/provider spelling to the canonical identity."""

    schema_version: TerminalSchemaVersion
    query: str = Field(min_length=1)
    status: Literal["resolved", "ambiguous", "unknown"]
    instrument: Instrument | None = None
    matched_provider_symbol: ProviderSymbol | None = None
    candidate_instrument_ids: list[str] = Field(default_factory=list)
    confidence: FiniteFloat = Field(ge=0, le=1)
    reason: str | None = None
    provenance: TerminalProvenance

    @model_validator(mode="after")
    def verify_status_payload(self):
        if self.status == "resolved" and self.instrument is None:
            raise ValueError("resolved identity resolution needs the instrument")
        if self.status != "resolved" and self.instrument is not None:
            raise ValueError("unresolved identity resolution cannot carry an instrument")
        return self


class ComparisonBar(TerminalContractModel):
    """One complete provider bar. Missing bars are absent, never zero-filled."""

    time: AwareDatetime
    close: FiniteFloat = Field(gt=0)
    volume: FiniteFloat | None = Field(default=None, ge=0)


class TerminalBarSeries(TerminalContractModel):
    schema_version: TerminalSchemaVersion
    instrument_id: str = Field(min_length=1)
    timeframe: Literal["1m", "5m", "15m", "1h", "4h", "1d"]
    bars: list[ComparisonBar] = Field(min_length=1)
    provenance: TerminalProvenance

    @model_validator(mode="after")
    def verify_bar_order(self):
        times = [bar.time for bar in self.bars]
        if len(times) != len(set(times)):
            raise ValueError("bar times must be unique")
        if times != sorted(times):
            raise ValueError("bars must be sorted by time")
        return self


class AlignedComparisonPoint(TerminalContractModel):
    """One union-calendar point. Null means unknown at that time, not zero."""

    time: AwareDatetime
    close: FiniteFloat | None = None
    normalized_close: FiniteFloat | None = None
    period_return: FiniteFloat | None = None
    volume: FiniteFloat | None = None


class ComparisonMetrics(TerminalContractModel):
    total_return: FiniteFloat | None = None
    max_drawdown: FiniteFloat | None = Field(default=None, ge=0)
    annualized_volatility: FiniteFloat | None = Field(default=None, ge=0)
    average_volume: FiniteFloat | None = Field(default=None, ge=0)


class AlignedComparisonSeries(TerminalContractModel):
    schema_version: TerminalSchemaVersion
    instrument_id: str = Field(min_length=1)
    points: list[AlignedComparisonPoint] = Field(min_length=1)
    metrics: ComparisonMetrics
    unknown_times: list[AwareDatetime] = Field(default_factory=list)


class TerminalReplaySource(TerminalContractModel):
    """The frozen upstream read whose extracted bars are replayed locally."""

    name: str = Field(min_length=1)
    urls: list[str] = Field(min_length=1)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class TerminalMarketReplayPack(TerminalContractModel):
    """A small frozen slice of real, sourced market history for offline replay."""

    schema_version: TerminalSchemaVersion
    replay_pack: str = Field(min_length=1, pattern=r"^[a-z0-9][a-z0-9:_-]*$")
    generated_at: AwareDatetime
    synthetic: Literal[False]
    source_dataset: TerminalReplaySource
    instruments: list[Instrument] = Field(min_length=1)
    bar_series: list[TerminalBarSeries] = Field(min_length=1)

    @model_validator(mode="after")
    def verify_references(self):
        instrument_ids = {instrument.instrument_id for instrument in self.instruments}
        for bars in self.bar_series:
            if bars.instrument_id not in instrument_ids:
                raise ValueError(f"bar series references unknown instrument {bars.instrument_id}")
        return self


class FundamentalFact(TerminalContractModel):
    schema_version: TerminalSchemaVersion
    fact_id: str = Field(min_length=1, pattern=r"^[a-z0-9][a-z0-9:_-]*$")
    instrument_id: str = Field(min_length=1)
    metric: str = Field(min_length=1, pattern=r"^[a-z0-9][a-z0-9_]*$")
    value: FiniteFloat
    unit: str = Field(min_length=1)
    period_type: Literal["instant", "duration", "ratio"]
    period_start: dt.date | None = None
    period_end: dt.date | None = None
    fiscal_period: str | None = None
    as_of_time: AwareDatetime
    provenance: TerminalProvenance

    @model_validator(mode="after")
    def verify_period(self):
        if self.period_type == "duration" and (self.period_start is None or self.period_end is None):
            raise ValueError("duration facts need period_start and period_end")
        if self.period_start is not None and self.period_end is not None and self.period_end < self.period_start:
            raise ValueError("period_end cannot precede period_start")
        if (
            self.provenance.observation_time is not None
            and self.provenance.observation_time != self.as_of_time
        ):
            raise ValueError("provenance observation_time must match the fact as_of_time")
        return self


class TerminalFundamentals(TerminalContractModel):
    """One resolved instrument's provider facts with explicit gaps."""

    schema_version: TerminalSchemaVersion
    resolution: InstrumentResolution
    facts: list[FundamentalFact] = Field(default_factory=list)
    requested_metrics: list[str] = Field(min_length=1)
    missing_metrics: list[str] = Field(default_factory=list)
    provenance: TerminalProvenance

    @model_validator(mode="after")
    def verify_fact_identity(self):
        if self.resolution.instrument is None:
            raise ValueError("fundamentals need a resolved instrument")
        instrument_id = self.resolution.instrument.instrument_id
        if any(fact.instrument_id != instrument_id for fact in self.facts):
            raise ValueError("fundamental facts must belong to the resolved instrument")
        if sorted(self.missing_metrics) != sorted(set(self.requested_metrics) - {fact.metric for fact in self.facts}):
            raise ValueError("missing_metrics must be the requested metrics without facts")
        return self


class MacroSeries(TerminalContractModel):
    schema_version: TerminalSchemaVersion
    series_id: str = Field(min_length=1, pattern=r"^[a-z0-9][a-z0-9:_-]*$")
    provider_series_id: str = Field(min_length=1)
    title: str = Field(min_length=1)
    units: str = Field(min_length=1)
    frequency: Literal["daily", "weekly", "monthly", "quarterly", "annual", "irregular"]
    observation_time_kind: Literal["period_start", "period_end", "timestamp"]
    seasonal_adjustment: str | None = None
    provenance: TerminalProvenance


class MacroObservation(TerminalContractModel):
    schema_version: TerminalSchemaVersion
    series_id: str = Field(min_length=1)
    observation_time: AwareDatetime
    value: FiniteFloat
    revision: str | None = None
    provenance: TerminalProvenance

    @model_validator(mode="after")
    def verify_observation_lineage(self):
        if (
            self.provenance.observation_time is not None
            and self.provenance.observation_time != self.observation_time
        ):
            raise ValueError("provenance observation_time must match the macro observation_time")
        return self


class MacroHistory(TerminalContractModel):
    """One chartable macro series over an explicitly requested time range."""

    schema_version: TerminalSchemaVersion
    series: MacroSeries
    observations: list[MacroObservation] = Field(default_factory=list)
    requested_start_time: AwareDatetime | None = None
    requested_end_time: AwareDatetime | None = None
    provenance: TerminalProvenance

    @model_validator(mode="after")
    def verify_history(self):
        if (
            self.requested_start_time is not None
            and self.requested_end_time is not None
            and self.requested_end_time < self.requested_start_time
        ):
            raise ValueError("requested_end_time cannot precede requested_start_time")
        times = [point.observation_time for point in self.observations]
        if len(times) != len(set(times)):
            raise ValueError("macro history observation times must be unique")
        if times != sorted(times):
            raise ValueError("macro history observations must be sorted by observation time")
        for point in self.observations:
            if point.series_id != self.series.series_id:
                raise ValueError("macro history observations must belong to their series")
        return self


class MacroSeriesUnavailable(TerminalContractModel):
    """A requested macro series whose provider could not be read for this comparison."""

    schema_version: TerminalSchemaVersion
    query: str = Field(min_length=1)
    provider: str = Field(min_length=1)
    detail: str = Field(min_length=1)
    provenance: TerminalProvenance


class TerminalMacroReplayPack(TerminalContractModel):
    """A frozen slice of real, keyless macro history for offline replay."""

    schema_version: TerminalSchemaVersion
    replay_pack: str = Field(min_length=1, pattern=r"^[a-z0-9][a-z0-9:_-]*$")
    generated_at: AwareDatetime
    synthetic: Literal[False]
    source_dataset: TerminalReplaySource
    macro_series: list[MacroSeries] = Field(min_length=1)
    macro_observations: list[MacroObservation] = Field(min_length=1)

    @model_validator(mode="after")
    def verify_references(self):
        series_ids = {series.series_id for series in self.macro_series}
        if len(series_ids) != len(self.macro_series):
            raise ValueError("macro replay series ids must be unique")
        for point in self.macro_observations:
            if point.series_id not in series_ids:
                raise ValueError(f"macro observation references unknown series {point.series_id}")
        return self


class TerminalComparison(TerminalContractModel):
    schema_version: TerminalSchemaVersion
    comparison_set: ComparisonSet
    resolutions: list[InstrumentResolution] = Field(min_length=2, max_length=5)
    instruments: list[Instrument] = Field(min_length=2, max_length=5)
    series: list[AlignedComparisonSeries] = Field(min_length=2, max_length=5)
    provenance: TerminalProvenance
    macro_histories: list[MacroHistory] = Field(default_factory=list, max_length=2)
    unavailable_macro_series: list[MacroSeriesUnavailable] = Field(default_factory=list, max_length=2)


class PlaceIdentifier(TerminalContractModel):
    scheme: str = Field(min_length=1)
    value: str = Field(min_length=1)


class Place(TerminalContractModel):
    schema_version: TerminalSchemaVersion
    place_id: str = Field(min_length=1, pattern=r"^[a-z0-9][a-z0-9:_-]*$")
    name: str = Field(min_length=1)
    place_type: Literal[
        "port", "industrial_region", "crop_belt", "mine", "city", "refinery", "custom"
    ]
    geometry_version: int = Field(ge=1)
    geometry: dict[str, Any]
    country: str | None = None
    region: str | None = None
    source_identifiers: list[PlaceIdentifier] = Field(default_factory=list)
    notes: str | None = None
    provenance: TerminalProvenance

    @model_validator(mode="after")
    def verify_geometry(self):
        geometry_type = self.geometry.get("type")
        if geometry_type not in {"Point", "Polygon", "MultiPolygon"}:
            raise ValueError("geometry must be a GeoJSON Point, Polygon or MultiPolygon")
        if "coordinates" not in self.geometry:
            raise ValueError("geometry must carry coordinates")
        return self


class GeospatialAsset(TerminalContractModel):
    href: str = Field(min_length=1)
    media_type: str | None = None
    roles: list[str] = Field(default_factory=list)


class GeospatialQualityMask(TerminalContractModel):
    cloud_fraction: FiniteFloat | None = Field(default=None, ge=0, le=1)
    usable_fraction: FiniteFloat | None = Field(default=None, ge=0, le=1)
    mask_href: str | None = None
    notes: str | None = None


class GeospatialObservation(TerminalContractModel):
    schema_version: TerminalSchemaVersion
    observation_id: str = Field(min_length=1, pattern=r"^[a-z0-9][a-z0-9:_-]*$")
    place_id: str = Field(min_length=1)
    collection: str = Field(min_length=1)
    item_id: str = Field(min_length=1)
    measurement_class: Literal["reflectance", "sar_backscatter", "night_light", "thermal", "derived_index", "other"]
    sensor_class: Literal["optical", "sar", "night_lights", "thermal", "other"]
    native_resolution_m: FiniteFloat = Field(gt=0)
    observation_time: AwareDatetime
    processing_baseline: str | None = None
    quality_mask: GeospatialQualityMask
    assets: list[GeospatialAsset] = Field(default_factory=list)
    provenance: TerminalProvenance

    @model_validator(mode="after")
    def verify_observation_lineage(self):
        if (
            self.provenance.observation_time is not None
            and self.provenance.observation_time != self.observation_time
        ):
            raise ValueError("provenance observation_time must match the scene observation_time")
        return self


EvidenceReferenceKind = Literal[
    "instrument",
    "comparison_set",
    "place",
    "geospatial_observation",
    "macro_series",
    "macro_event",
    "price_window",
    "research_note",
]


class EvidenceReference(TerminalContractModel):
    kind: EvidenceReferenceKind
    object_id: str = Field(min_length=1)
    label: str | None = None


class EvidenceLink(TerminalContractModel):
    schema_version: TerminalSchemaVersion
    link_id: str = Field(min_length=1, pattern=r"^[a-z0-9][a-z0-9:_-]*$")
    ledger_sequence: int = Field(ge=1)
    relation: Literal["contextualizes", "observed_at", "compares", "cites", "hypothesis"]
    members: list[EvidenceReference] = Field(min_length=2)
    rationale: str | None = None
    created_at: AwareDatetime
    provenance: TerminalProvenance


class TerminalFixturePack(TerminalContractModel):
    """The public-CI synthetic fixture pack for cross-domain contract tests."""

    fixture_pack: Literal["terminal-t0-v1"]
    generated_at: AwareDatetime
    synthetic: Literal[True]
    instruments: list[Instrument] = Field(min_length=1)
    comparison_sets: list[ComparisonSet] = Field(default_factory=list)
    bar_series: list[TerminalBarSeries] = Field(default_factory=list)
    fundamental_facts: list[FundamentalFact] = Field(default_factory=list)
    macro_series: list[MacroSeries] = Field(default_factory=list)
    macro_observations: list[MacroObservation] = Field(default_factory=list)
    places: list[Place] = Field(default_factory=list)
    geospatial_observations: list[GeospatialObservation] = Field(default_factory=list)
    evidence_links: list[EvidenceLink] = Field(default_factory=list)

    @model_validator(mode="after")
    def verify_references(self):
        instrument_ids = _unique_ids(self.instruments, "instrument_id")
        series_ids = _unique_ids(self.macro_series, "series_id")
        place_ids = _unique_ids(self.places, "place_id")
        observation_ids = _unique_ids(self.geospatial_observations, "observation_id")
        comparison_ids = _unique_ids(self.comparison_sets, "comparison_set_id")
        _unique_ids(self.fundamental_facts, "fact_id")
        _unique_ids(self.evidence_links, "link_id")

        for comparison in self.comparison_sets:
            missing = set(comparison.instrument_ids) - instrument_ids
            if missing:
                raise ValueError(f"comparison references unknown instruments: {sorted(missing)}")
        for bars in self.bar_series:
            if bars.instrument_id not in instrument_ids:
                raise ValueError(f"bar series references unknown instrument {bars.instrument_id}")
        for fact in self.fundamental_facts:
            if fact.instrument_id not in instrument_ids:
                raise ValueError(f"fundamental fact references unknown instrument {fact.instrument_id}")
        for point in self.macro_observations:
            if point.series_id not in series_ids:
                raise ValueError(f"macro observation references unknown series {point.series_id}")
        for observation in self.geospatial_observations:
            if observation.place_id not in place_ids:
                raise ValueError(f"geospatial observation references unknown place {observation.place_id}")

        known = {
            "instrument": instrument_ids,
            "comparison_set": comparison_ids,
            "place": place_ids,
            "geospatial_observation": observation_ids,
            "macro_series": series_ids,
        }
        external_kinds = {"macro_event", "price_window", "research_note"}
        for link in self.evidence_links:
            for member in link.members:
                if member.kind in known and member.object_id not in known[member.kind]:
                    raise ValueError(f"evidence link references unknown {member.kind} {member.object_id}")
                if member.kind in external_kinds and not member.object_id.startswith("external:"):
                    raise ValueError(f"external {member.kind} references must use an external: id")
        return self


def _unique_ids(objects: list[TerminalContractModel], field: str) -> set[str]:
    ids = [getattr(obj, field) for obj in objects]
    if len(ids) != len(set(ids)):
        raise ValueError(f"duplicate {field} in fixture pack")
    return set(ids)
