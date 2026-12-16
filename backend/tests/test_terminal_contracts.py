"""T0 terminal contract tests.

The fixture pack is the consumer/provider bargain before terminal endpoints
exist: the backend parses it exactly as stored, the browser reads the same
file, and a drift in either vocabulary fails public CI without network access.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.schemas_terminal import (
    ComparisonSet,
    EvidenceLink,
    FundamentalFact,
    GeospatialObservation,
    Instrument,
    MacroObservation,
    MacroSeries,
    Place,
    TerminalFixturePack,
)

FIXTURE_PATH = Path(__file__).resolve().parents[2] / "fixtures" / "terminal" / "t0-contracts.json"


def fixture_payload() -> dict:
    return json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))


def test_the_synthetic_fixture_pack_validates_and_round_trips_exactly():
    payload = fixture_payload()
    pack = TerminalFixturePack.model_validate(payload)
    assert pack.model_dump(mode="json") == payload
    assert pack.synthetic is True
    assert {instrument.instrument_id for instrument in pack.instruments} == {
        "instrument:synthetic-industrial",
        "instrument:synthetic-index",
        "instrument:synthetic-gold",
    }


def test_every_terminal_object_rejects_unknown_fields():
    payload = fixture_payload()
    payload["instruments"][0]["unexpected_panel_state"] = True
    with pytest.raises(ValidationError, match="extra_forbidden"):
        TerminalFixturePack.model_validate(payload)


@pytest.mark.parametrize(
    "path",
    [
        ("instruments", 0, "provenance", "ingestion_time"),
        ("macro_observations", 0, "observation_time"),
        ("geospatial_observations", 0, "observation_time"),
    ],
)
def test_terminal_times_must_be_timezone_aware(path):
    payload = fixture_payload()
    target = payload[path[0]][path[1]]
    for key in path[2:-1]:
        target = target[key]
    target[path[-1]] = target[path[-1]].replace("Z", "")
    with pytest.raises(ValidationError, match="timezone"):
        TerminalFixturePack.model_validate(payload)


def test_first_known_time_cannot_precede_ingestion():
    payload = fixture_payload()
    provenance = payload["macro_observations"][0]["provenance"]
    provenance["first_known_time"] = "2026-10-15T12:01:59Z"
    with pytest.raises(ValidationError, match="first_known_time"):
        TerminalFixturePack.model_validate(payload)


def test_comparison_sets_are_limited_unique_and_membership_checked():
    payload = fixture_payload()
    comparison = payload["comparison_sets"][0]
    comparison["instrument_ids"] = comparison["instrument_ids"] + ["instrument:synthetic-index"]
    with pytest.raises(ValidationError, match="unique"):
        TerminalFixturePack.model_validate(payload)

    payload = fixture_payload()
    payload["comparison_sets"][0]["base_instrument_id"] = "instrument:not-a-member"
    with pytest.raises(ValidationError, match="base_instrument_id"):
        TerminalFixturePack.model_validate(payload)

    payload = fixture_payload()
    payload["comparison_sets"][0]["instrument_ids"] = [f"instrument:synthetic-{n}" for n in range(6)]
    with pytest.raises(ValidationError):
        ComparisonSet.model_validate(payload["comparison_sets"][0])


def test_fixture_cross_references_are_closed():
    payload = fixture_payload()
    payload["geospatial_observations"][0]["place_id"] = "place:missing"
    with pytest.raises(ValidationError, match="unknown place"):
        TerminalFixturePack.model_validate(payload)

    payload = fixture_payload()
    payload["evidence_links"][0]["members"][0]["object_id"] = "instrument:missing"
    with pytest.raises(ValidationError, match="unknown instrument"):
        TerminalFixturePack.model_validate(payload)


def test_scene_lineage_cannot_disagree_with_provenance():
    payload = fixture_payload()
    payload["geospatial_observations"][0]["provenance"]["observation_time"] = "2026-12-01T10:01:00Z"
    with pytest.raises(ValidationError, match="must match"):
        GeospatialObservation.model_validate(payload["geospatial_observations"][0])


def test_duration_fundamental_facts_need_a_period():
    payload = fixture_payload()
    fact = payload["fundamental_facts"][0]
    fact["period_start"] = None
    with pytest.raises(ValidationError, match="duration"):
        FundamentalFact.model_validate(fact)


def test_contract_models_cover_the_t0_object_list():
    assert {
        Instrument.__name__,
        ComparisonSet.__name__,
        FundamentalFact.__name__,
        MacroSeries.__name__,
        MacroObservation.__name__,
        Place.__name__,
        GeospatialObservation.__name__,
        EvidenceLink.__name__,
    } == {
        "Instrument",
        "ComparisonSet",
        "FundamentalFact",
        "MacroSeries",
        "MacroObservation",
        "Place",
        "GeospatialObservation",
        "EvidenceLink",
    }


def test_the_contract_fixture_endpoint_serves_the_committed_pack(client):
    response = client.get("/api/terminal/contracts/t0-fixture")
    assert response.status_code == 200
    assert response.json() == fixture_payload()


def test_openapi_carries_the_terminal_models_for_generated_browser_types(client):
    response = client.get("/openapi.json")
    assert response.status_code == 200
    schemas = response.json()["components"]["schemas"]
    for name in (
        "Instrument",
        "ComparisonSet",
        "FundamentalFact",
        "MacroSeries",
        "MacroObservation",
        "Place",
        "GeospatialObservation",
        "EvidenceLink",
        "TerminalFixturePack",
        "TerminalBarSeries",
        "InstrumentResolution",
        "TerminalComparison",
        "AlignedComparisonSeries",
        "TerminalMarketReplayPack",
    ):
        assert name in schemas

    # Defaults are optional input conveniences, never absent output fields:
    # explicit nulls and empty lists are part of the browser/API contract.
    provenance = schemas["TerminalProvenance"]
    assert set(provenance["required"]) == set(provenance["properties"])
    fixture = schemas["TerminalFixturePack"]
    assert set(fixture["required"]) == set(fixture["properties"])


def test_fact_and_macro_lineage_cannot_disagree_with_provenance():
    payload = fixture_payload()
    fact = payload["fundamental_facts"][0]
    fact["provenance"]["observation_time"] = "2026-03-15T13:31:00Z"
    with pytest.raises(ValidationError, match="fact as_of_time"):
        FundamentalFact.model_validate(fact)

    point = payload["macro_observations"][0]
    point["provenance"]["observation_time"] = "2026-09-30T00:01:00Z"
    with pytest.raises(ValidationError, match="macro observation_time"):
        MacroObservation.model_validate(point)
