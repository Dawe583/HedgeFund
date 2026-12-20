"""The prompt lab's two case sets: the golden ones by default, the desk's own
recorded events on request.

Two things this file pins. First, `run()` without a case set asks exactly the
cases `scaledown_eval` asks, so a variant's number and `/eval`'s number keep
meaning the same thing, and the whole-number bound an API caller sends keeps
bounding that same set. Second, `load_ops_cases()` reads persisted `events`
rows `mode=ro` and turns them into cases whose expectations are fields the
desk already recorded — never a label this module invented, never a file a
read created, and never a database written by a read.

The fakes are the task models a key turns on: `conftest.py`'s
`_scaledown_is_off` is the floor, so a test that forgets one gets a gateway
with no key and pays nothing.
"""

from __future__ import annotations

import pathlib
import sqlite3
from contextlib import closing

import pytest

import scaledown_eval
from scaledown import gateway as gateway_mod
from scaledown import prompt_lab
from trading import scaledown_events

# What the fake extractor answers. Every field is a non-empty string, because
# `scaledown_eval.score` calls an extract answer without one a schema failure.
EXTRACTION = {
    "kind": "flows",
    "symbol": "BTCUSDT",
    "impact": "high",
    "summary": "Spot bitcoin ETFs took in $1.2 billion.",
    "title": "ETF inflows",
}


@pytest.fixture(autouse=True)
def ops_db(tmp_path, monkeypatch) -> pathlib.Path:
    """Every test owns the ops file the lab keeps its runs in."""
    path = tmp_path / "scaledown_ops.db"
    monkeypatch.setattr(prompt_lab, "OPS_DB", path)
    return path


def _refuse(what: str):
    def refuse(*args, **kwargs):
        raise AssertionError(f"{what} was called and should not have been")

    return refuse


def _keyed(monkeypatch) -> dict:
    """A keyed desk whose three task models answer the golden cases, and a log.

    The answers are the golden cases' own expectations — a fake that answered
    otherwise would measure the fake.
    """
    seen: dict = {"summarize": [], "extract": [], "classify": []}

    def fake_summarize(text, *, max_tokens=1000):
        seen["summarize"].append(text)
        return "The Fed held at 4.25%-4.50%."

    def fake_extract(text, schema, *, system=None):
        seen["extract"].append({"text": text, "system": system})
        return {"events": [dict(EXTRACTION)]}

    def fake_classify(text, labels, *, multi_label=False):
        seen["classify"].append(text)
        return {"top_label": "noise" if "proof-of-reserves" in text else "high"}

    monkeypatch.setattr(gateway_mod, "summarize", fake_summarize)
    monkeypatch.setattr(gateway_mod, "extract", fake_extract)
    monkeypatch.setattr(gateway_mod, "classify", fake_classify)
    monkeypatch.setattr(gateway_mod, "enabled", lambda: True)
    return seen


def _event(**fields) -> dict:
    """One event as the desk records it, with the fields a test overrides."""
    return {
        "symbol": "BTCUSDT",
        "kind": "flows",
        "impact": "high",
        "title": "Spot bitcoin ETFs took in $1.2 billion",
        "summary": "The largest single day since launch.",
    } | fields


def _recorded(tmp_path, events, name: str = "scaledown_ops.db") -> pathlib.Path:
    """Rows written by the desk's own writer, so the table is the real one."""
    path = tmp_path / name
    scaledown_events.save(
        [dict(event, hash=scaledown_events.event_hash(event)) for event in events], path
    )
    return path


# --- The golden set is still what a run asks when nobody says otherwise -----


def test_without_a_case_set_a_run_asks_the_golden_cases(monkeypatch):
    seen = _keyed(monkeypatch)

    run = prompt_lab.run("baseline")

    assert prompt_lab.golden() is scaledown_eval.GOLDEN, "one set, not a copy"
    assert run["cases"] == len(scaledown_eval.GOLDEN)
    assert run["score"] == 1.0, "every golden case answered what it expects"
    assert seen["summarize"] == [scaledown_eval.GOLDEN[0]["input"]]
    assert [entry["text"] for entry in seen["extract"]] == [scaledown_eval.GOLDEN[1]["input"]]
    assert len(seen["classify"]) == 2, "the two classify cases ran under every variant"


def test_a_whole_number_still_bounds_how_many_golden_cases_run(monkeypatch):
    seen = _keyed(monkeypatch)

    run = prompt_lab.run("baseline", cases=2)

    assert run["cases"] == 2
    assert run["model"] == "extract+summarize"
    assert not seen["classify"], "the bound is the whole set's, not a case set's"


# --- A given case set is asked instead of the golden ones -------------------


def test_a_given_case_set_is_asked_and_scored_instead_of_the_golden_ones(monkeypatch):
    seen = _keyed(monkeypatch)
    answered = {
        "id": "ops-event-7",
        "model": "extract",
        "input": "A bridge was drained of $60m.",
        "expect": {"kind": "flows"},
    }
    not_answered = {
        "id": "ops-event-8",
        "model": "extract",
        "input": "An exchange listed a new token.",
        "expect": {"kind": "hack"},
    }

    run = prompt_lab.run("baseline", cases=[answered, not_answered])

    assert run["status"] == "ok"
    assert run["cases"] == 2
    assert run["model"] == "extract"
    assert [entry["text"] for entry in seen["extract"]] == [
        answered["input"],
        not_answered["input"],
    ]
    assert not seen["summarize"] and not seen["classify"], "the golden cases were not asked"
    assert [row["case_id"] for row in run["rows"]] == ["ops-event-7", "ops-event-8"]
    assert [row["exact_ok"] for row in run["rows"]] == [True, False]
    assert run["score"] == 0.75, "one exact answer of two, schema holding both"


def test_an_empty_case_set_asks_nothing_and_writes_nothing(monkeypatch, ops_db):
    monkeypatch.setattr(gateway_mod, "summarize", _refuse("summarize"))
    monkeypatch.setattr(gateway_mod, "extract", _refuse("extract"))
    monkeypatch.setattr(gateway_mod, "classify", _refuse("classify"))

    run = prompt_lab.run("baseline", cases=[])

    # `no_cases`, not `disabled`: the desk's key is not what stopped this run.
    assert run["status"] == "no_cases"
    assert run["at"] is None, "nothing was written"
    assert run["score"] is None, "nothing was measured, so there is no number"
    assert run["cases"] == 0 and run["rows"] == []
    assert not ops_db.exists()


@pytest.mark.parametrize(
    "cases",
    [
        [{"model": "extract", "input": "x"}],
        [{"id": "a", "input": "x"}],
        [{"id": "a", "model": "nope", "input": "x"}],
        [{"id": "a", "model": "extract"}],
        [{"id": "a", "model": "extract", "input": "x"}] * (prompt_lab.MAX_CASES + 1),
        "not a case set",
        {"id": "a", "model": "extract", "input": "x"},
    ],
)
def test_a_case_set_that_is_not_cases_is_refused_by_the_module(cases):
    with pytest.raises(ValueError):
        prompt_lab.run("baseline", cases=cases)


# --- The desk's own recorded events, read and never written -----------------


def test_a_missing_ops_store_is_no_cases_and_no_new_file(tmp_path):
    missing = tmp_path / "gone.db"

    assert prompt_lab.load_ops_cases(missing) == []
    assert not missing.exists(), "a read does not create the file it could not read"


def test_an_ops_store_without_the_events_table_is_no_cases(tmp_path):
    path = tmp_path / "ops.db"
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("CREATE TABLE prompt_experiments (id INTEGER PRIMARY KEY)")
    before = path.read_bytes()

    assert prompt_lab.load_ops_cases(path) == []
    assert path.read_bytes() == before, "a read writes nothing"


def test_a_recorded_event_becomes_a_case_carrying_its_recorded_fields(tmp_path):
    path = _recorded(tmp_path, [_event()])

    cases = prompt_lab.load_ops_cases(path)

    assert len(cases) == 1
    case = cases[0]
    assert case["id"] == "ops-event-1", "the row is the identity of the case"
    assert case["model"] == "extract"
    assert case["symbol"] == "BTCUSDT"
    assert case["kind"] == "flows"
    assert case["impact"] == "high"
    assert case["title"] == "Spot bitcoin ETFs took in $1.2 billion"
    assert case["summary"] == "The largest single day since launch."
    assert case["title"] in case["input"] and case["summary"] in case["input"]
    assert case["expect"] == {"kind": "flows"}, "the recorded kind is the expectation"
    assert "expect_label" not in case, (
        "impact is the classifier's own past answer, not a label to score against"
    )


def test_a_recorded_value_outside_the_vocabulary_is_not_an_expectation(tmp_path):
    path = _recorded(tmp_path, [_event()])
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("UPDATE events SET kind='garbage', impact='unknown'")

    case = prompt_lab.load_ops_cases(path)[0]

    assert case["kind"] == "garbage", "the row is read as it was kept"
    assert case["impact"] == "unknown"
    assert "expect" not in case, "no expectation this module invented"
    assert "expect_label" not in case


def test_the_load_is_bounded_and_newest_first(tmp_path):
    path = _recorded(tmp_path, [_event(title=f"Story {index}") for index in range(3)])

    cases = prompt_lab.load_ops_cases(path, limit=2)

    assert len(cases) == 2
    ids = [int(case["id"].removeprefix("ops-event-")) for case in cases]
    assert ids == sorted(ids, reverse=True), "one batch shares a stamp; id breaks the tie"


def test_the_default_limit_is_twelve(tmp_path):
    path = _recorded(tmp_path, [_event(title=f"Story {index}") for index in range(14)])

    assert len(prompt_lab.load_ops_cases(path)) == 12


@pytest.mark.parametrize("limit", [0, -1, prompt_lab.MAX_CASES + 1, True, "3"])
def test_a_limit_outside_the_bound_is_refused_by_the_module(limit):
    with pytest.raises(ValueError):
        prompt_lab.load_ops_cases("whatever.db", limit=limit)


def test_loading_cases_writes_nothing(tmp_path):
    path = _recorded(tmp_path, [_event()])
    before = path.read_bytes()

    prompt_lab.load_ops_cases(path)

    assert path.read_bytes() == before


def test_the_desks_own_events_can_be_scored_by_the_lab(monkeypatch, tmp_path):
    _keyed(monkeypatch)
    path = _recorded(tmp_path, [_event()])

    run = prompt_lab.run("baseline", cases=prompt_lab.load_ops_cases(path))

    assert run["status"] == "ok"
    assert run["cases"] == 1 and run["model"] == "extract"
    assert run["score"] == 1.0, "the recorded kind is what the extractor answered"
    assert run["rows"][0]["case_id"] == "ops-event-1"
