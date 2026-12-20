"""T1.5-T1.6 macro history and owner-supplied macro replay tests."""

from __future__ import annotations

import datetime as dt
import json

from terminal_owner_replay import write_owner_replays


def test_synthetic_macro_history_is_chartable_and_preserves_knowledge_semantics(client):
    response = client.get(
        "/api/terminal/macro/history",
        params={
            "series": "SYNTHPOLICY",
            "start_time": "2026-10-01T00:00:00Z",
            "end_time": "2026-12-01T00:00:00Z",
        },
    )
    assert response.status_code == 200
    payload = response.json()
    assert len(payload) == 1
    item = payload[0]
    assert item["series"]["provider_series_id"] == "SYNTHPOLICY"
    assert item["requested_start_time"] == "2026-10-01T00:00:00Z"
    assert item["requested_end_time"] == "2026-12-01T00:00:00Z"
    observations = item["observations"]
    assert [point["observation_time"] for point in observations] == [
        "2026-10-31T00:00:00Z",
        "2026-11-30T00:00:00Z",
    ]
    assert all(point["provenance"]["observation_time"] == point["observation_time"] for point in observations)
    assert all(point["provenance"]["ingestion_time"] for point in observations)
    assert item["provenance"]["source"] == "terminal-macro-history"


def test_macro_history_rejects_unknown_series_and_bad_range(client):
    unknown = client.get("/api/terminal/macro/history", params={"series": "NOPE"})
    assert unknown.status_code == 422
    assert "Unresolved macro series" in unknown.json()["detail"]

    bad_range = client.get(
        "/api/terminal/macro/history",
        params={
            "series": "SYNTHPOLICY",
            "start_time": "2026-12-14T00:00:00Z",
            "end_time": "2026-12-01T00:00:00Z",
        },
    )
    assert bad_range.status_code == 422


def test_macro_history_rejects_naive_time_filters(client):
    response = client.get(
        "/api/terminal/macro/history",
        params={"series": "SYNTHPOLICY", "start_time": "2026-10-01T00:00:00"},
    )

    assert response.status_code == 422
    assert "timezone offset" in response.json()["detail"]


def test_owner_macro_replay_is_optional_and_loads_local_data(client, tmp_path, monkeypatch):
    monkeypatch.setenv("TERMINAL_MACRO_REPLAY_PATH", str(tmp_path / "absent-macro-replay.json"))
    missing = client.get("/api/terminal/replay/macro/fred")
    assert missing.status_code == 503
    assert "automatic public replay builds are disabled" in missing.json()["detail"]

    _market_path, macro_path = write_owner_replays(tmp_path)
    monkeypatch.setenv("TERMINAL_MACRO_REPLAY_PATH", str(macro_path))
    payload = json.loads(macro_path.read_text(encoding="utf-8"))
    response = client.get("/api/terminal/replay/macro/fred")
    assert response.status_code == 200
    assert response.json() == payload

    history = client.get(
        "/api/terminal/macro/history",
        params={
            "series": "OWNERPOLICY",
            "start_time": "2026-12-01T00:00:00Z",
            "end_time": "2026-12-03T00:00:00Z",
        },
    )
    assert history.status_code == 200
    observations = history.json()[0]["observations"]
    assert len(observations) == 3
    assert history.json()[0]["provenance"]["query"]["parameters"]["macro_replay"] == "owner-macro-test"


def test_owner_comparison_overlays_macro_without_causality(client, tmp_path, monkeypatch):
    market_path, macro_path = write_owner_replays(tmp_path)
    monkeypatch.setenv("TERMINAL_MARKET_REPLAY_PATH", str(market_path))
    monkeypatch.setenv("TERMINAL_MACRO_REPLAY_PATH", str(macro_path))
    response = client.get(
        "/api/terminal/comparison",
        params={"symbols": "OWNER:INDUSTRIAL,OWNER:INDEX", "base": "OWNER:INDEX", "macro": "OWNERPOLICY"},
    )
    assert response.status_code == 200
    payload = response.json()
    assert len(payload["series"]) == 2
    assert len(payload["macro_histories"]) == 1

    instrument_times = [point["time"] for point in payload["series"][0]["points"]]
    history = payload["macro_histories"][0]
    assert history["requested_start_time"] == instrument_times[0]
    assert history["requested_end_time"] == instrument_times[-1]
    assert len(history["observations"]) == 3
    assert all(
        instrument_times[0] <= point["observation_time"] <= instrument_times[-1]
        for point in history["observations"]
    )
    assert payload["provenance"]["query"]["parameters"]["market_replay"] == "owner-market-test"
    assert payload["provenance"]["query"]["parameters"]["macro_replay"] == "owner-macro-test"


def test_comparison_macro_filter_uses_actual_final_market_time(client, tmp_path, monkeypatch):
    _market_path, macro_path = write_owner_replays(tmp_path)
    payload = json.loads(macro_path.read_text(encoding="utf-8"))
    point = payload["macro_observations"][0]
    observed = dt.datetime(2026, 12, 5, 12, tzinfo=dt.timezone.utc)
    point["observation_time"] = observed.isoformat().replace("+00:00", "Z")
    for key, offset in {
        "observation_time": dt.timedelta(),
        "publication_time": dt.timedelta(hours=1),
        "availability_time": dt.timedelta(hours=1, minutes=1),
        "ingestion_time": dt.timedelta(hours=1, minutes=2),
        "first_known_time": dt.timedelta(hours=1, minutes=2),
        "revision_time": dt.timedelta(hours=1),
    }.items():
        point["provenance"][key] = (observed + offset).isoformat().replace("+00:00", "Z")
    macro_path.write_text(json.dumps(payload), encoding="utf-8")
    monkeypatch.setenv("TERMINAL_MACRO_REPLAY_PATH", str(macro_path))

    response = client.get(
        "/api/terminal/comparison",
        params={"symbols": "SYNTH:INDEX,SYNTH:GOLD", "macro": "OWNERPOLICY"},
    )

    assert response.status_code == 200
    history = response.json()["macro_histories"][0]
    assert history["requested_end_time"] == "2026-12-05T21:00:00Z"
    assert len(history["observations"]) == 3
    assert history["observations"][-1]["observation_time"] == "2026-12-05T12:00:00Z"


def test_comparison_rejects_unknown_or_extra_macro_series(client):
    unknown = client.get(
        "/api/terminal/comparison",
        params={"symbols": "SYNTH:INDEX,SYNTH:GOLD", "macro": "NOPE"},
    )
    assert unknown.status_code == 422
    assert "Unresolved macro series" in unknown.json()["detail"]

    too_many = client.get(
        "/api/terminal/comparison",
        params={"symbols": "SYNTH:INDEX,SYNTH:GOLD", "macro": "SYNTHPOLICY,OWNERPOLICY,THIRD"},
    )
    assert too_many.status_code == 422
    assert "at most two" in too_many.json()["detail"]


def test_missing_macro_replay_autobuilds_public_cache(client, tmp_path, monkeypatch):
    from app.routers import terminal
    from terminal_owner_replay import owner_macro_payload

    macro_path = tmp_path / "auto-macro-replay.json"
    monkeypatch.setenv("TERMINAL_MACRO_REPLAY_PATH", str(macro_path))
    monkeypatch.setenv("TERMINAL_REPLAY_AUTOBUILD", "1")

    def build(path):
        path.write_text(json.dumps(owner_macro_payload()), encoding="utf-8")

    monkeypatch.setattr(terminal, "build_macro_replay_cache", build)
    response = client.get("/api/terminal/replay/macro/fred")

    assert response.status_code == 200
    assert response.json()["synthetic"] is False
    assert response.json()["replay_pack"] == "owner-macro-test"
    history = client.get("/api/terminal/macro/history", params={"series": "OWNERPOLICY"})
    assert history.status_code == 200
    assert history.json()[0]["provenance"]["query"]["parameters"]["macro_replay"] == "owner-macro-test"


def test_public_macro_replay_outage_is_not_an_invalid_selection(client, tmp_path, monkeypatch):
    from app.routers import terminal

    monkeypatch.setenv("TERMINAL_MACRO_REPLAY_PATH", str(tmp_path / "offline-macro-replay.json"))
    monkeypatch.setenv("TERMINAL_REPLAY_AUTOBUILD", "1")

    def fail(path):
        raise ValueError("fred offline")

    monkeypatch.setattr(terminal, "build_macro_replay_cache", fail)

    history = client.get("/api/terminal/macro/history", params={"series": "DGS10"})
    comparison = client.get(
        "/api/terminal/comparison",
        params={"symbols": "SYNTH:INDEX,SYNTH:GOLD", "macro": "DGS10,DGS2"},
    )
    mixed = client.get(
        "/api/terminal/comparison",
        params={"symbols": "SYNTH:INDEX,SYNTH:GOLD", "macro": "DGS10,SYNTHPOLICY"},
    )
    unknown = client.get(
        "/api/terminal/comparison",
        params={"symbols": "SYNTH:INDEX,SYNTH:GOLD", "macro": "NOPE"},
    )
    synthetic = client.get("/api/terminal/macro/history", params={"series": "SYNTHPOLICY"})

    assert history.status_code == 503
    assert "fred offline" in history.json()["detail"]
    assert comparison.status_code == 200
    body = comparison.json()
    assert len(body["series"]) == 2
    assert body["macro_histories"] == []
    assert len(body["unavailable_macro_series"]) == 2
    assert [item["query"] for item in body["unavailable_macro_series"]] == ["DGS10", "DGS2"]
    unavailable = body["unavailable_macro_series"][0]
    assert unavailable["query"] == "DGS10"
    assert unavailable["provider"] == "fred"
    assert "fred offline" in unavailable["detail"]
    assert unavailable["provenance"]["access_tier"] == "public"

    assert mixed.status_code == 200
    mixed_body = mixed.json()
    assert [item["series"]["provider_series_id"] for item in mixed_body["macro_histories"]] == ["SYNTHPOLICY"]
    assert [item["query"] for item in mixed_body["unavailable_macro_series"]] == ["DGS10"]
    assert unknown.status_code == 422
    assert "Unresolved macro series" in unknown.json()["detail"]
    assert synthetic.status_code == 200
