"""T2 scene-to-market linkage tests."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from test_geospatial_catalogue import feature, patch_search

from app.terminal_scene_market import first_usable_completed_bar
from app.schemas_terminal import ComparisonBar
from terminal_owner_replay import _ownerize, owner_market_payload


@pytest.fixture()
def real_market_replay(tmp_path, monkeypatch):
    payload = owner_market_payload()
    fixture = json.loads((Path(__file__).resolve().parents[2] / "fixtures" / "terminal" / "t0-contracts.json").read_text(encoding="utf-8"))
    payload["instruments"].append(_ownerize(fixture["instruments"][2]))
    payload["bar_series"].append(_ownerize(fixture["bar_series"][2]))
    path = tmp_path / "market-replay.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    monkeypatch.setenv("TERMINAL_MARKET_REPLAY_PATH", str(path))
    return payload


def read_link(client, **params):
    query = {
        "item_id": "S2A_LINK",
        "symbol": "OWNER:GOLD",
        "place_id": "rotterdam-port",
        "date_from": "2026-12-01",
        "date_to": "2026-12-02",
        "window_days": 2,
        **params,
    }
    return client.get("/api/terminal/geospatial/market-link", params=query)


def test_scene_market_link_aligns_public_scene_timing_and_market_coverage(client, monkeypatch, real_market_replay):
    item = feature("S2A_LINK", "2026-12-02T10:00:00Z", 4.0)
    item["properties"]["created"] = "2026-12-02T12:00:00Z"
    item["properties"]["updated"] = "2026-12-02T13:00:00Z"
    patch_search(monkeypatch, [item], [])

    response = read_link(client)

    assert response.status_code == 200
    payload = response.json()
    assert payload["scene"]["item_id"] == "S2A_LINK"
    assert payload["instrument"]["instrument_id"] == "instrument:owner-gold"
    assert payload["coverage_status"] == "partial"
    assert [point["time"] for point in payload["points"]] == [
        "2026-11-30T00:00:00Z",
        "2026-12-01T00:00:00Z",
        "2026-12-02T00:00:00Z",
        "2026-12-03T00:00:00Z",
        "2026-12-04T00:00:00Z",
    ]
    assert payload["unknown_times"] == ["2026-11-30T00:00:00Z", "2026-12-03T00:00:00Z"]
    assert payload["unfinished_times"] == []
    assert payload["unavailable_times"] == ["2026-11-30T00:00:00Z"]
    assert payload["points"][1]["close"] == 3000.0
    assert payload["points"][3]["close"] is None
    assert payload["points"][0]["status"] == "unavailable"
    assert payload["points"][3]["status"] == "unknown"
    assert payload["timing"]["prior_session_bar_observation"]["time"] == "2026-12-01T21:00:00Z"
    assert payload["timing"]["next_session_bar_observation"]["time"] == "2026-12-02T21:00:00Z"
    assert payload["timing"]["first_usable_completed_bar_observation"]["time"] == "2026-12-01T21:00:00Z"
    assert payload["timing"]["first_usable_completed_bar_publication"]["time"] == "2026-12-01T21:00:00Z"
    assert payload["analysis"]["scene_ingestion_time"] != payload["analysis"]["market_ingestion_time"]
    assert payload["analysis"]["readiness"] == "partial"
    assert payload["provenance"]["source"] == "terminal-scene-market-link"
    assert payload["provenance"]["observation_time"] == "2026-12-02T10:00:00Z"
    text = " ".join(payload["warnings"])
    assert "no causal or predictive claim" in text
    assert "unknown coverage" in text
    assert "not public at observation time" in text
    assert "first usable completed bar" in text


def test_scene_market_link_requires_the_verified_catalog_scene(client, monkeypatch, real_market_replay):
    patch_search(monkeypatch, [feature("S2A_OTHER", "2026-12-02T10:00:00Z", 4.0)], [])

    response = read_link(client)

    assert response.status_code == 404
    assert "absent from the public catalog read" in response.json()["detail"]


def test_scene_market_link_marks_history_outside_coverage_unavailable(client, monkeypatch, real_market_replay):
    patch_search(monkeypatch, [feature("S2A_LINK", "2026-11-02T10:00:00Z", 4.0)], [])

    response = read_link(client, date_from="2026-11-02", date_to="2026-11-03")

    assert response.status_code == 200
    payload = response.json()
    assert payload["coverage_status"] == "unavailable"
    assert all(point["close"] is None for point in payload["points"])
    assert all(point["status"] == "unavailable" for point in payload["points"])
    assert payload["analysis"]["readiness"] == "unavailable"
    assert "outside the locally sourced market history coverage" in " ".join(payload["warnings"])


def test_scene_market_link_rejects_synthetic_fixture_instruments(client, monkeypatch, real_market_replay):
    patch_search(monkeypatch, [feature("S2A_LINK", "2026-12-02T10:00:00Z", 4.0)], [])

    response = read_link(client, symbol="SYNTH:GOLD")

    assert response.status_code == 422
    assert "Unresolved real-market instrument spelling" in response.json()["detail"]



def test_first_usable_bar_marks_a_missing_current_day_unfinished():
    import datetime as dt

    bars = [ComparisonBar(time=dt.datetime(2026, 12, 19, tzinfo=dt.UTC), close=10.0, volume=1.0)]
    target = dt.datetime(2026, 12, 20, 12, tzinfo=dt.UTC)
    ingested = dt.datetime(2026, 12, 20, 20, tzinfo=dt.UTC)

    bar, status = first_usable_completed_bar(bars, target, "hyperliquid-24x7", ingested)

    assert bar is None
    assert status == "unfinished"
