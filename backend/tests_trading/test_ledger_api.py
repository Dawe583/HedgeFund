from contextlib import closing
import sqlite3

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from trading.api import ledger


@pytest.fixture
def client_and_store(tmp_path, monkeypatch):
    path = tmp_path / "research.db"
    monkeypatch.setattr(ledger, "DEFAULT_LEDGER", path)
    app = FastAPI()
    app.include_router(ledger.router)
    with TestClient(app) as client:
        yield client, path


def test_budget_counts_phase_a_measurements_including_reruns(client_and_store):
    client, path = client_and_store
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE search_ledger (family TEXT, phase TEXT, verdict TEXT)")
        db.executemany(
            "INSERT INTO search_ledger VALUES (?, ?, ?)",
            [
                ("F1-trend", "A", "rejected"),
                ("F1-trend", "A", "rejected"),
                ("F1-trend", "A", "untestable"),
                ("F1-trend", "A", "error"),
                ("F1-trend", "B", "validated"),
                ("new-family", "A", "validated"),
            ],
        )
    response = client.get("/api/ledger/budgets")

    assert response.status_code == 200
    budgets = {row["family"]: row for row in response.json()["rows"]}
    assert budgets["F1-trend"] == {"family": "F1-trend", "declared": 40, "spent": 3}
    assert budgets["L-carry"] == {"family": "L-carry", "declared": 20, "spent": 0}
    assert budgets["new-family"] == {"family": "new-family", "declared": None, "spent": 1}


def test_missing_ledger_reports_unspent_declarations(client_and_store):
    client, path = client_and_store
    payload = client.get("/api/ledger/budgets").json()
    assert "no ledger yet" in payload["note"]
    assert payload["rows"] and all(row["spent"] == 0 for row in payload["rows"])
    assert not path.exists()


def test_ingest_only_database_reports_unspent_declarations(client_and_store):
    client, path = client_and_store
    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TABLE candles (id INTEGER PRIMARY KEY)")
    payload = client.get("/api/ledger/budgets").json()
    assert "no ledger yet" in payload["note"]
    assert payload["rows"] and all(row["spent"] == 0 for row in payload["rows"])


def test_broken_ledger_does_not_report_zero_spend(client_and_store):
    client, path = client_and_store
    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TABLE search_ledger (family TEXT)")
    payload = client.get("/api/ledger/budgets").json()
    assert payload["rows"] == []
    assert "schema mismatch" in payload["note"]


def test_superseded_carry_is_void_in_rows_and_summary_but_still_spends_budget(client_and_store):
    client, path = client_and_store
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE search_ledger (id INTEGER, family TEXT, phase TEXT, verdict TEXT, params_json TEXT)")
        db.executemany(
            "INSERT INTO search_ledger VALUES (?, ?, ?, ?, ?)",
            [
                (1, "L-carry", "A", "validated", '{"settlement_model":"scheduled-8h-open-fills-v2"}'),
                (2, "L-carry", "A", "validated", '{"settlement_model":"scheduled-8h-open-fills-marked-v3"}'),
                (3, "L-carry", "A", "untestable", None),
                (4, "L-carry", "A", "error", "invalid"),
                (5, "F1-trend", "B", "validated", "{}"),
            ],
        )

    rows = client.get("/api/ledger/verdicts?family=L-carry").json()["rows"]
    assert {row["id"]: row["verdict"] for row in rows} == {
        1: "void", 2: "validated", 3: "void", 4: "error",
    }
    assert next(row for row in rows if row["id"] == 1)["recorded_verdict"] == "validated"
    summary = client.get("/api/ledger/summary").json()["rows"]
    assert {(row["family"], row["verdict"]): row["n"] for row in summary} == {
        ("L-carry", "void"): 2, ("L-carry", "validated"): 1, ("L-carry", "error"): 1,
        ("F1-trend", "validated"): 1,
    }
    budgets = {row["family"]: row for row in client.get("/api/ledger/budgets").json()["rows"]}
    assert budgets["L-carry"]["spent"] == 3


def test_old_carry_ledger_cannot_claim_a_validated_row_without_model_provenance(client_and_store):
    client, path = client_and_store
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE search_ledger (id INTEGER, family TEXT, phase TEXT, verdict TEXT)")
        db.execute("INSERT INTO search_ledger VALUES (1, 'L-carry', 'B', 'validated')")

    assert client.get("/api/ledger/verdicts").json()["rows"][0]["verdict"] == "void"
    assert client.get("/api/ledger/summary").json()["rows"] == [
        {"family": "L-carry", "phase": "B", "verdict": "void", "n": 1},
    ]
