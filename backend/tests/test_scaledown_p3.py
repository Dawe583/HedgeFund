"""ScaleDown P3: the analyst briefs, the scenario simulator and the prompt lab.

Three modules on top of the P1 gateway, and every test owns what it touches: a
scratch ops file, a scratch desk file, a scratch app database, and a fake task
model. `conftest.py`'s `_scaledown_is_off` fixture is the floor — a test that
forgets a fake gets a gateway with no key, which answers None instead of
paying.

Two rules hold across all three, and they are the reason this file exists:

* the numbers are DETERMINISTIC. A brief is written from facts the desk
  already keeps, a scenario is arithmetic over positions on record, and an
  experiment scores the same golden cases the eval loop scores. A fake model
  changes the sentence, never the figures.
* there is no order path. The last group checks that on the source.
"""

from __future__ import annotations

import ast
import json
import pathlib
import sqlite3
from contextlib import closing

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine

from app import models
from app.database import SessionLocal
from app.main import app
from app.routers import scaledown as scaledown_router
from scaledown import analyst
from scaledown import gateway as gateway_mod
from scaledown import prompt_lab
from scaledown import scenario
from scaledown import tools as scaledown_tools
from trading import models as desk_models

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


@pytest.fixture(autouse=True)
def ops_db(tmp_path, monkeypatch):
    """Every test owns the ops file the three modules keep their rows in."""
    path = tmp_path / "scaledown_ops.db"
    for module in (analyst, scenario, prompt_lab):
        monkeypatch.setattr(module, "OPS_DB", path)
    return path


def _rows(path, table: str) -> list[dict]:
    path = pathlib.Path(path)
    if not path.exists():
        return []
    with closing(sqlite3.connect(path)) as conn:
        conn.row_factory = sqlite3.Row
        try:
            return [dict(row) for row in conn.execute(f"select * from {table} order by id")]
        except sqlite3.OperationalError:
            return []


def _no_desk(tmp_path, monkeypatch) -> pathlib.Path:
    """A desk store that is not there, the way a fresh checkout reads."""
    path = tmp_path / "gone.db"
    monkeypatch.setattr(scaledown_tools, "_trading_db_path", lambda: path)
    return path


def _desk(tmp_path, monkeypatch, positions=(), killswitch=None, events=()) -> pathlib.Path:
    """The desk's own SQLite file, with the rows a test wants read.

    `positions` are `(bot, symbol, side, qty, entry_price)`; `killswitch` is a
    `(running, note)` pair; `events` are `(created_at, bot, symbol, rail,
    decision)`. The path is faked on `scaledown.tools`, which is the one reader
    both the tools and the scenario go through.
    """
    path = tmp_path / "desk.db"
    engine = create_engine(f"sqlite:///{path}")
    desk_models.init_schema(engine)
    engine.dispose()
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.executemany(
            "insert into open_positions(bot, symbol, side, qty, entry_price,"
            " stop_loss, take_profit, opened_at, confidence, gate_source)"
            " values (?, ?, ?, ?, ?, 0, 0, '2026-12-01T00:00:00', 0.5, 'legacy')",
            positions,
        )
        if killswitch is not None:
            running, note = killswitch
            conn.execute(
                "insert into bot_status(name, running, mode, last_heartbeat, note)"
                " values ('__killswitch', ?, 'paper', '2026-12-02T00:00:00', ?)",
                (int(running), note),
            )
        conn.executemany(
            "insert into risk_events(created_at, bot, symbol, rail, decision,"
            " inputs_json, tape_ts) values (?, ?, ?, ?, ?, '{}', 0.0)",
            events,
        )
    monkeypatch.setattr(scaledown_tools, "_trading_db_path", lambda: path)
    return path


def _hold(value: float, *, symbol: str | None = None, name: str = "A fund") -> None:
    """One photographed holding, the way a situation records it."""
    import datetime as dt

    with SessionLocal() as db:
        institution = models.Institution(name="Desk broker", type="broker")
        db.add(institution)
        db.flush()
        snapshot = models.Snapshot(
            institution_id=institution.id, date=dt.date.today().isoformat()
        )
        db.add(snapshot)
        db.flush()
        db.add(
            models.Holding(
                snapshot_id=snapshot.id,
                asset_name=name,
                asset_class="fund_etf",
                symbol=symbol,
                currency="EUR",
                value=value,
            )
        )
        db.commit()


# --- The analyst: a brief written from facts the desk already keeps ----------


def _answering(monkeypatch, *, answer: str | None = "A short brief.") -> dict:
    seen: dict = {}

    def summarize(text, *, max_tokens=1000):
        seen["text"] = text
        return answer

    monkeypatch.setattr(gateway_mod, "summarize", summarize)
    return seen


def test_a_portfolio_brief_is_written_from_the_desks_own_figures(enabled, monkeypatch):
    seen = _answering(monkeypatch)

    brief = analyst.portfolio_brief()

    assert brief["kind"] == "portfolio"
    assert brief["summary"] == "A short brief."
    assert brief["at"], "a brief that was written is dated"
    assert "net worth" in brief["evidence"], "the evidence is the app's own summary"
    assert brief["evidence"] in seen["text"], "the model sees the facts and nothing else"
    assert analyst.PROMPT in seen["text"]


def test_a_risk_brief_reads_the_rails_and_the_killswitch(tmp_path, enabled, monkeypatch):
    _desk(
        tmp_path,
        monkeypatch,
        killswitch=(True, "armed by the test"),
        events=(("2026-12-02T01:00:00", "hft", "BTCUSDT", "daily_loss_limit", "veto"),),
    )
    seen = _answering(monkeypatch, answer="The killswitch is armed.")

    brief = analyst.risk_brief()

    assert brief["kind"] == "risk"
    assert brief["summary"] == "The killswitch is armed."
    assert "killswitch armed (armed by the test)" in brief["evidence"]
    assert "declared rails" in brief["evidence"]
    assert "daily_loss_limit veto" in brief["evidence"]
    assert "killswitch armed (armed by the test)" in seen["text"]


def test_a_brief_is_kept_with_the_facts_it_stood_on(enabled, monkeypatch):
    _answering(monkeypatch, answer="Net worth is unchanged.")

    analyst.portfolio_brief()
    analyst.risk_brief()

    rows = _rows(analyst.OPS_DB, "briefs")
    assert [row["kind"] for row in rows] == ["portfolio", "risk"]
    assert rows[0]["summary"] == "Net worth is unchanged."
    assert rows[0]["model"] == "summarize"
    assert rows[0]["evidence"], "the row keeps what the sentence was written from"


def test_the_briefs_table_keeps_only_the_newest_rows(enabled, monkeypatch):
    """A polled GET writes a row per poll; the file may not grow forever."""
    monkeypatch.setattr(analyst, "MAX_ROWS", 2)
    _answering(monkeypatch)

    for _ in range(3):
        analyst.portfolio_brief()

    assert len(_rows(analyst.OPS_DB, "briefs")) == 2


def test_without_a_key_a_brief_is_no_summary_and_no_file(monkeypatch):
    monkeypatch.setattr(gateway_mod, "summarize", _refuse("summarize"))

    brief = analyst.portfolio_brief()

    assert brief["at"] is None, "nothing was written"
    assert brief["summary"] is None, "no model, no sentence"
    assert brief["kind"] == "portfolio"
    assert brief["evidence"], "the desk's own figures are still a true reading"
    assert not analyst.OPS_DB.exists()


def test_a_model_that_answers_nothing_leaves_the_facts(enabled, monkeypatch):
    _answering(monkeypatch, answer=None)

    brief = analyst.risk_brief()

    assert brief["summary"] == brief["evidence"], "a reading, not an invention"
    assert _rows(analyst.OPS_DB, "briefs")[0]["model"] == "evidence"


def test_a_missing_store_is_said_rather_than_invented(tmp_path, monkeypatch):
    _no_desk(tmp_path, monkeypatch)
    _answering(monkeypatch, answer="The desk store is not available.")

    brief = analyst.risk_brief()

    assert "not available" in brief["evidence"]


def test_the_brief_api_answers_the_shape(client, enabled, monkeypatch):
    _answering(monkeypatch, answer="A short brief.")

    for path, kind in (
        ("/api/scaledown/portfolio-brief", "portfolio"),
        ("/api/scaledown/risk-brief", "risk"),
    ):
        body = client.get(path).json()
        assert set(body) == {"at", "kind", "summary", "evidence"}, path
        assert body["kind"] == kind
        assert body["summary"] == "A short brief."


# --- The scenario: arithmetic over the positions on record ------------------


def _positions(**kwargs) -> dict[str, dict]:
    return {row["symbol"]: row for row in kwargs["positions"]}


def test_a_shock_moves_a_long_and_a_short_the_opposite_way(tmp_path, monkeypatch):
    _desk(
        tmp_path,
        monkeypatch,
        positions=[
            ("hft", "BTCUSDT", "long", 2.0, 100.0),
            ("hft", "ETHUSDT", "short", 1.0, 100.0),
        ],
    )

    run = scenario.run(-0.1)

    assert run["shock_pct"] == -0.1
    assert run["total_pnl"] == pytest.approx(-10.0)
    rows = _positions(**run)
    assert rows["BTCUSDT"]["side"] == "long"
    assert rows["BTCUSDT"]["notional"] == pytest.approx(200.0)
    assert rows["BTCUSDT"]["pnl"] == pytest.approx(-20.0)
    assert rows["ETHUSDT"]["pnl"] == pytest.approx(10.0)


def test_a_holding_is_a_long_position(tmp_path, monkeypatch):
    _no_desk(tmp_path, monkeypatch)
    _hold(1000.0, symbol="MVOL.MI", name="MSCI World")

    run = scenario.run(0.2)

    assert run["positions"] == [
        {"symbol": "MVOL.MI", "side": "long", "notional": 1000.0, "pnl": 200.0}
    ]
    assert run["total_pnl"] == pytest.approx(200.0)


def test_a_holding_with_no_ticker_is_named_as_the_desk_names_it(tmp_path, monkeypatch):
    _no_desk(tmp_path, monkeypatch)
    _hold(500.0, symbol=None, name="A fund")

    run = scenario.run(0.1)

    assert run["positions"][0]["symbol"] == "A fund"


def test_the_total_is_the_sum_of_the_positions(tmp_path, monkeypatch):
    _desk(
        tmp_path,
        monkeypatch,
        positions=[
            ("hft", "BTCUSDT", "long", 0.5, 90000.0),
            ("hft", "ETHUSDT", "long", 3.0, 3000.0),
        ],
    )
    _hold(1234.56, symbol="AAPL")

    run = scenario.run(-0.33)

    assert run["total_pnl"] == pytest.approx(sum(row["pnl"] for row in run["positions"]), abs=0.01)


def test_a_symbol_filter_keeps_only_those_positions(tmp_path, monkeypatch):
    _desk(
        tmp_path,
        monkeypatch,
        positions=[
            ("hft", "BTCUSDT", "long", 1.0, 100.0),
            ("hft", "ETHUSDT", "long", 1.0, 100.0),
        ],
    )

    run = scenario.run(0.5, ["ethusdt"])

    assert [row["symbol"] for row in run["positions"]] == ["ETHUSDT"]
    assert run["total_pnl"] == pytest.approx(50.0), "the filter is case-blind"


def test_a_symbol_that_is_held_is_not_invented(tmp_path, monkeypatch):
    _no_desk(tmp_path, monkeypatch)

    run = scenario.run(0.1, ["NOSUCH"])

    assert run["positions"] == []
    assert run["total_pnl"] == 0.0


def test_no_positions_is_zero_and_says_so(tmp_path, monkeypatch):
    _no_desk(tmp_path, monkeypatch)

    run = scenario.run(-0.5)

    assert run["positions"] == []
    assert run["total_pnl"] == 0.0
    assert any("no open position" in line.lower() for line in run["assumptions"])


def test_a_scenario_writes_no_position_and_is_kept(tmp_path, monkeypatch):
    desk = _desk(tmp_path, monkeypatch, positions=[("hft", "BTCUSDT", "long", 1.0, 100.0)])

    with closing(sqlite3.connect(desk)) as conn:
        before = conn.execute("select * from open_positions").fetchall()

    scenario.run(-0.25)

    with closing(sqlite3.connect(desk)) as conn:
        after = conn.execute("select * from open_positions").fetchall()
    assert after == before, "a simulation changes nothing"
    rows = _rows(scenario.OPS_DB, "scenarios")
    assert len(rows) == 1
    assert rows[0]["shock_pct"] == -0.25
    assert json.loads(rows[0]["positions"])[0]["symbol"] == "BTCUSDT"


@pytest.mark.parametrize("shock", [-0.51, 0.51, 1.0, -2.0])
def test_a_shock_outside_the_bound_is_refused_by_the_module(shock):
    with pytest.raises(ValueError):
        scenario.run(shock)


@pytest.mark.parametrize("shock", [float("nan"), float("inf"), float("-inf")])
def test_a_shock_that_is_not_a_number_is_refused_by_the_module(shock):
    with pytest.raises(ValueError):
        scenario.run(shock)


@pytest.mark.parametrize("shock", [-0.51, 0.51, 1.0])
def test_a_shock_outside_the_bound_is_refused_by_the_api(client, shock):
    response = client.post("/api/scaledown/scenario", json={"shock_pct": shock})
    assert response.status_code == 422


# A NaN cannot be asked of the API: JSON has no NaN literal, and FastAPI's own
# 422 handler cannot serialize the offending value back out. The module guard
# above is the one that covers it, and it is the boundary a direct caller
# crosses.


@pytest.mark.parametrize(
    "symbols",
    [["not a symbol"], [""], ["BTCUSDT" * 4], [f"S{i}" for i in range(51)]],
)
def test_a_symbol_filter_outside_the_bound_is_refused(client, symbols):
    response = client.post(
        "/api/scaledown/scenario", json={"shock_pct": 0.1, "symbols": symbols}
    )
    assert response.status_code == 422


def test_the_scenario_api_answers_the_shape(client, tmp_path, monkeypatch):
    _desk(tmp_path, monkeypatch, positions=[("hft", "BTCUSDT", "short", 1.0, 100.0)])

    body = client.post(
        "/api/scaledown/scenario", json={"shock_pct": 0.1, "symbols": ["BTCUSDT"]}
    ).json()

    assert set(body) == {"at", "shock_pct", "total_pnl", "positions", "assumptions"}
    assert set(body["positions"][0]) == {"symbol", "side", "notional", "pnl"}
    assert body["positions"][0]["pnl"] == pytest.approx(-10.0)
    assert body["assumptions"] and all(isinstance(line, str) for line in body["assumptions"])


# --- The prompt lab: the golden cases, under two prompts --------------------


def _scoring(monkeypatch):
    """A keyed desk whose three task models answer what the cases expect.

    `enabled` is faked with them: the fakes are the models a key turns on, so
    a test that asks for a run does not also have to say the desk is on. The
    answers are the cases' own expectations — a fake that answered otherwise
    would measure the fake.
    """
    seen: dict = {"summarize": [], "extract": [], "classify": []}
    extraction = {
        "kind": "flows",
        "symbol": "BTCUSDT",
        "impact": "high",
        "summary": "Spot bitcoin ETFs took in $1.2 billion.",
        "title": "ETF inflows",
    }

    def fake_summarize(text, *, max_tokens=1000):
        seen["summarize"].append(text)
        return "The Fed held at 4.25%-4.50%."

    def fake_extract(text, schema, *, system=None):
        seen["extract"].append({"text": text, "system": system})
        return {"events": [extraction]}

    def fake_classify(text, labels, *, multi_label=False):
        seen["classify"].append(text)
        # The two classify cases: an exploit is high, a blog post is noise.
        return {"top_label": "noise" if "proof-of-reserves" in text else "high"}

    monkeypatch.setattr(gateway_mod, "summarize", fake_summarize)
    monkeypatch.setattr(gateway_mod, "extract", fake_extract)
    monkeypatch.setattr(gateway_mod, "classify", fake_classify)
    monkeypatch.setattr(gateway_mod, "enabled", lambda: True)
    return seen


def _answering_nothing(monkeypatch) -> None:
    """Task models that answer nothing: every case fails both halves."""
    monkeypatch.setattr(gateway_mod, "summarize", lambda text, **kw: None)
    monkeypatch.setattr(gateway_mod, "extract", lambda text, schema, **kw: None)
    monkeypatch.setattr(gateway_mod, "classify", lambda text, labels, **kw: {})


def test_a_baseline_run_scores_the_golden_cases(monkeypatch):
    seen = _scoring(monkeypatch)

    run = prompt_lab.run("baseline")

    assert run["status"] == "ok"
    assert run["variant"] == "baseline"
    assert run["cases"] == len(prompt_lab.golden())
    assert run["score"] == 1.0, "every case answered exactly what it expects"
    assert seen["summarize"][0] == prompt_lab.golden()[0]["input"], "baseline adds no prompt"
    assert seen["extract"][0]["system"] is None


def test_a_variant_changes_the_prompt_and_not_the_cases(monkeypatch):
    seen = _scoring(monkeypatch)

    prompt_lab.run("terse")

    case = prompt_lab.golden()[0]
    assert prompt_lab.VARIANTS["terse"]["summarize"] in seen["summarize"][0]
    assert case["input"] in seen["summarize"][0], "the case travels whole"
    assert seen["extract"][0]["system"] == prompt_lab.VARIANTS["terse"]["extract"]
    assert seen["classify"], "classify takes labels, so its cases run under every variant"


def test_an_answer_a_case_does_not_expect_scores_lower(monkeypatch):
    _scoring(monkeypatch)
    baseline = prompt_lab.run("baseline")

    _answering_nothing(monkeypatch)
    terse = prompt_lab.run("terse")

    assert baseline["score"] == 1.0
    assert terse["score"] == 0.0, "no answer is no schema and no exact match"


def test_a_run_is_kept_and_listed(monkeypatch):
    _scoring(monkeypatch)

    empty = prompt_lab.recent(limit=5)
    assert empty == {"runs": [], "latest": None}

    prompt_lab.run("terse")
    listed = prompt_lab.recent(limit=5)

    assert set(listed) == {"runs", "latest"}
    assert set(listed["runs"][0]) == {"at", "variant", "model", "score", "cases"}
    assert listed["latest"]["variant"] == "terse"
    assert len(_rows(prompt_lab.OPS_DB, "prompt_experiments")) == 1


def test_the_cases_argument_bounds_how_many_run(monkeypatch):
    seen = _scoring(monkeypatch)

    run = prompt_lab.run("baseline", cases=2)

    assert run["cases"] == 2
    assert len(seen["summarize"]) == 1 and len(seen["extract"]) == 1
    assert not seen["classify"], "the third case is not asked"
    assert run["model"] == "extract+summarize"


def test_cases_above_the_golden_set_run_the_golden_set(monkeypatch):
    _scoring(monkeypatch)

    run = prompt_lab.run("baseline", cases=20)

    assert run["cases"] == len(prompt_lab.golden())


@pytest.mark.parametrize("cases", [0, -1, prompt_lab.MAX_CASES + 1])
def test_a_case_bound_outside_the_bound_is_refused_by_the_module(cases):
    with pytest.raises(ValueError):
        prompt_lab.run("baseline", cases=cases)


def test_an_unknown_variant_is_refused_by_the_module():
    with pytest.raises(ValueError):
        prompt_lab.run("nope")


def test_without_a_key_no_experiment_runs(monkeypatch):
    monkeypatch.setattr(gateway_mod, "summarize", _refuse("summarize"))
    monkeypatch.setattr(gateway_mod, "extract", _refuse("extract"))
    monkeypatch.setattr(gateway_mod, "classify", _refuse("classify"))

    run = prompt_lab.run("baseline")

    assert run["status"] == "disabled"
    assert run["at"] is None
    assert run["cases"] == 0
    assert prompt_lab.recent(limit=5) == {"runs": [], "latest": None}
    assert not prompt_lab.OPS_DB.exists()


def test_the_experiments_api_runs_one_and_lists_it(client, monkeypatch):
    _scoring(monkeypatch)

    assert client.get("/api/scaledown/experiments").json() == {"runs": [], "latest": None}

    posted = client.post("/api/scaledown/experiment", json={"variant": "terse", "cases": 2})
    assert posted.status_code == 200
    run = posted.json()
    assert run["variant"] == "terse"
    assert run["cases"] == 2
    assert run["status"] == "ok"

    listed = client.get("/api/scaledown/experiments", params={"limit": 5}).json()
    assert listed["latest"]["variant"] == "terse"
    assert set(listed["runs"][0]) == {"at", "variant", "model", "score", "cases"}


def test_the_experiment_defaults_to_the_default_variant(client, monkeypatch):
    _scoring(monkeypatch)

    run = client.post("/api/scaledown/experiment", json={}).json()

    assert run["variant"] == prompt_lab.DEFAULT_VARIANT


@pytest.mark.parametrize(
    "body", [{"variant": "nope"}, {"cases": 0}, {"cases": prompt_lab.MAX_CASES + 1}]
)
def test_an_experiment_outside_the_bound_is_refused(client, body):
    response = client.post("/api/scaledown/experiment", json=body)
    assert response.status_code == 422


def test_the_experiments_are_bounded(client, monkeypatch):
    _scoring(monkeypatch)
    prompt_lab.run("baseline")

    assert client.get("/api/scaledown/experiments", params={"limit": 0}).status_code == 422
    assert client.get("/api/scaledown/experiments", params={"limit": 101}).status_code == 422


# --- Reading the P3 rows back: the briefs and the scenarios ------------------


@pytest.fixture()
def ops_route(ops_db, monkeypatch):
    """The router reads the same file the three modules write, read-only."""
    monkeypatch.setattr(scaledown_router, "OPS_DB", ops_db)
    return ops_db


def test_the_briefs_route_reads_the_persisted_rows(ops_route, enabled, monkeypatch):
    _answering(monkeypatch, answer="A short brief.")
    analyst.portfolio_brief()
    analyst.risk_brief()

    items = scaledown_router.briefs(kind=None, limit=20)["items"]

    assert [item["kind"] for item in items] == ["risk", "portfolio"], "newest first"
    assert set(items[0]) == {"at", "kind", "summary", "evidence", "model"}
    assert items[0]["summary"] == "A short brief."
    assert items[0]["evidence"], "the row keeps what the sentence was written from"


def test_the_briefs_route_filters_by_kind(ops_route, enabled, monkeypatch):
    _answering(monkeypatch)
    analyst.portfolio_brief()
    analyst.risk_brief()

    assert [item["kind"] for item in scaledown_router.briefs(kind="risk", limit=20)["items"]] == [
        "risk"
    ]
    assert scaledown_router.briefs(kind="nope", limit=20)["items"] == []


def test_the_scenarios_route_reads_the_persisted_runs(ops_route, tmp_path, monkeypatch):
    _no_desk(tmp_path, monkeypatch)
    scenario.run(-0.25, ["BTCUSDT"])

    items = scaledown_router.scenarios(limit=20)["items"]

    assert len(items) == 1
    assert set(items[0]) == {
        "at",
        "shock_pct",
        "symbols",
        "total_pnl",
        "positions",
        "assumptions",
    }
    assert items[0]["shock_pct"] == -0.25
    assert items[0]["symbols"] == ["BTCUSDT"], "the filter is stored as it was given"
    assert items[0]["positions"] == []
    assert items[0]["assumptions"], "the assumptions come back as a list"


def test_a_scenario_row_with_broken_json_is_an_empty_reading(ops_route):
    with closing(sqlite3.connect(ops_route)) as conn, conn:
        conn.execute(
            "create table scenarios(id integer primary key, created_at text not null,"
            " shock_pct real not null, symbols text, total_pnl real not null,"
            " positions text not null, assumptions text not null)"
        )
        conn.execute(
            "insert into scenarios(created_at, shock_pct, symbols, total_pnl, positions,"
            " assumptions) values ('2026-12-06T00:00:00', -0.1, null, 0.0, 'not json', '[]')"
        )

    item = scaledown_router.scenarios(limit=20)["items"][0]

    assert item["positions"] == []
    assert item["symbols"] is None


def test_the_p3_reads_are_bounded_and_never_create_a_file(client, tmp_path, monkeypatch):
    path = tmp_path / "missing" / "scaledown_ops.db"
    monkeypatch.setattr(scaledown_router, "OPS_DB", path)

    for route in ("/api/scaledown/briefs", "/api/scaledown/scenarios"):
        assert client.get(route).json() == {"items": []}, route
        assert client.get(route, params={"limit": 0}).status_code == 422, route
        assert client.get(route, params={"limit": 51}).status_code == 422, route
        assert client.get(route, params={"limit": 50}).status_code == 200, route
    assert not path.exists(), "a read never creates the store"


def test_a_store_path_with_a_hash_is_opened_as_a_uri(client, tmp_path, monkeypatch):
    """`#` is a URI fragment: the path is percent-encoded or the read is lost."""
    path = tmp_path / "ops#1" / "scaledown_ops.db"
    path.parent.mkdir()
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute(
            "create table briefs(id integer primary key, created_at text not null,"
            " kind text not null, summary text not null, evidence text not null,"
            " model text not null)"
        )
        conn.execute(
            "insert into briefs(created_at, kind, summary, evidence, model)"
            " values ('2026-12-06T00:00:00', 'risk', 'A brief.', 'rails', 'summarize')"
        )
    monkeypatch.setattr(scaledown_router, "OPS_DB", path)

    assert client.get("/api/scaledown/briefs").json()["items"][0]["summary"] == "A brief."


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


def test_the_p3_modules_import_no_order_path():
    for module in (analyst, scenario, prompt_lab):
        imported: set[str] = set()
        source = pathlib.Path(module.__file__).read_text()
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module)
        assert imported & ORDER_PATH == set(), module.__name__


def test_the_p3_routes_are_served_once():
    paths = [
        route.path
        for route in app.routes
        if getattr(route, "path", "").startswith("/api/scaledown/")
    ]
    for path in (
        "/api/scaledown/portfolio-brief",
        "/api/scaledown/risk-brief",
        "/api/scaledown/briefs",
        "/api/scaledown/scenario",
        "/api/scaledown/scenarios",
        "/api/scaledown/experiments",
        "/api/scaledown/experiment",
    ):
        assert paths.count(path) == 1, path
