"""T1.1-T1.2 identity resolution and comparison read-model tests."""

from __future__ import annotations

import datetime as dt
import json
import math
import statistics
from pathlib import Path

FIXTURE_PATH = Path(__file__).resolve().parents[2] / "fixtures" / "terminal" / "t0-contracts.json"


def fixture_payload() -> dict:
    return json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))


def test_identity_resolver_accepts_canonical_provider_and_venue_spellings(client):
    for spelling in (
        "SYNTH:INDEX",
        "synth:index",
        "instrument:synthetic-index",
        "synthetic:SYNTH:INDEX",
        "Synthetic Broad Index",
    ):
        response = client.get("/api/terminal/instruments/resolve", params={"q": spelling})
        assert response.status_code == 200, spelling
        payload = response.json()
        assert payload["status"] == "resolved"
        assert payload["instrument"]["instrument_id"] == "instrument:synthetic-index"
        assert payload["instrument"]["canonical_symbol"] == "SYNTH:INDEX"
        assert payload["confidence"] == 1.0
        assert payload["instrument"]["asset_class"]
        assert payload["instrument"]["currency"]
        assert payload["instrument"]["exchange"]
        assert payload["instrument"]["calendar"]
        assert payload["provenance"]["query"]["parameters"] == {"query": spelling}

    canonical = client.get("/api/terminal/instruments/resolve", params={"q": "SYNTH:INDEX"}).json()
    assert canonical["matched_provider_symbol"] is None
    provider = client.get("/api/terminal/instruments/resolve", params={"q": "synthetic:SYNTH:INDEX"}).json()
    assert provider["matched_provider_symbol"]["provider"] == "synthetic-market"


def test_identity_resolver_keeps_unknown_spellings_unknown(client):
    response = client.get("/api/terminal/instruments/resolve", params={"q": "NOT:A:SYMBOL"})
    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "unknown"
    assert payload["instrument"] is None
    assert payload["confidence"] == 0.0
    assert payload["candidate_instrument_ids"] == []


def test_comparison_aligns_union_calendar_and_keeps_missing_bars_unknown(client):
    response = client.get(
        "/api/terminal/comparison",
        params={"symbols": "SYNTH:INDUSTRIAL,SYNTH:INDEX,SYNTH:GOLD", "base": "SYNTH:INDEX"},
    )
    assert response.status_code == 200
    payload = response.json()

    assert payload["comparison_set"]["instrument_ids"] == [
        "instrument:synthetic-industrial",
        "instrument:synthetic-index",
        "instrument:synthetic-gold",
    ]
    assert payload["comparison_set"]["base_instrument_id"] == "instrument:synthetic-index"
    assert payload["comparison_set"]["alignment"] == {
        "timeframe": "1d",
        "price_basis": "close",
        "normalization": "first-close",
        "missing_data": "unknown",
    }

    series = {item["instrument_id"]: item for item in payload["series"]}
    assert len(series) == 3
    assert all(item["schema_version"] == "terminal-v1" for item in payload["series"])
    gold = series["instrument:synthetic-gold"]
    assert len(gold["points"]) == 5
    missing = [point for point in gold["points"] if point["close"] is None]
    assert len(missing) == 1
    assert missing[0]["time"] == "2026-12-03T00:00:00Z"
    assert missing[0]["normalized_close"] is None
    assert missing[0]["period_return"] is None
    assert missing[0]["volume"] is None
    assert gold["unknown_times"] == ["2026-12-03T00:00:00Z"]
    assert gold["points"][3]["period_return"] is None

    industrial = series["instrument:synthetic-industrial"]
    assert industrial["points"][0]["normalized_close"] == 1.0
    assert abs(industrial["points"][1]["period_return"] - -0.02) < 1e-12
    assert abs(industrial["metrics"]["total_return"] - 0.02) < 1e-12
    assert industrial["metrics"]["max_drawdown"] > 0
    assert industrial["metrics"]["annualized_volatility"] is not None
    assert industrial["metrics"]["average_volume"] > 0

    for instrument in payload["instruments"]:
        assert instrument["provenance"]["ingestion_time"]
        assert instrument["provenance"]["first_known_time"] >= instrument["provenance"]["ingestion_time"]


def test_comparison_rejects_duplicate_unknown_and_nonmember_base(client):
    duplicate = client.get("/api/terminal/comparison", params={"symbols": "SYNTH:INDEX,SYNTH:INDEX"})
    assert duplicate.status_code == 422

    unknown = client.get("/api/terminal/comparison", params={"symbols": "SYNTH:INDEX,NOPE"})
    assert unknown.status_code == 422
    assert "Unresolved" in unknown.json()["detail"]

    outside_base = client.get(
        "/api/terminal/comparison",
        params={"symbols": "SYNTH:INDEX,SYNTH:GOLD", "base": "SYNTH:INDUSTRIAL"},
    )
    assert outside_base.status_code == 422
    assert "member" in outside_base.json()["detail"]

    aliases = client.get(
        "/api/terminal/comparison",
        params={
            "symbols": "SYNTH:INDEX,synthetic:SYNTH:INDEX,instrument:synthetic-index,SYNTH:GOLD,synthetic:SYNTH:GOLD,instrument:synthetic-gold",
        },
    )
    assert aliases.status_code == 200
    assert len(aliases.json()["comparison_set"]["instrument_ids"]) == 2

    no_base = client.get("/api/terminal/comparison", params={"symbols": "SYNTH:INDEX,SYNTH:GOLD"}).json()
    with_base = client.get(
        "/api/terminal/comparison",
        params={"symbols": "SYNTH:INDEX,SYNTH:GOLD", "base": "SYNTH:INDEX"},
    ).json()
    assert no_base["comparison_set"]["comparison_set_id"] != with_base["comparison_set"]["comparison_set_id"]


def test_mixed_calendar_comparison_keeps_each_series_session_returns(client, tmp_path, monkeypatch):
    from terminal_owner_replay import write_owner_replays

    market_path, _ = write_owner_replays(tmp_path)
    monkeypatch.setenv("TERMINAL_MARKET_REPLAY_PATH", str(market_path))

    response = client.get("/api/terminal/comparison", params={"symbols": "SYNTH:INDEX,OWNER:INDEX"})

    assert response.status_code == 200
    series = {item["instrument_id"]: item for item in response.json()["series"]}
    for instrument_id in ("instrument:synthetic-index", "instrument:owner-index"):
        returns = [point["period_return"] for point in series[instrument_id]["points"] if point["period_return"] is not None]
        assert len(returns) == 4
        assert series[instrument_id]["metrics"]["annualized_volatility"] is not None
    owner_returns = [point["period_return"] for point in series["instrument:owner-index"]["points"] if point["period_return"] is not None]
    expected_owner_volatility = statistics.stdev(owner_returns) * math.sqrt(365)
    assert abs(series["instrument:owner-index"]["metrics"]["annualized_volatility"] - expected_owner_volatility) < 1e-12


def test_fixture_pack_carries_sorted_complete_input_bars(client):
    response = client.get("/api/terminal/contracts/t0-fixture")
    assert response.status_code == 200
    payload = response.json()
    assert payload == fixture_payload()
    series = {item["instrument_id"]: item for item in payload["bar_series"]}
    assert len(series) == 3
    for item in series.values():
        times = [bar["time"] for bar in item["bars"]]
        assert times == sorted(times)
        assert len(times) == len(set(times))
        assert all(bar["close"] > 0 for bar in item["bars"])
        last_close = dt.datetime.fromisoformat(times[-1].replace("Z", "+00:00"))
        first_known = dt.datetime.fromisoformat(item["provenance"]["first_known_time"].replace("Z", "+00:00"))
        assert first_known >= last_close
    assert [bar["time"] for bar in series["instrument:synthetic-gold"]["bars"]] == [
        "2026-12-01T21:00:00Z",
        "2026-12-02T21:00:00Z",
        "2026-12-04T21:00:00Z",
        "2026-12-05T21:00:00Z",
    ]


def test_owner_market_replay_is_optional_and_loads_local_data(client, tmp_path, monkeypatch):
    monkeypatch.setenv("TERMINAL_MARKET_REPLAY_PATH", str(tmp_path / "absent-replay.json"))
    missing = client.get("/api/terminal/replay/hyperliquid")
    assert missing.status_code == 503
    assert "automatic public replay builds are disabled" in missing.json()["detail"]
    assert client.get("/api/terminal/instruments/resolve", params={"q": "OWNER:INDEX"}).json()["status"] == "unknown"

    from terminal_owner_replay import write_owner_replays

    market_path, _ = write_owner_replays(tmp_path)
    monkeypatch.setenv("TERMINAL_MARKET_REPLAY_PATH", str(market_path))
    payload = json.loads(market_path.read_text(encoding="utf-8"))
    response = client.get("/api/terminal/replay/hyperliquid")
    assert response.status_code == 200
    assert response.json() == payload

    resolved = client.get("/api/terminal/instruments/resolve", params={"q": "OWNER:INDEX"}).json()
    assert resolved["status"] == "resolved"
    assert resolved["instrument"]["instrument_id"] == "instrument:owner-index"

    comparison = client.get(
        "/api/terminal/comparison",
        params={"symbols": "OWNER:INDUSTRIAL,OWNER:INDEX", "base": "OWNER:INDEX"},
    )
    assert comparison.status_code == 200
    body = comparison.json()
    assert body["comparison_set"]["instrument_ids"] == [
        "instrument:owner-industrial",
        "instrument:owner-index",
    ]
    assert len(body["series"]) == 2
    assert all(item["points"] for item in body["series"])
    assert all(item["metrics"]["total_return"] is not None for item in body["series"])


def test_missing_market_replay_autobuilds_public_cache(client, tmp_path, monkeypatch):
    from app.routers import terminal
    from terminal_owner_replay import owner_market_payload

    market_path = tmp_path / "auto-market-replay.json"
    monkeypatch.setenv("TERMINAL_MARKET_REPLAY_PATH", str(market_path))
    monkeypatch.setenv("TERMINAL_REPLAY_AUTOBUILD", "1")

    def build(path):
        path.write_text(json.dumps(owner_market_payload()), encoding="utf-8")

    monkeypatch.setattr(terminal, "build_market_replay_cache", build)
    response = client.get("/api/terminal/replay/hyperliquid")

    assert response.status_code == 200
    assert response.json()["synthetic"] is False
    assert response.json()["replay_pack"] == "owner-market-test"
    assert client.get("/api/terminal/instruments/resolve", params={"q": "OWNER:INDEX"}).json()["status"] == "resolved"


def test_market_replay_bootstrap_failure_is_visible_and_briefly_cached(client, tmp_path, monkeypatch):
    from app.routers import terminal

    market_path = tmp_path / "failing-market-replay.json"
    monkeypatch.setenv("TERMINAL_MARKET_REPLAY_PATH", str(market_path))
    monkeypatch.setenv("TERMINAL_REPLAY_AUTOBUILD", "1")
    calls = []

    def fail(path):
        calls.append(path)
        raise ValueError("public provider offline")

    monkeypatch.setattr(terminal, "build_market_replay_cache", fail)
    first = client.get("/api/terminal/replay/hyperliquid")
    second = client.get("/api/terminal/replay/hyperliquid")

    assert first.status_code == 503
    assert second.status_code == 503
    assert "public provider offline" in first.json()["detail"]
    assert len(calls) == 1


def test_public_market_replay_outage_is_not_an_invalid_selection(client, tmp_path, monkeypatch):
    from app.routers import terminal

    monkeypatch.setenv("TERMINAL_MARKET_REPLAY_PATH", str(tmp_path / "offline-market-replay.json"))
    monkeypatch.setenv("TERMINAL_REPLAY_AUTOBUILD", "1")

    def fail(path):
        raise ValueError("hyperliquid offline")

    monkeypatch.setattr(terminal, "build_market_replay_cache", fail)

    resolution = client.get("/api/terminal/instruments/resolve", params={"q": "xyz:SP500"})
    venue_resolution = client.get("/api/terminal/instruments/resolve", params={"q": "xyz:xyz:SP500"})
    comparison = client.get("/api/terminal/comparison", params={"symbols": "xyz:SP500,xyz:GOLD"})
    synthetic = client.get("/api/terminal/comparison", params={"symbols": "SYNTH:INDEX,SYNTH:GOLD"})

    assert resolution.status_code == 503
    assert "hyperliquid offline" in resolution.json()["detail"]
    assert venue_resolution.status_code == 503
    assert comparison.status_code == 503
    assert "hyperliquid offline" in comparison.json()["detail"]
    assert synthetic.status_code == 200
