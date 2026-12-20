"""Build the frozen keyless FRED macro replay fixture.

The artifact is small, real and replayable: the exact public fredgraph.csv
queries are carried in provenance, and the payload hash covers the canonical
extracted observations for each series. It writes an ignored owner-local file;
review redistribution rights before sharing the output. Run from backend/:

    uv run --locked python scripts/build_macro_replay.py
"""

from __future__ import annotations

import csv
import datetime as dt
import hashlib
import io
import json
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.schemas_terminal import (
    MacroObservation,
    MacroSeries,
    TERMINAL_CONTRACT_VERSION,
    TerminalMacroReplayPack,
    TerminalProvenance,
    TerminalQuery,
    TerminalReplaySource,
)

START = dt.date(2026, 11, 15)
END = dt.date(2026, 12, 14)
SERIES = {
    "DGS10": ("10-Year Treasury Constant Maturity Rate", "percent"),
    "DGS2": ("2-Year Treasury Constant Maturity Rate", "percent"),
}
OUT = Path(__file__).resolve().parents[2] / "fixtures" / "terminal" / "fred-macro-replay.local.json"


def fred_url(series_id: str) -> str:
    return f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}&cosd={START.isoformat()}&coed={END.isoformat()}"


def read_csv(series_id: str) -> str:
    with urllib.request.urlopen(fred_url(series_id), timeout=20) as response:  # noqa: S310 - fixed public HTTPS read
        return response.read().decode("utf-8")


def provenance(series_id: str, now: dt.datetime, observation_time: dt.datetime | None = None) -> TerminalProvenance:
    return TerminalProvenance(
        source="fred-fredgraph-csv",
        provider="fred",
        license="unknown",
        access_tier="public",
        query=TerminalQuery(
            endpoint=fred_url(series_id),
            parameters={"series": series_id, "cosd": START.isoformat(), "coed": END.isoformat()},
        ),
        observation_time=observation_time,
        publication_time=None,
        availability_time=None,
        ingestion_time=now,
        first_known_time=now,
    )


def main() -> None:
    now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
    hash_input: dict[str, list[dict[str, object]]] = {}
    macro_series: list[MacroSeries] = []
    observations: list[MacroObservation] = []

    for provider_series_id, (title, units) in SERIES.items():
        text = read_csv(provider_series_id)
        hash_input[provider_series_id] = []
        canonical_id = f"macro:fred:{provider_series_id.lower()}"
        macro_series.append(
            MacroSeries(
                schema_version=TERMINAL_CONTRACT_VERSION,
                series_id=canonical_id,
                provider_series_id=provider_series_id,
                title=title,
                units=units,
                frequency="daily",
                observation_time_kind="timestamp",
                seasonal_adjustment="not seasonally adjusted",
                provenance=provenance(provider_series_id, now),
            )
        )
        for row in csv.DictReader(io.StringIO(text)):
            value_text = row[provider_series_id].strip()
            if not value_text:
                continue
            observation_time = dt.datetime.fromisoformat(row["observation_date"]).replace(tzinfo=dt.timezone.utc)
            value = float(value_text)
            hash_input[provider_series_id].append({"observation_date": row["observation_date"], "value": value})
            observations.append(
                MacroObservation(
                    schema_version=TERMINAL_CONTRACT_VERSION,
                    series_id=canonical_id,
                    observation_time=observation_time,
                    value=value,
                    revision=None,
                    provenance=provenance(provider_series_id, now, observation_time),
                )
            )

    digest = hashlib.sha256(
        json.dumps(hash_input, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    pack = TerminalMacroReplayPack(
        schema_version=TERMINAL_CONTRACT_VERSION,
        replay_pack="terminal-fred-macro-real-2026-12-16",
        generated_at=now,
        synthetic=False,
        source_dataset=TerminalReplaySource(
            name="FRED fredgraph.csv DGS10/DGS2 daily observations",
            urls=[fred_url(series_id) for series_id in SERIES],
            sha256=digest,
        ),
        macro_series=macro_series,
        macro_observations=observations,
    )
    OUT.write_text(json.dumps(pack.model_dump(mode="json"), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"wrote {OUT} with {len(observations)} observations, sha256 {digest}")


if __name__ == "__main__":
    main()
