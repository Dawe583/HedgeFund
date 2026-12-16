"""Owner-supplied replay payloads generated in memory for tests.

They reuse the synthetic contract shapes with owner names; no real market or
macro observations are stored in the public test suite.
"""

import datetime as dt
import hashlib
import json
from pathlib import Path

FIXTURE_PATH = Path(__file__).resolve().parents[2] / "fixtures" / "terminal" / "t0-contracts.json"


def _ownerize(value):
    if isinstance(value, dict):
        return {key: _ownerize(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_ownerize(item) for item in value]
    if isinstance(value, str):
        return value.replace("synthetic", "owner").replace("SYNTH", "OWNER").replace("Synthetic", "Owner")
    return value


def _digest(label: str) -> str:
    return hashlib.sha256(label.encode()).hexdigest()


def owner_market_payload() -> dict:
    fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    instruments = _ownerize(fixture["instruments"][:2])
    for instrument in instruments:
        instrument["market_timezone"] = "UTC"
        instrument["calendar"] = "owner-24x7"
    bar_series = _ownerize(fixture["bar_series"][:2])
    for series in bar_series:
        for bar in series["bars"]:
            bar["time"] = bar["time"].replace("T21:00:00Z", "T00:00:00Z")
    return {
        "schema_version": "terminal-v1",
        "replay_pack": "owner-market-test",
        "generated_at": "2026-12-01T00:00:00Z",
        "synthetic": False,
        "source_dataset": {
            "name": "owner-supplied test market replay",
            "urls": ["file://owner/market-replay.json"],
            "sha256": _digest("owner-market-test"),
        },
        "instruments": instruments,
        "bar_series": bar_series,
    }


def owner_macro_payload() -> dict:
    fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    observations = _ownerize(fixture["macro_observations"])
    for index, point in enumerate(observations):
        observed = dt.datetime(2026, 12, 1 + index, tzinfo=dt.timezone.utc)
        provenance = point["provenance"]
        for key, value in {
            "observation_time": observed,
            "publication_time": observed + dt.timedelta(hours=1),
            "availability_time": observed + dt.timedelta(hours=1, minutes=1),
            "ingestion_time": observed + dt.timedelta(hours=1, minutes=2),
            "first_known_time": observed + dt.timedelta(hours=1, minutes=2),
            "revision_time": observed + dt.timedelta(hours=1),
        }.items():
            provenance[key] = value.isoformat().replace("+00:00", "Z")
        point["observation_time"] = observed.isoformat().replace("+00:00", "Z")
    return {
        "schema_version": "terminal-v1",
        "replay_pack": "owner-macro-test",
        "generated_at": "2026-12-01T00:00:00Z",
        "synthetic": False,
        "source_dataset": {
            "name": "owner-supplied test macro replay",
            "urls": ["file://owner/macro-replay.json"],
            "sha256": _digest("owner-macro-test"),
        },
        "macro_series": _ownerize(fixture["macro_series"]),
        "macro_observations": observations,
    }


def write_owner_replays(tmp_path: Path) -> tuple[Path, Path]:
    market = tmp_path / "market-replay.json"
    macro = tmp_path / "macro-replay.json"
    market.write_text(json.dumps(owner_market_payload()), encoding="utf-8")
    macro.write_text(json.dumps(owner_macro_payload()), encoding="utf-8")
    return market, macro
