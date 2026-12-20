"""Build a frozen keyless FRED macro replay from public read-only data.

The output is real downloaded macro history and stays in the ignored
`fixtures/terminal/fred-macro-replay.local.json` path by default. Review
redistribution rights before sharing it. Run from backend/:

    uv run --locked python scripts/build_macro_replay.py
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import io
import json
import math
import sys
from pathlib import Path
from typing import Callable

from curl_cffi import requests as curl_requests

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

SERIES = {
    "DGS10": ("10-Year Treasury Constant Maturity Rate", "percent"),
    "DGS2": ("2-Year Treasury Constant Maturity Rate", "percent"),
}
OUT = Path(__file__).resolve().parents[2] / "fixtures" / "terminal" / "fred-macro-replay.local.json"
DEFAULT_DAYS = 30


def replay_window(days: int, now: dt.datetime) -> tuple[dt.date, dt.date]:
    if days < 2:
        raise ValueError("at least two calendar days are required")
    end = now.date() - dt.timedelta(days=1)
    return end - dt.timedelta(days=days - 1), end


def fred_url(series_id: str, start: dt.date, end: dt.date) -> str:
    return f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}&cosd={start.isoformat()}&coed={end.isoformat()}"


def read_csv(series_id: str, start: dt.date, end: dt.date) -> str:
    # FRED's public CSV is keyless, but its edge often refuses Python TLS
    # fingerprints from cloud egress; use the browser-compatible binding already
    # pulled in by yfinance rather than adding a credentialed API path.
    failure = None
    for _attempt in range(3):
        response = curl_requests.get(fred_url(series_id, start, end), impersonate="chrome131", timeout=20)
        if response.status_code == 200 and response.text.startswith("observation_date,"):
            return response.text
        failure = (
            f"FRED returned HTTP {response.status_code} for {series_id}"
            if response.status_code != 200
            else f"FRED returned malformed CSV for {series_id}"
        )
    raise ValueError(failure)


def provenance(series_id: str, start: dt.date, end: dt.date, now: dt.datetime, observation_time: dt.datetime | None = None) -> TerminalProvenance:
    return TerminalProvenance(
        source="fred-fredgraph-csv",
        provider="fred",
        license="unknown",
        access_tier="public",
        query=TerminalQuery(
            endpoint=fred_url(series_id, start, end),
            parameters={"series": series_id, "cosd": start.isoformat(), "coed": end.isoformat()},
        ),
        observation_time=observation_time,
        publication_time=None,
        availability_time=None,
        ingestion_time=now,
        first_known_time=now,
    )


def parse_observations(
    provider_series_id: str,
    canonical_id: str,
    text: str,
    start: dt.date,
    end: dt.date,
    now: dt.datetime,
) -> tuple[list[MacroObservation], list[dict[str, object]]]:
    reader = csv.DictReader(io.StringIO(text))
    if reader.fieldnames != ["observation_date", provider_series_id]:
        raise ValueError(f"FRED returned unexpected columns for {provider_series_id}")
    observations: list[MacroObservation] = []
    extracted: list[dict[str, object]] = []
    for row in reader:
        try:
            observed_date = dt.date.fromisoformat(row["observation_date"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"FRED returned a malformed observation date for {provider_series_id}") from exc
        if observed_date < start or observed_date > end:
            raise ValueError(f"FRED returned an observation outside the requested range for {provider_series_id}")
        observation_time = dt.datetime.combine(observed_date, dt.time.min, tzinfo=dt.timezone.utc)
        if observation_time >= now:
            raise ValueError(f"FRED returned a future observation for {provider_series_id}")
        value_text = (row.get(provider_series_id) or "").strip()
        if value_text in {"", "."}:
            continue
        try:
            value = float(value_text)
        except ValueError as exc:
            raise ValueError(f"FRED returned a malformed numeric value for {provider_series_id}") from exc
        if not math.isfinite(value):
            raise ValueError(f"FRED returned a non-finite value for {provider_series_id}")
        observations.append(
            MacroObservation(
                schema_version=TERMINAL_CONTRACT_VERSION,
                series_id=canonical_id,
                observation_time=observation_time,
                value=value,
                revision=None,
                provenance=provenance(provider_series_id, start, end, now, observation_time),
            )
        )
        extracted.append({"observation_date": observed_date.isoformat(), "value": value})
    if not observations:
        raise ValueError(f"FRED returned no numeric observations for {provider_series_id}")
    return observations, extracted


def build_pack(
    csv_texts: dict[str, str],
    series: dict[str, tuple[str, str]],
    days: int,
    now: dt.datetime,
) -> TerminalMacroReplayPack:
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    start, end = replay_window(days, now)
    hash_input: dict[str, list[dict[str, object]]] = {}
    macro_series: list[MacroSeries] = []
    observations: list[MacroObservation] = []

    for provider_series_id, (title, units) in series.items():
        if provider_series_id not in csv_texts:
            raise ValueError(f"missing downloaded CSV for {provider_series_id}")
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
                provenance=provenance(provider_series_id, start, end, now),
            )
        )
        series_observations, extracted = parse_observations(
            provider_series_id, canonical_id, csv_texts[provider_series_id], start, end, now
        )
        observations.extend(series_observations)
        hash_input[provider_series_id] = extracted

    digest = hashlib.sha256(
        json.dumps(hash_input, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return TerminalMacroReplayPack(
        schema_version=TERMINAL_CONTRACT_VERSION,
        replay_pack=f"terminal-fred-macro-real-{now.date().isoformat()}",
        generated_at=now,
        synthetic=False,
        source_dataset=TerminalReplaySource(
            name="FRED fredgraph.csv DGS10/DGS2 daily observations",
            urls=[fred_url(series_id, start, end) for series_id in series],
            sha256=digest,
        ),
        macro_series=macro_series,
        macro_observations=observations,
    )


def write_pack(
    out: Path,
    series: dict[str, tuple[str, str]] | None = None,
    days: int = DEFAULT_DAYS,
    *,
    now: dt.datetime | None = None,
    reader: Callable[[str, dt.date, dt.date], str] = read_csv,
) -> TerminalMacroReplayPack:
    selected = series or SERIES
    generated_at = now or dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
    start, end = replay_window(days, generated_at)
    csv_texts = {series_id: reader(series_id, start, end) for series_id in selected}
    pack = build_pack(csv_texts, selected, days, generated_at)
    out.parent.mkdir(parents=True, exist_ok=True)
    temporary = out.with_suffix(out.suffix + ".tmp")
    temporary.write_text(json.dumps(pack.model_dump(mode="json"), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(out)
    return pack


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days", type=int, default=DEFAULT_DAYS, help="calendar days ending yesterday")
    parser.add_argument("--out", type=Path, default=OUT, help="owner-local output path")
    args = parser.parse_args()
    pack = write_pack(args.out, days=args.days)
    print(
        f"wrote {args.out} with {len(pack.macro_observations)} observations for {len(pack.macro_series)} series, "
        f"sha256 {pack.source_dataset.sha256}; keep this macro data out of Git"
    )


if __name__ == "__main__":
    main()
