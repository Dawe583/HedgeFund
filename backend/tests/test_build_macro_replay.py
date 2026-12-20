import datetime as dt
import json

import pytest

from app.schemas_terminal import TerminalMacroReplayPack
from scripts import build_macro_replay as builder

NOW = dt.datetime(2026, 12, 16, 12, 34, tzinfo=dt.timezone.utc)


def csv_text(series_id: str, rows: list[tuple[str, str]]) -> str:
    lines = [f"observation_date,{series_id}", *[f"{day},{value}" for day, value in rows]]
    return "\n".join(lines) + "\n"


def window_rows(series_id: str) -> str:
    return csv_text(
        series_id,
        [
            ("2026-12-10", "4.90"),
            ("2026-12-11", "4.91"),
            ("2026-12-12", ""),
            ("2026-12-13", "."),
            ("2026-12-14", "4.94"),
            ("2026-12-15", "4.93"),
        ],
    )


def test_build_pack_validates_real_macro_schema_and_keeps_missing_values_absent():
    csv_texts = {series_id: window_rows(series_id) for series_id in builder.SERIES}

    pack = builder.build_pack(csv_texts, builder.SERIES, 6, NOW)

    assert isinstance(pack, TerminalMacroReplayPack)
    assert pack.synthetic is False
    assert pack.replay_pack == "terminal-fred-macro-real-2026-12-16"
    assert [series.provider_series_id for series in pack.macro_series] == ["DGS10", "DGS2"]
    for series_id in builder.SERIES:
        points = [point for point in pack.macro_observations if point.series_id == f"macro:fred:{series_id.lower()}"]
        assert [point.observation_time.date().isoformat() for point in points] == [
            "2026-12-10",
            "2026-12-11",
            "2026-12-14",
            "2026-12-15",
        ]
        assert all(point.observation_time < pack.generated_at for point in points)
        assert points[-1].provenance.query.parameters == {
            "series": series_id,
            "cosd": "2026-12-10",
            "coed": "2026-12-15",
        }
    assert len(pack.source_dataset.sha256) == 64


def test_malformed_or_empty_macro_values_fail_instead_of_becoming_filled():
    malformed = csv_text("DGS10", [("2026-12-10", "not-a-number")])
    with pytest.raises(ValueError, match="malformed numeric value"):
        builder.build_pack({"DGS10": malformed, "DGS2": window_rows("DGS2")}, builder.SERIES, 6, NOW)

    empty = csv_text("DGS10", [("2026-12-10", ""), ("2026-12-11", ".")])
    with pytest.raises(ValueError, match="no numeric observations"):
        builder.build_pack({"DGS10": empty, "DGS2": window_rows("DGS2")}, builder.SERIES, 6, NOW)


def test_out_of_range_and_future_macro_observations_fail_explicitly():
    outside = csv_text("DGS10", [("2026-12-16", "4.91")])
    with pytest.raises(ValueError, match="outside the requested range"):
        builder.build_pack({"DGS10": outside, "DGS2": window_rows("DGS2")}, builder.SERIES, 6, NOW)

    start = end = dt.date(2026, 12, 15)
    with pytest.raises(ValueError, match="future observation"):
        builder.parse_observations(
            "DGS10",
            "macro:fred:dgs10",
            csv_text("DGS10", [("2026-12-15", "4.91")]),
            start,
            end,
            dt.datetime(2026, 12, 15, tzinfo=dt.timezone.utc),
        )


def test_write_pack_uses_exact_keyless_public_queries_and_writes_loadable_owner_file(tmp_path):
    calls = []

    def reader(series_id, start, end):
        calls.append((series_id, start, end))
        return window_rows(series_id)

    out = tmp_path / "fred-macro-replay.local.json"
    pack = builder.write_pack(out, days=6, now=NOW, reader=reader)

    assert calls == [
        ("DGS10", dt.date(2026, 12, 10), dt.date(2026, 12, 15)),
        ("DGS2", dt.date(2026, 12, 10), dt.date(2026, 12, 15)),
    ]
    loaded = TerminalMacroReplayPack.model_validate(json.loads(out.read_text(encoding="utf-8")))
    assert loaded == pack
    assert not (out.with_suffix(out.suffix + ".tmp")).exists()


def test_read_csv_retries_transient_edge_refusals(monkeypatch):
    class Response:
        def __init__(self, status_code, text):
            self.status_code = status_code
            self.text = text

    responses = [
        Response(403, "access denied"),
        Response(200, "observation_date,DGS10\n2026-12-15,4.93\n"),
    ]
    calls = []
    monkeypatch.setattr(
        builder.curl_requests,
        "get",
        lambda *args, **kwargs: (calls.append((args, kwargs)), responses.pop(0))[1],
    )

    text = builder.read_csv("DGS10", dt.date(2026, 12, 10), dt.date(2026, 12, 15))

    assert text.startswith("observation_date,DGS10")
    assert len(calls) == 2
    assert calls[0][1]["impersonate"] == "chrome131"
