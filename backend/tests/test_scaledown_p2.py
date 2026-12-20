"""ScaleDown P2: memory, alerts, filings and the three-step research run.

Four readers and one writer, all on top of the P1 gateway. Every test owns the
files it touches — a scratch docs tree, a scratch ops database, a fake task
model — so the suite makes no paid call, reaches no provider and writes
nothing into the checkout. `conftest.py`'s `_scaledown_is_off` fixture is the
floor: a test that forgets to fake a model gets a gateway with no key, which
answers None instead of calling out.

The last group is the paper-only guard: none of these modules may import the
order path.
"""

from __future__ import annotations

import ast
import dataclasses
import json
import os
import pathlib
import sqlite3
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from app import models
from app.database import SessionLocal
from app.main import app
from scaledown import gateway as gateway_mod
from scaledown import memory
from scaledown import tools as scaledown_tools
from trading import scaledown_alerts as alerts
from trading import scaledown_filings as filings
from trading import scaledown_multiagent as multiagent

KEY = "test-key-not-real"


def _refuse(what: str):
    def refuse(*args, **kwargs):
        raise AssertionError(f"{what} was called and should not have been")

    return refuse


@pytest.fixture()
def client(empty_database):
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture()
def enabled(monkeypatch):
    """A key is present as far as the modules are concerned.

    Faked rather than exported: a test that misses a model fake then reaches a
    gateway built with no key, which answers None instead of paying.
    """
    monkeypatch.setattr(gateway_mod, "enabled", lambda: True)


# --- Memory: a searchable index of the desk's own words ----------------------


@pytest.fixture()
def docs(tmp_path, monkeypatch):
    """A scratch docs tree, and an index file of its own."""
    research = tmp_path / "docs" / "research"
    design = tmp_path / "docs" / "design"
    research.mkdir(parents=True)
    design.mkdir(parents=True)
    monkeypatch.setattr(memory, "SOURCES", (research, design))
    monkeypatch.setattr(memory, "NOTES", ())
    monkeypatch.setattr(memory, "DB", tmp_path / "scaledown_memory.db")
    return research, design


def test_a_missing_docs_tree_is_an_empty_index_and_no_file(tmp_path, monkeypatch):
    monkeypatch.setattr(memory, "SOURCES", (tmp_path / "nope",))
    monkeypatch.setattr(memory, "NOTES", (tmp_path / "gone.md",))
    monkeypatch.setattr(memory, "DB", tmp_path / "scaledown_memory.db")

    assert memory.index() == {
        "indexed": 0,
        "unchanged": 0,
        "removed": 0,
        "db": str(memory.DB),
    }
    assert memory.search("funding") == []
    assert not memory.DB.exists(), "a read must not create the index file"


def test_a_search_finds_a_research_note_with_a_snippet(docs):
    research, _design = docs
    (research / "carry.md").write_text(
        "# Funding carry\n\nThe carry trade is paid by the perpetual funding rate.\n"
    )

    found = memory.search("perpetual funding")

    assert len(found) == 1
    assert found[0]["title"] == "Funding carry"
    assert found[0]["path"].endswith("research/carry.md")
    assert "funding" in found[0]["snippet"].lower()
    assert found[0]["score"] > 0, "a better match is a bigger number"


def test_a_design_note_is_indexed_too(docs):
    _research, design = docs
    (design / "os.md").write_text("# Hedge fund OS\n\nThe killswitch trips at 15%.\n")

    found = memory.search("killswitch")

    assert [item["title"] for item in found] == ["Hedge fund OS"]


def test_a_notes_file_outside_the_dirs_is_indexed(tmp_path, monkeypatch):
    notes = tmp_path / "notes.md"
    notes.write_text("# Desk notes\n\nFamily verdicts: l-carry validated on ETHUSDT.\n")
    monkeypatch.setattr(memory, "SOURCES", (tmp_path / "docs",))
    monkeypatch.setattr(memory, "NOTES", (notes,))
    monkeypatch.setattr(memory, "DB", tmp_path / "memory.db")

    found = memory.search("l-carry ETHUSDT")

    assert len(found) == 1
    assert found[0]["title"] == "Desk notes"


def test_the_index_is_incremental_by_path_and_mtime(docs):
    research, _design = docs
    path = research / "carry.md"
    path.write_text("# Carry\n\nThe old funding note.\n")

    first = memory.index()
    second = memory.index()

    assert (first["indexed"], first["unchanged"]) == (1, 0)
    assert (second["indexed"], second["unchanged"]) == (0, 1)

    path.write_text("# Carry\n\nThe funding note was rewritten.\n")
    os.utime(path, (path.stat().st_atime, path.stat().st_mtime + 10))
    third = memory.index()

    assert third["indexed"] == 1
    assert memory.search("rewritten")
    assert memory.search("old") == [], "the replaced words are gone from the index"


def test_a_removed_doc_leaves_the_index(docs):
    research, _design = docs
    path = research / "carry.md"
    path.write_text("# Carry\n\nThe funding note.\n")
    assert memory.search("funding")

    path.unlink()

    assert memory.index()["removed"] == 1
    assert memory.search("funding") == []


@pytest.mark.parametrize("query", ["", "   ", "?!", "* OR AND", '"'])
def test_a_query_with_no_words_is_no_results(docs, query):
    research, _design = docs
    (research / "carry.md").write_text("# Carry\n\nThe funding note.\n")

    assert memory.search(query) == []


def test_the_memory_api_answers_the_shape(client, docs):
    research, _design = docs
    (research / "carry.md").write_text("# Funding carry\n\nThe perpetual funding rate.\n")
    (research / "other.md").write_text("# Another note\n\nNothing about the desk here.\n")

    body = client.get("/api/scaledown/memory", params={"q": "funding", "limit": 5}).json()

    assert body["query"] == "funding"
    assert len(body["results"]) == 1
    assert set(body["results"][0]) == {"path", "title", "score", "snippet"}


@pytest.mark.parametrize("limit", [0, 51])
def test_a_memory_limit_outside_the_bound_is_refused(client, docs, limit):
    response = client.get("/api/scaledown/memory", params={"q": "x", "limit": limit})
    assert response.status_code == 422


# --- Alerts: the P1 events, triaged once -------------------------------------


def _ops(path, events=()):
    """The P1 events table, with the rows a test wants triaged."""
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute(
            "create table events(id integer primary key, hash text not null,"
            " created_at text not null, kind text not null, symbol text not null,"
            " impact text not null, title text not null, summary text not null)"
        )
        conn.executemany(
            "insert into events(hash, created_at, kind, symbol, impact, title, summary)"
            " values (?, ?, ?, ?, ?, ?, ?)",
            events,
        )
    return path


def _event(title="ETF flows", kind="flows", symbol="BTCUSDT", impact="high", at="2026-12-03T23:00:00Z"):
    return (f"h-{title}", at, kind, symbol, impact, title, f"{title} happened.")


def _alerts(db):
    with closing(sqlite3.connect(db)) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(row) for row in conn.execute("select * from alerts")]


def test_a_missing_ops_db_is_no_alerts_and_no_file(tmp_path, monkeypatch):
    monkeypatch.setattr(alerts, "OPS_DB", tmp_path / "missing.db")

    assert alerts.recent(limit=20) == []
    assert alerts.run_once() == {"status": "no_events", "db": str(alerts.OPS_DB)}
    assert not alerts.OPS_DB.exists()


def test_the_classifier_decides_the_severity(tmp_path, monkeypatch):
    monkeypatch.setattr(alerts, "OPS_DB", _ops(tmp_path / "ops.db", [_event()]))
    seen: list[str] = []

    def classify(text, labels, **kwargs):
        seen.append(text)
        return {"top_label": "medium"}

    monkeypatch.setattr(gateway_mod, "classify", classify)

    assert alerts.run_once()["status"] == "written"

    row = _alerts(alerts.OPS_DB)[0]
    assert row["severity"] == "medium", "the classifier's word beats the event's own"
    assert row["source"] == "classify"
    assert (row["kind"], row["symbol"]) == ("flows", "BTCUSDT")
    assert row["created_at"] == "2026-12-03T23:00:00Z"
    assert "ETF flows" in seen[0]


def test_a_classifier_that_answers_nothing_falls_back_to_the_rules(tmp_path, monkeypatch):
    monkeypatch.setattr(
        alerts,
        "OPS_DB",
        _ops(
            tmp_path / "ops.db",
            [
                _event(title="Exchange exploit drains funds", kind="hack", symbol="ETHUSDT"),
                _event(title="Routine maintenance", kind="other", symbol="", impact=""),
            ],
        ),
    )
    monkeypatch.setattr(gateway_mod, "classify", lambda *args, **kwargs: None)

    alerts.run_once()

    rows = {row["title"]: row for row in _alerts(alerts.OPS_DB)}
    assert rows["Exchange exploit drains funds"]["severity"] == "high"
    assert rows["Exchange exploit drains funds"]["source"] == "rule"
    assert rows["Routine maintenance"]["severity"] == "low"


def test_a_noise_verdict_is_kept_as_noise(tmp_path, monkeypatch):
    monkeypatch.setattr(alerts, "OPS_DB", _ops(tmp_path / "ops.db", [_event()]))
    monkeypatch.setattr(gateway_mod, "classify", lambda *a, **k: {"top_label": "noise"})

    alerts.run_once()

    assert _alerts(alerts.OPS_DB)[0]["severity"] == "noise"


def test_an_event_is_one_alert_however_often_it_is_triaged(tmp_path, monkeypatch):
    monkeypatch.setattr(alerts, "OPS_DB", _ops(tmp_path / "ops.db", [_event()]))
    calls: list[str] = []

    def classify(text, labels, **kwargs):
        calls.append(text)
        return {"top_label": "high"}

    monkeypatch.setattr(gateway_mod, "classify", classify)

    first = alerts.run_once()
    second = alerts.run_once()

    assert first["new"] == 1
    assert second["status"] == "unchanged"
    assert second["new"] == 0
    assert len(calls) == 1, "a triaged event costs no second call"
    assert len(_alerts(alerts.OPS_DB)) == 1


def test_older_untriaged_events_are_not_starved_by_newer_triaged_ones(tmp_path, monkeypatch):
    events = [
        _event(title=f"Event {i}", at=f"2026-12-03T12:{i:02d}:00Z")
        for i in range(4)
    ]
    monkeypatch.setattr(alerts, "OPS_DB", _ops(tmp_path / "ops.db", events))
    monkeypatch.setattr(gateway_mod, "classify", lambda *a, **k: {"top_label": "medium"})
    # Triage the 2 newest first, then ensure the next batch reaches the older 2.
    for row in alerts._events(2, alerts.OPS_DB):
        alerts.save(row, "medium", "classify")

    result = alerts.run_once(batch=2)

    assert result["new"] == 2
    assert {row["title"] for row in _alerts(alerts.OPS_DB)} == {f"Event {i}" for i in range(4)}


def test_a_rule_verdict_is_replaced_once_a_classifier_answers(tmp_path, monkeypatch):
    """A rule's row is a placeholder: a later classifier may still decide it."""
    monkeypatch.setattr(
        alerts,
        "OPS_DB",
        _ops(tmp_path / "ops.db", [_event(title="Routine maintenance", kind="other")]),
    )
    monkeypatch.setattr(gateway_mod, "classify", lambda *a, **k: None)

    assert alerts.run_once()["new"] == 1
    before = _alerts(alerts.OPS_DB)[0]
    assert (before["severity"], before["source"]) == ("low", "rule")

    monkeypatch.setattr(gateway_mod, "classify", lambda *a, **k: {"top_label": "medium"})
    monkeypatch.setattr(alerts, "_stamp", lambda: "2026-12-06T00:00:00+00:00")
    result = alerts.run_once()

    row = _alerts(alerts.OPS_DB)[0]
    assert (row["severity"], row["source"]) == ("medium", "classify")
    assert row["triaged_at"] == "2026-12-06T00:00:00+00:00"
    assert result["new"] == 0, "a re-triage replaces the row, it adds none"
    assert result["retriaged"] == 1
    assert len(_alerts(alerts.OPS_DB)) == 1


def test_a_retriaged_row_is_not_paid_for_twice(tmp_path, monkeypatch):
    """One call for the rule's row, none for the classifier's."""
    monkeypatch.setattr(alerts, "OPS_DB", _ops(tmp_path / "ops.db", [_event()]))
    answers = [None, {"top_label": "high"}]
    calls: list[str] = []

    def classify(text, labels, **kwargs):
        calls.append(text)
        return answers[min(len(calls), len(answers)) - 1]

    monkeypatch.setattr(gateway_mod, "classify", classify)

    alerts.run_once()
    alerts.run_once()
    alerts.run_once()

    assert len(calls) == 2, "a classified row is never asked about again"
    assert _alerts(alerts.OPS_DB)[0]["source"] == "classify"
    assert len(_alerts(alerts.OPS_DB)) == 1


def test_a_rule_row_whose_classifier_still_answers_nothing_is_left_alone(tmp_path, monkeypatch):
    monkeypatch.setattr(
        alerts,
        "OPS_DB",
        _ops(tmp_path / "ops.db", [_event(title="Exchange exploit drains funds", kind="hack")]),
    )
    monkeypatch.setattr(gateway_mod, "classify", lambda *a, **k: None)

    alerts.run_once()
    before = _alerts(alerts.OPS_DB)[0]
    monkeypatch.setattr(alerts, "_stamp", lambda: "2026-12-06T00:00:00+00:00")
    result = alerts.run_once()

    assert _alerts(alerts.OPS_DB)[0] == before, "an unanswered rule row keeps its verdict"
    assert (result["new"], result["retriaged"]) == (0, 0)
    assert result["status"] == "unchanged"


def test_an_older_untriaged_event_is_not_starved_by_newer_rule_rows(tmp_path, monkeypatch):
    """Re-reading rule rows may not fill the batch in front of a new event."""
    events = [
        _event(title=f"Event {i}", at=f"2026-12-03T12:0{i}:00Z") for i in range(3)
    ]
    monkeypatch.setattr(alerts, "OPS_DB", _ops(tmp_path / "ops.db", events))
    monkeypatch.setattr(gateway_mod, "classify", lambda *a, **k: None)

    alerts.run_once(batch=2)
    assert {row["title"] for row in _alerts(alerts.OPS_DB)} == {"Event 1", "Event 2"}

    monkeypatch.setattr(gateway_mod, "classify", lambda *a, **k: {"top_label": "high"})
    result = alerts.run_once(batch=2)

    assert result["new"] == 1, "the never-triaged event is triaged first"
    assert {row["title"] for row in _alerts(alerts.OPS_DB)} == {
        "Event 0",
        "Event 1",
        "Event 2",
    }


def test_triaging_reads_the_events_and_leaves_them_alone(tmp_path, monkeypatch):
    path = _ops(tmp_path / "ops.db", [_event()])
    before = alerts._events(20, path)
    monkeypatch.setattr(alerts, "OPS_DB", path)
    monkeypatch.setattr(gateway_mod, "classify", lambda *a, **k: {"top_label": "high"})

    alerts.run_once()

    assert alerts._events(20, path) == before


def test_saving_the_same_event_twice_is_one_row(tmp_path, monkeypatch):
    """The event id is the constraint, not only the loop's own check."""
    monkeypatch.setattr(alerts, "OPS_DB", _ops(tmp_path / "ops.db", [_event()]))
    event = alerts._events(20, alerts.OPS_DB)[0]

    assert alerts.save(event, "high", "rule") is True
    assert alerts.save(event, "high", "rule") is False
    assert len(_alerts(alerts.OPS_DB)) == 1


def test_a_polled_feed_is_quiet_before_the_loop_has_run(caplog, tmp_path, monkeypatch):
    """A dashboard asks before the first triage; an absent table is not a fault."""
    import logging

    monkeypatch.setattr(alerts, "OPS_DB", _ops(tmp_path / "ops.db", [_event()]))
    caplog.set_level(logging.WARNING, logger="scaledown.tools")

    assert alerts.recent(limit=20) == []
    assert not caplog.records, "a poll of an empty feed must not warn on every request"


def test_the_alerts_api_answers_the_shape(client, tmp_path, monkeypatch):
    monkeypatch.setattr(alerts, "OPS_DB", _ops(tmp_path / "ops.db", [_event()]))
    monkeypatch.setattr(gateway_mod, "classify", lambda *a, **k: {"top_label": "high"})
    alerts.run_once()

    body = client.get("/api/scaledown/alerts", params={"limit": 5}).json()

    assert set(body) == {"alerts"}
    assert set(body["alerts"][0]) == {"at", "severity", "kind", "symbol", "title", "summary"}
    assert body["alerts"][0]["at"] == "2026-12-03T23:00:00Z"
    assert body["alerts"][0]["severity"] == "high"


# --- Filings: the providers' own words, summarized ---------------------------


@pytest.fixture()
def filings_db(tmp_path, monkeypatch):
    monkeypatch.setattr(filings, "OPS_DB", tmp_path / "scaledown_ops.db")
    return filings.OPS_DB


EARNINGS = {
    "symbol": "AAPL",
    "nextEarningsDate": 1790000000,
    "lastEarningsDate": None,
    "epsForecast": 2.1,
    "epsActual": None,
}

INSIDER = {
    "filingDate": "2026-12-01",
    "transactionDate": "2026-11-28",
    "ownerName": "Jane Doe",
    "ownerTitle": "CFO",
    "transactionCode": "S",
    "acquiredDisposed": "D",
    "shares": 1000.0,
    "pricePerShare": 190.0,
    "value": 190000.0,
}


def test_a_provider_that_says_nothing_is_an_honest_empty(filings_db, monkeypatch):
    monkeypatch.setattr(filings, "_earnings", lambda symbols: [])
    monkeypatch.setattr(filings, "_insider", lambda symbols: [])
    monkeypatch.setattr(gateway_mod, "summarize", _refuse("summarize"))

    assert filings.collect(["AAPL"]) == []
    assert filings.run_once(watch=["AAPL"]) == {
        "status": "no_items",
        "db": str(filings_db),
    }
    assert filings.recent(limit=20) == []


def test_a_provider_that_fails_is_no_items_not_a_crash(filings_db, monkeypatch):
    def down(symbols):
        raise RuntimeError("the provider is down")

    monkeypatch.setattr(filings, "_earnings", down)
    monkeypatch.setattr(filings, "_insider", down)

    assert filings.collect(["AAPL"]) == []


def test_an_earnings_date_is_summarized_and_kept(filings_db, enabled, monkeypatch):
    monkeypatch.setattr(filings, "_earnings", lambda symbols: [EARNINGS])
    monkeypatch.setattr(filings, "_insider", lambda symbols: [])
    monkeypatch.setattr(gateway_mod, "summarize", lambda text, **kw: "AAPL reports soon.")

    result = filings.run_once(watch=["AAPL"])

    assert result["status"] == "written"
    assert result["new"] == 1
    item = filings.recent(limit=20)[0]
    assert item["symbol"] == "AAPL"
    assert item["kind"] == "earnings"
    assert item["summary"] == "AAPL reports soon."
    assert item["url"] and item["url"].startswith("https://")
    assert item["at"] == "2026-09-21T14:13:20+00:00", "the unix date is an ISO stamp on the wire"


def test_an_insider_filing_is_kept_with_its_owner(filings_db, enabled, monkeypatch):
    monkeypatch.setattr(filings, "_earnings", lambda symbols: [])
    monkeypatch.setattr(filings, "_insider", lambda symbols: [{**INSIDER, "symbol": "AAPL"}])
    monkeypatch.setattr(gateway_mod, "summarize", lambda text, **kw: "The CFO sold 1000 shares.")

    filings.run_once(watch=["AAPL"])

    item = filings.recent(limit=20)[0]
    assert item["kind"] == "filing"
    assert item["at"] == "2026-12-01"
    assert item["summary"] == "The CFO sold 1000 shares."


def test_the_same_item_is_one_row_and_one_call(filings_db, enabled, monkeypatch):
    monkeypatch.setattr(filings, "_earnings", lambda symbols: [EARNINGS])
    monkeypatch.setattr(filings, "_insider", lambda symbols: [])
    calls: list[str] = []
    monkeypatch.setattr(
        gateway_mod, "summarize", lambda text, **kw: (calls.append(text), "AAPL reports soon.")[1]
    )

    first = filings.run_once(watch=["AAPL"])
    second = filings.run_once(watch=["AAPL"])

    assert first["new"] == 1
    assert second["status"] == "unchanged"
    assert len(calls) == 1
    assert len(filings.recent(limit=20)) == 1


def test_a_run_ensures_once_and_writes_through_one_connection(filings_db, enabled, monkeypatch):
    """A row is not a connection: the table is checked and the batch written once."""
    monkeypatch.setattr(filings, "_earnings", lambda symbols: [EARNINGS])
    monkeypatch.setattr(filings, "_insider", lambda symbols: [{**INSIDER, "symbol": "AAPL"}])
    monkeypatch.setattr(gateway_mod, "summarize", lambda text, **kw: "A sentence.")
    real_ensure, real_connect = filings.ensure, filings.connect
    ensured: list = []
    connected: list = []

    def ensure(db):
        ensured.append(db)
        return real_ensure(db)

    def connect(db):
        connected.append(db)
        return real_connect(db)

    monkeypatch.setattr(filings, "ensure", ensure)
    monkeypatch.setattr(filings, "connect", connect)

    result = filings.run_once(watch=["AAPL"])

    assert result["new"] == 2, "both items are kept"
    assert len(ensured) == 1, "one table check per run, not one per row"
    assert len(connected) == 2, "one inside ensure(), one for the batch — never per row"


def test_nothing_to_write_reads_no_store_and_creates_no_file(filings_db, monkeypatch):
    monkeypatch.setattr(filings, "_earnings", lambda symbols: [])
    monkeypatch.setattr(filings, "_insider", lambda symbols: [])
    monkeypatch.setattr(filings, "connect", _refuse("connect"))

    assert filings.run_once(watch=["AAPL"]) == {
        "status": "no_items",
        "db": str(filings_db),
    }
    assert not filings_db.exists(), "an empty collection creates no file"


def test_saving_the_same_item_twice_is_one_row(filings_db):
    """The hash is the constraint, not only the loop's own check."""
    item = filings._earnings_item(EARNINGS)
    digest = filings.item_hash(item)

    assert filings.save(item, digest, "provider") is True
    assert filings.save(item, digest, "provider") is False
    assert len(filings.recent(limit=20)) == 1


def test_without_a_key_the_summary_is_the_providers_own_fields(filings_db, monkeypatch):
    monkeypatch.setattr(filings, "_earnings", lambda symbols: [EARNINGS])
    monkeypatch.setattr(filings, "_insider", lambda symbols: [])
    monkeypatch.setattr(gateway_mod, "summarize", _refuse("summarize"))

    assert filings.run_once(watch=["AAPL"])["status"] == "written"

    item = filings.recent(limit=20)[0]
    assert "AAPL" in item["summary"]
    assert "2.1" in item["summary"], "the provider's figure travels, nothing else does"


def test_the_watchlist_supplies_the_symbols(filings_db):
    with SessionLocal() as db:
        db.add(
            models.WatchlistItem(
                symbol="AAPL",
                name="Apple",
                reason="cheap on cash flow",
                based_on="the reader's screen",
                unknowns="nothing on dividends",
            )
        )
        db.commit()

    assert filings.symbols() == ["AAPL"]


def test_the_filings_api_answers_the_shape(client, filings_db, enabled, monkeypatch):
    monkeypatch.setattr(filings, "_earnings", lambda symbols: [EARNINGS])
    monkeypatch.setattr(filings, "_insider", lambda symbols: [])
    monkeypatch.setattr(gateway_mod, "summarize", lambda text, **kw: "AAPL reports soon.")
    filings.run_once(watch=["AAPL"])

    body = client.get("/api/scaledown/filings", params={"limit": 5}).json()

    assert set(body) == {"items"}
    assert set(body["items"][0]) == {"at", "symbol", "kind", "title", "summary", "url"}


# --- The research run: plan, read, critique ----------------------------------


@pytest.fixture()
def runs_db(tmp_path, monkeypatch):
    monkeypatch.setattr(multiagent, "OPS_DB", tmp_path / "scaledown_ops.db")
    return multiagent.OPS_DB


def _choosing(monkeypatch, name: str, arguments: str = "{}") -> dict:
    asked: dict = {}

    def toolcall(messages, tools, *, system=None):
        asked["names"] = [tool["function"]["name"] for tool in tools]
        asked["question"] = messages[-1]["content"]
        asked["system"] = system
        return {
            "id": "call_1",
            "type": "function",
            "function": {"name": name, "arguments": arguments},
        }

    monkeypatch.setattr(gateway_mod, "toolcall", toolcall)
    return asked


def _answering(monkeypatch, handler, *, answer: str | None = "A critique.") -> dict:
    monkeypatch.setitem(
        scaledown_tools.REGISTRY,
        "watchlist",
        dataclasses.replace(scaledown_tools.REGISTRY["watchlist"], handler=handler),
    )
    seen: dict = {}

    def summarize(text, *, max_tokens=1000):
        seen["text"] = text
        return answer

    monkeypatch.setattr(gateway_mod, "summarize", summarize)
    return seen


def test_a_question_is_planned_read_and_criticised(runs_db, enabled, monkeypatch):
    asked = _choosing(monkeypatch, "watchlist")
    seen = _answering(monkeypatch, lambda args: "watchlist: AAPL | Apple | cheap")

    run = multiagent.run("what is on the watchlist?")

    assert run["status"] == "ok"
    assert run["summary"] == "A critique."
    assert [step["step"] for step in run["steps"]] == ["plan", "read", "critique"]
    assert len(run["steps"]) <= multiagent.MAX_STEPS
    assert asked["question"] == "what is on the watchlist?"
    assert asked["system"], "the planner is told the tools are read-only"
    assert "watchlist: AAPL | Apple | cheap" in seen["text"]
    assert multiagent.CRITIC_PROMPT in seen["text"]
    assert len(multiagent.recent(limit=5)["runs"]) == 1


def test_the_planner_may_not_choose_an_order_path(runs_db, enabled, monkeypatch):
    _choosing(monkeypatch, "place_order")
    monkeypatch.setattr(gateway_mod, "summarize", _refuse("summarize"))
    monkeypatch.setattr(scaledown_tools, "execute", _refuse("execute"))

    run = multiagent.run("buy one bitcoin")

    assert run["status"] == "no_plan"
    assert run["summary"] is None
    assert multiagent.recent(limit=5)["latest"]["status"] == "no_plan"


def test_arguments_the_schema_refuses_are_no_evidence(runs_db, enabled, monkeypatch):
    _choosing(monkeypatch, "watchlist", '{"nope": 1}')
    monkeypatch.setattr(gateway_mod, "summarize", _refuse("summarize"))

    run = multiagent.run("what is on the watchlist?")

    assert run["status"] == "no_evidence"
    assert run["summary"] is None


def test_a_critic_that_answers_nothing_leaves_the_evidence(runs_db, enabled, monkeypatch):
    _choosing(monkeypatch, "watchlist")
    _answering(monkeypatch, lambda args: "watchlist: AAPL | Apple", answer=None)

    run = multiagent.run("what is on the watchlist?")

    assert run["status"] == "ok"
    assert run["summary"] == "watchlist: AAPL | Apple"


def test_without_a_key_no_run_is_written(runs_db, monkeypatch):
    monkeypatch.setattr(gateway_mod, "toolcall", _refuse("toolcall"))
    monkeypatch.setattr(gateway_mod, "summarize", _refuse("summarize"))

    run = multiagent.run("what is on the watchlist?")

    assert run == {
        "at": None,
        "question": "what is on the watchlist?",
        "status": "disabled",
        "steps": [],
        "summary": None,
    }
    assert not runs_db.exists()


def test_a_blank_question_is_no_run(runs_db, enabled, monkeypatch):
    monkeypatch.setattr(gateway_mod, "toolcall", _refuse("toolcall"))

    run = multiagent.run("   ")

    assert run["status"] == "no_question"
    assert not runs_db.exists()


def test_the_run_is_bounded_to_three_steps():
    assert multiagent.MAX_STEPS == 3


def test_the_research_api_lists_runs_and_posts_one(client, runs_db, enabled, monkeypatch):
    _choosing(monkeypatch, "watchlist")
    _answering(monkeypatch, lambda args: "watchlist: AAPL | Apple")

    empty = client.get("/api/scaledown/research-runs").json()
    assert empty == {"runs": [], "latest": None}

    posted = client.post("/api/scaledown/research-run", json={"question": "watchlist?"})
    assert posted.status_code == 200
    run = posted.json()
    assert set(run) == {"at", "question", "status", "steps", "summary"}
    assert run["status"] == "ok"

    listed = client.get("/api/scaledown/research-runs", params={"limit": 5}).json()
    assert set(listed) == {"runs", "latest"}
    assert listed["latest"]["question"] == "watchlist?"


@pytest.mark.parametrize("question", ["", "   ", "x" * 2001])
def test_a_question_outside_the_bound_is_refused(client, question):
    response = client.post("/api/scaledown/research-run", json={"question": question})
    assert response.status_code == 422


def test_a_stored_run_with_broken_steps_is_an_empty_trail(runs_db, enabled, monkeypatch):
    _choosing(monkeypatch, "watchlist")
    _answering(monkeypatch, lambda args: "watchlist: AAPL")
    multiagent.run("watchlist?")

    with closing(sqlite3.connect(runs_db)) as conn, conn:
        conn.execute("update research_runs set steps = 'not json'")

    assert multiagent.recent(limit=5)["runs"][0]["steps"] == []


def test_the_p2_routes_are_served_once():
    paths = [
        route.path
        for route in app.routes
        if getattr(route, "path", "").startswith("/api/scaledown/")
    ]
    for path in (
        "/api/scaledown/memory",
        "/api/scaledown/alerts",
        "/api/scaledown/filings",
        "/api/scaledown/research-runs",
        "/api/scaledown/research-run",
    ):
        assert paths.count(path) == 1, path


# --- The paper-only guard ---------------------------------------------------


ORDER_PATH = frozenset(
    {
        "trading.paper",
        "trading.kernel",
        "trading.rails",
        "trading.risk_guard",
        "trading.desk.node",
        "trading.desk.runner",
        "trading.desk.live",
        "app.routers.trading",
        "ccxt",
        "nautilus_trader",
    }
)


def test_the_p2_modules_import_no_order_path():
    for module in (memory, alerts, filings, multiagent):
        imported: set[str] = set()
        source = pathlib.Path(module.__file__).read_text()
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module)
        assert imported & ORDER_PATH == set(), module.__name__
