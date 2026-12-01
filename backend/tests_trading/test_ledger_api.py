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

    row = client.get("/api/ledger/verdicts").json()["rows"][0]
    assert row["verdict"] == "void"
    assert row["run_id"] is None
    assert client.get("/api/ledger/summary").json()["rows"] == [
        {"family": "L-carry", "phase": "B", "verdict": "void", "n": 1},
    ]


def test_curve_drilldown_missing_ledger_and_missing_row(client_and_store):
    client, path = client_and_store
    assert client.get("/api/ledger/verdicts/1/curve").status_code == 404

    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE search_ledger (id INTEGER, symbol TEXT, timeframe TEXT)")
        db.execute("INSERT INTO search_ledger VALUES (1, 'BTCUSDT', '4h')")

    assert client.get("/api/ledger/verdicts/999/curve").status_code == 404
    no_col = client.get("/api/ledger/verdicts/1/curve")
    assert no_col.status_code == 200
    assert no_col.json() == {
        "row_id": 1,
        "run_id": None,
        "status": "no_curve",
        "equity_curve": None,
        "note": "no curve recorded",
    }


def test_curve_drilldown_unmatched_and_mismatched_run_never_fabricates_curve(
    client_and_store, tmp_path, monkeypatch
):
    client, ledger_path = client_and_store
    missing_trading_db = tmp_path / "absent-trading.db"
    monkeypatch.setattr(ledger, "_trading_db_url", lambda: f"sqlite:///{missing_trading_db}")

    with closing(sqlite3.connect(ledger_path)) as db, db:
        db.execute(
            "CREATE TABLE search_ledger (id INTEGER, symbol TEXT, timeframe TEXT, run_id INTEGER)"
        )
        db.executemany(
            "INSERT INTO search_ledger VALUES (?, ?, ?, ?)",
            [
                (1, "BTCUSDT", "4h", None),
                (2, "BTCUSDT", "4h", 404),
                (3, "BTCUSDT", "4h", 7),
                (4, "ETHUSDT", "1h", 8),
                (5, "BTCUSDT", "4h", 9),
            ],
        )

    # Row without run_id
    r1 = client.get("/api/ledger/verdicts/1/curve").json()
    assert r1["status"] == "no_curve"
    assert r1["equity_curve"] is None
    assert "no curve recorded" in r1["note"]

    # Missing trading DB does not get created and returns unmatched_run
    r2 = client.get("/api/ledger/verdicts/2/curve").json()
    assert r2["status"] == "unmatched_run"
    assert r2["run_id"] == 404
    assert r2["equity_curve"] is None
    assert "no curve recorded" in r2["note"]
    assert not missing_trading_db.exists()

    # Now populate trading DB with runs: missing id 404, mismatched symbol id 7,
    # curveless id 8, and valid matched id 9
    trading_db = tmp_path / "trading.db"
    monkeypatch.setattr(ledger, "_trading_db_url", lambda: f"sqlite:///{trading_db}")
    with closing(sqlite3.connect(trading_db)) as db, db:
        db.execute(
            "CREATE TABLE backtest_runs ("
            "id INTEGER PRIMARY KEY, bot TEXT, symbol TEXT, timeframe TEXT, "
            "equity_curve_json TEXT, engine_version TEXT)"
        )
        db.executemany(
            "INSERT INTO backtest_runs VALUES (?, ?, ?, ?, ?, ?)",
            [
                (7, "trend", "ETHUSDT", "4h", '[{"t":"2026-01-01T00:00:00Z","equity":1000}]', "nautilus-1"),
                (8, "trend", "ETHUSDT", "1h", None, "nautilus-1"),
                (
                    9,
                    "trend",
                    "BTCUSDT",
                    "4h",
                    '[{"t":"2026-01-01T00:00:00Z","equity":1000},{"t":"2026-01-02T00:00:00Z","equity":1042.5}]',
                    "nautilus-1.231.0",
                ),
            ],
        )

    # Unmatched run id
    assert client.get("/api/ledger/verdicts/2/curve").json()["status"] == "unmatched_run"

    # Symbol mismatch against referenced run
    r3 = client.get("/api/ledger/verdicts/3/curve").json()
    assert r3["status"] == "unmatched_run"
    assert r3["equity_curve"] is None
    assert "does not match" in r3["note"]

    # Matched run with null equity_curve_json
    r4 = client.get("/api/ledger/verdicts/4/curve").json()
    assert r4["status"] == "no_curve"
    assert r4["equity_curve"] is None
    assert "no saved curve" in r4["note"]

    # Verified matched run with valid equity curve
    r5 = client.get("/api/ledger/verdicts/5/curve").json()
    assert r5 == {
        "row_id": 5,
        "run_id": 9,
        "status": "ok",
        "equity_curve": [
            {"t": "2026-01-01T00:00:00Z", "equity": 1000.0},
            {"t": "2026-01-02T00:00:00Z", "equity": 1042.5},
        ],
        "note": None,
        "bot": "trend",
        "symbol": "BTCUSDT",
        "timeframe": "4h",
        "engine_version": "nautilus-1.231.0",
    }
