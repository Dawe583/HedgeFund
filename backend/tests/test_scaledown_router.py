"""The ScaleDown research endpoint reports the notes file, and nothing else.

The research loop writes `docs/research/scaledown-notes.md` on its own
schedule, so every test hands the router a file of its own: the desk's diary
changes under a running suite, and a test that read it would be reporting on
what the loop happened to do today.
"""

from __future__ import annotations

import pathlib

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.routers import scaledown


@pytest.fixture()
def client():
    return TestClient(app)


@pytest.fixture()
def notes(tmp_path, monkeypatch) -> pathlib.Path:
    """The notes path the router reads, pointed at a file the test owns."""
    path = tmp_path / "scaledown-notes.md"
    monkeypatch.setattr(scaledown, "NOTES", path)
    return path


def _write(path: pathlib.Path, *sections: tuple[str, str, str]) -> pathlib.Path:
    """Write sections exactly as `scaledown_research.run_once` appends them."""
    path.write_text(
        "".join(f"\n## {stamp} — {tool}\n\n{text}\n" for stamp, tool, text in sections),
        encoding="utf-8",
    )
    return path


def test_a_missing_notes_file_is_an_empty_desk(client, notes):
    """The loop has not run yet: no notes, no update time, no 404 to handle."""
    assert not notes.exists()
    r = client.get("/api/scaledown/research")
    assert r.status_code == 200
    assert r.json() == {"notes": [], "updated_at": None}


def test_one_note_carries_its_stamp_its_tool_and_its_text(client, notes):
    _write(notes, ("2026-12-02 22:02 UTC", "family_verdicts", "BTCUSDT validated."))
    r = client.get("/api/scaledown/research")
    assert r.status_code == 200
    assert r.json() == {
        "notes": [{"stamp": "2026-12-02 22:02 UTC", "tool": "family_verdicts", "text": "BTCUSDT validated."}],
        "updated_at": "2026-12-02 22:02 UTC",
    }


def test_every_note_is_reported_in_the_order_it_was_written(client, notes):
    """Three sections, the middle one with a `###` and a blank line in it: the
    text ends at the next heading, not at the next line that starts with `#`."""
    _write(
        notes,
        ("2026-12-02 21:47 UTC", "alpha_bench", "The bench is not ready."),
        ("2026-12-02 22:02 UTC", "family_verdicts", "Key findings:\n\n### BTCUSDT\nValidated."),
        ("2026-12-02 22:10 UTC", "market_snapshot", "20 bars read."),
    )
    body = client.get("/api/scaledown/research").json()

    assert [n["stamp"] for n in body["notes"]] == [
        "2026-12-02 21:47 UTC",
        "2026-12-02 22:02 UTC",
        "2026-12-02 22:10 UTC",
    ]
    assert [n["tool"] for n in body["notes"]] == ["alpha_bench", "family_verdicts", "market_snapshot"]
    assert body["notes"][1]["text"] == "Key findings:\n\n### BTCUSDT\nValidated."
    assert body["updated_at"] == "2026-12-02 22:10 UTC"


def test_a_heading_the_loop_did_not_write_keeps_its_note(client, notes):
    """A section with no `— tool` still opens: its heading is its stamp, it has
    no tool, and the note under it is not dropped."""
    notes.write_text("## Handwritten\n\nCheck the funding window.\n", encoding="utf-8")
    body = client.get("/api/scaledown/research").json()

    assert body == {
        "notes": [{"stamp": "Handwritten", "tool": "", "text": "Check the funding window."}],
        "updated_at": "Handwritten",
    }


def test_a_file_with_no_note_at_all_is_still_an_empty_desk(client, notes):
    """Text before the first heading belongs to no note, so there is none."""
    notes.write_text("Notes to self, no sections yet.\n", encoding="utf-8")
    assert client.get("/api/scaledown/research").json() == {"notes": [], "updated_at": None}


def test_the_answer_names_no_path_and_no_configured_value(client, notes, monkeypatch):
    """A LAN dashboard reads this, so the reply carries the notes and nothing
    about where they live or what this process was configured with."""
    monkeypatch.setenv("SCALEDOWN_API_KEY", "sd-live-should-never-leave")
    _write(notes, ("2026-12-02 22:02 UTC", "alpha_bench", "Nothing to report."))

    body = client.get("/api/scaledown/research").text
    assert "sd-live-should-never-leave" not in body
    assert str(notes.parent) not in body
    assert str(scaledown.NOTES.parent) not in body


def test_the_status_route_is_still_the_one_main_serves(client):
    """`/api/scaledown/status` stays where it was written — one route, not two
    with the same path, which FastAPI would serve by whichever came first."""
    paths = [r.path for r in app.routes if getattr(r, "path", "").startswith("/api/scaledown/")]
    assert paths.count("/api/scaledown/status") == 1
    assert paths.count("/api/scaledown/research") == 1


def test_card_fields_are_a_validated_proposal(client, monkeypatch):
    """The endpoint returns what the pure function proposes, and nothing else."""
    from app import scaledown_chat

    monkeypatch.setattr(
        scaledown_chat,
        "card_fields",
        lambda text: {"amount": "100", "ticker": "BTC", "side": "buy"},
    )
    r = client.post("/api/scaledown/card-fields", json={"text": "buy 100 BTC"})
    assert r.status_code == 200
    assert r.json() == {
        "fields": {"amount": "100", "ticker": "BTC", "side": "buy"}
    }


def test_card_fields_without_a_key_are_none(client, monkeypatch):
    """No key is the old path: a proposal of nothing, never a guessed card."""
    from app import scaledown_chat

    monkeypatch.setattr(scaledown_chat, "card_fields", lambda text: None)
    r = client.post("/api/scaledown/card-fields", json={"text": "buy 100 BTC"})
    assert r.status_code == 200
    assert r.json() == {"fields": None}
