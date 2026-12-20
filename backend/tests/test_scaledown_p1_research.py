"""The P1 research automation: digest, events, postmortem and eval.

Every test owns the ops file, the notes file and the desk file it touches, and
fakes the three task models, so the suite makes no paid call and writes
nothing into the checkout. The `_scaledown_is_off` fixture in `conftest.py` is
the floor: a test that forgets to fake a model gets a gateway with no key,
which answers None rather than calling out.

The last test is the paper-only guard: none of these modules may import the
order path.
"""

from __future__ import annotations

import ast
import pathlib
import sqlite3
import threading
from contextlib import closing

import pytest

import scaledown_client
import scaledown_eval
from trading import scaledown_digest as digest
from trading import scaledown_events as events
from trading import scaledown_postmortem as postmortem


@pytest.fixture(autouse=True)
def _scratch_ops(tmp_path, monkeypatch):
    """Every test owns the file the four modules keep their rows in."""
    for module in (digest, events, postmortem, scaledown_eval):
        monkeypatch.setattr(module, "OPS_DB", tmp_path / "scaledown_ops.db")
    monkeypatch.setattr(digest, "NOTES", tmp_path / "digest.md")


@pytest.fixture
def enabled(monkeypatch):
    """A key is present, as far as the modules are concerned.

    `enabled` is faked rather than the environment set: a test that misses a
    model fake then reaches a gateway built with no key, which answers None
    instead of paying for an answer.
    """
    monkeypatch.setattr(scaledown_client, "enabled", lambda: True)


def _refuse(name: str):
    def refuse(*args, **kwargs):
        raise AssertionError(f"{name} was called while the desk was disabled")

    return refuse


def _rows(path: pathlib.Path | str, table: str) -> list[dict]:
    if not pathlib.Path(path).exists():
        return []
    with closing(sqlite3.connect(path)) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(row) for row in conn.execute(f"SELECT * FROM {table}")]


TRADES = (
    (
        1, "hft", "BTCUSDT", "long", 0.01, 100000.0, 101000.0,
        "2026-01-01T00:00:00", "2026-01-01T04:00:00", 10.0, 0.5,
    ),
    (
        2, "hft", "BTCUSDT", "short", 0.01, 101000.0, 101500.0,
        "2026-01-01T04:00:00", "2026-01-01T08:00:00", -5.0, 0.5,
    ),
)


def _desk(tmp_path, rows=TRADES) -> pathlib.Path:
    """A desk database with closed trades in it, and nothing else."""
    tmp_path = pathlib.Path(tmp_path)
    tmp_path.mkdir(parents=True, exist_ok=True)
    path = tmp_path / "desk.db"
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute(
            "CREATE TABLE trades (id INTEGER PRIMARY KEY, bot TEXT, symbol TEXT,"
            " side TEXT, qty REAL, entry_price REAL, exit_price REAL,"
            " entry_time TEXT, exit_time TEXT, pnl REAL, fees REAL)"
        )
        conn.executemany(
            "INSERT INTO trades (id, bot, symbol, side, qty, entry_price,"
            " exit_price, entry_time, exit_time, pnl, fees)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
    return path


# --- The digest -------------------------------------------------------------


def test_a_disabled_digest_reads_and_writes_nothing(monkeypatch):
    monkeypatch.setattr(scaledown_client, "summarize", _refuse("summarize"))
    monkeypatch.setattr(digest, "_readers", _refuse("_readers"))

    assert digest.run_once() == {"status": "disabled"}
    assert not digest.OPS_DB.exists()
    assert not digest.NOTES.exists()


def test_one_digest_a_day_and_a_second_identical_run_is_quiet(enabled, monkeypatch):
    monkeypatch.setattr(scaledown_client, "summarize", lambda text, **kw: "the desk is quiet")
    monkeypatch.setattr(digest, "_readers", lambda: {"market": lambda: "BTCUSDT 100000"})

    first = digest.run_once()
    second = digest.run_once()

    assert first["status"] == "written"
    assert second["status"] == "unchanged"
    rows = _rows(digest.OPS_DB, "digests")
    assert len(rows) == 1
    assert rows[0]["content"] == "the desk is quiet"
    assert rows[0]["model"] == "summarize"
    assert digest.NOTES.read_text().count("the desk is quiet") == 1


def test_a_changed_digest_replaces_the_day_and_appends_a_note(enabled, monkeypatch):
    words = {"now": "first read"}
    monkeypatch.setattr(scaledown_client, "summarize", lambda text, **kw: words["now"])
    monkeypatch.setattr(digest, "_readers", lambda: {"market": lambda: "one bar"})

    digest.run_once()
    words["now"] = "second read"
    assert digest.run_once()["status"] == "written"

    assert [row["content"] for row in _rows(digest.OPS_DB, "digests")] == ["second read"]
    notes = digest.NOTES.read_text()
    assert "first read" in notes
    assert "second read" in notes


def test_a_summarizer_that_answers_nothing_keeps_the_sections(enabled, monkeypatch):
    monkeypatch.setattr(scaledown_client, "summarize", lambda text, **kw: None)
    monkeypatch.setattr(digest, "_readers", lambda: {"engine": lambda: "both paper engines up"})

    assert digest.run_once()["status"] == "written"

    row = _rows(digest.OPS_DB, "digests")[0]
    assert row["model"] == "sections"
    assert "both paper engines up" in row["content"]


def test_a_missing_store_is_a_section_not_a_crash(monkeypatch):
    def missing():
        raise sqlite3.OperationalError("unable to open database file")

    monkeypatch.setattr(digest, "_readers", lambda: {"market": missing, "engine": lambda: "up"})

    sections = digest.gather()

    assert sections["market"].startswith("unavailable: OperationalError")
    assert sections["engine"] == "up"


def test_two_writers_keep_both_sections(tmp_path):
    notes = tmp_path / "notes.md"
    bodies = [f"section {index}\n" for index in range(8)]
    threads = [
        threading.Thread(target=digest.append_note, args=(notes, body)) for body in bodies
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    text = notes.read_text()
    assert all(body in text for body in bodies)


# --- The events -------------------------------------------------------------


def test_news_watch_uses_sourced_headlines_without_openrouter(tmp_path, monkeypatch):
    from trading import scaledown_news_watch as watch

    notes = tmp_path / "news.md"
    monkeypatch.setattr(watch, "NOTES", notes)
    monkeypatch.setattr(watch.websearch, "search", lambda q: watch.websearch.Search(query=q, failure="offline"))
    monkeypatch.setattr(watch.market, "_fetch_top_news", lambda q: [
        {"title": "ETF flows", "link": "https://example.org/flows", "publisher": "Wire", "publishedAt": "Tue"}
    ])
    watch.run_once(0)
    assert "ETF flows (Wire, Tue) https://example.org/flows" in notes.read_text()


@pytest.mark.parametrize("wrapped", [True, False])
def test_an_event_is_one_row_however_often_it_is_seen(enabled, monkeypatch, wrapped):
    monkeypatch.setattr(
        events,
        "_fetch_news",
        lambda query, limit: [
            {"title": "Spot bitcoin ETFs take in $1.2bn", "publisher": "Wire", "publishedAt": "Tue"}
        ],
    )
    monkeypatch.setattr(
        scaledown_client,
        "extract",
        lambda text, schema, system=None: {
            "events": [
                {
                    "symbol": "btcusdt",
                    "kind": "flows",
                    "impact": "high",
                    "title": "Spot bitcoin ETFs take in $1.2bn",
                    "summary": "Net inflows of $1.2bn on Tuesday.",
                }
            ]
        },
    )
    monkeypatch.setattr(scaledown_client, "classify", lambda text, labels, **kw: {"top_label": "high"})

    if wrapped:
        extract = scaledown_client.extract
        monkeypatch.setattr(scaledown_client, "extract", lambda *a, **kw: {
            "entities": [], "structured_result": extract(*a, **kw),
        })
    first = events.run_once()
    second = events.run_once()

    assert first["new"] == 1
    assert second["new"] == 0
    assert second["duplicates"] == 1
    rows = _rows(events.OPS_DB, "events")
    assert len(rows) == 1
    assert (rows[0]["symbol"], rows[0]["kind"], rows[0]["impact"]) == ("BTCUSDT", "flows", "high")


def test_a_classifier_that_answers_nothing_keeps_the_extracted_impact(enabled, monkeypatch):
    monkeypatch.setattr(events, "_fetch_news", lambda query, limit: [{"title": "ETF flows"}])
    monkeypatch.setattr(
        scaledown_client,
        "extract",
        lambda text, schema, system=None: {
            "events": [
                {
                    "symbol": "ETHUSDT",
                    "kind": "flows",
                    "impact": "medium",
                    "title": "ETF flows",
                    "summary": "A moderate week.",
                }
            ]
        },
    )
    monkeypatch.setattr(scaledown_client, "classify", lambda text, labels, **kw: None)

    events.run_once()

    assert _rows(events.OPS_DB, "events")[0]["impact"] == "medium"


def test_an_impact_nobody_named_is_unknown_not_noise(enabled, monkeypatch):
    monkeypatch.setattr(events, "_fetch_news", lambda query, limit: [{"title": "A story"}])
    monkeypatch.setattr(
        scaledown_client,
        "extract",
        lambda text, schema, system=None: {
            "events": [
                {
                    "symbol": "",
                    "kind": "other",
                    "impact": "",
                    "title": "A story",
                    "summary": "Something happened.",
                }
            ]
        },
    )
    monkeypatch.setattr(scaledown_client, "classify", lambda text, labels, **kw: None)

    events.run_once()

    assert _rows(events.OPS_DB, "events")[0]["impact"] == "unknown"


def test_a_kind_outside_the_vocabulary_is_other(enabled, monkeypatch):
    monkeypatch.setattr(events, "_fetch_news", lambda query, limit: [{"title": "A story"}])
    monkeypatch.setattr(
        scaledown_client,
        "extract",
        lambda text, schema, system=None: {
            "events": [
                {
                    "symbol": "BTCUSDT",
                    "kind": "market rumour",
                    "impact": "low",
                    "title": "A story",
                    "summary": "Something happened.",
                }
            ]
        },
    )
    monkeypatch.setattr(scaledown_client, "classify", lambda text, labels, **kw: {"top_label": "low"})

    events.run_once()

    assert _rows(events.OPS_DB, "events")[0]["kind"] == "other"


def test_an_extract_that_is_not_events_is_no_events(enabled, monkeypatch):
    monkeypatch.setattr(events, "_fetch_news", lambda query, limit: [{"title": "A story"}])
    monkeypatch.setattr(scaledown_client, "extract", lambda text, schema, system=None: "not events")

    result = events.run_once()

    assert result["events"] == 0
    assert result["new"] == 0
    assert _rows(events.OPS_DB, "events") == []


def test_a_disabled_events_loop_fetches_no_news(monkeypatch):
    monkeypatch.setattr(events, "_fetch_news", _refuse("_fetch_news"))
    monkeypatch.setattr(scaledown_client, "extract", _refuse("extract"))

    assert events.run_once() == {"status": "disabled"}
    assert not events.OPS_DB.exists()


# --- The postmortem ---------------------------------------------------------


def test_a_postmortem_reads_the_trades_and_leaves_them_alone(tmp_path, enabled, monkeypatch):
    desk = _desk(tmp_path)
    before = _rows(desk, "trades")
    monkeypatch.setattr(scaledown_client, "summarize", lambda text, **kw: "two lessons")

    result = postmortem.run_once(path=desk)

    assert result["status"] == "written"
    assert _rows(desk, "trades") == before
    row = _rows(postmortem.OPS_DB, "postmortems")[0]
    assert row["lessons"] == "two lessons"
    assert (row["trades_n"], row["wins_n"], row["losses_n"]) == (2, 1, 1)
    assert row["pnl"] == pytest.approx(5.0)


def test_the_same_batch_is_one_row_and_one_call(tmp_path, enabled, monkeypatch):
    desk = _desk(tmp_path)
    calls: list[str] = []
    monkeypatch.setattr(
        scaledown_client, "summarize", lambda text, **kw: (calls.append(text), "lessons")[1]
    )

    first = postmortem.run_once(path=desk)
    second = postmortem.run_once(path=desk)

    assert first["status"] == "written"
    assert second["status"] == "unchanged"
    assert len(calls) == 1
    assert len(_rows(postmortem.OPS_DB, "postmortems")) == 1


def _closed(**over) -> dict:
    """One closed trade as `closed_trades` returns it, with one field changed."""
    return {
        "id": 1,
        "bot": "hft",
        "symbol": "BTCUSDT",
        "side": "long",
        "qty": 0.01,
        "entry_price": 100.0,
        "exit_price": 110.0,
        "entry_time": "2026-01-01T00:00:00",
        "exit_time": "2026-01-01T04:00:00",
        "pnl": 10.0,
        "fees": 0.5,
        **over,
    }


def test_the_stats_carry_the_expectancy_and_the_win_rate():
    numbers = postmortem.stats(
        [_closed(pnl=10.0), _closed(id=2, pnl=-5.0), _closed(id=3, pnl=0.0)]
    )

    assert (numbers["trades"], numbers["wins"], numbers["losses"], numbers["flat"]) == (
        3,
        1,
        1,
        1,
    )
    assert numbers["pnl"] == pytest.approx(5.0), "the keys the lessons stood on remain"
    assert numbers["avg"] == pytest.approx(5.0 / 3)
    assert numbers["expectancy"] == pytest.approx(numbers["pnl"] / numbers["trades"])
    assert numbers["win_rate"] == pytest.approx(1 / 3)
    assert numbers["avg_win"] == pytest.approx(10.0)
    assert numbers["avg_loss"] == pytest.approx(-5.0)
    assert numbers["bots"]["hft"]["trades"] == 3


def test_the_bots_are_summarized_apart():
    numbers = postmortem.stats(
        [_closed(pnl=10.0), _closed(id=2, bot="scalp", pnl=-2.0)]
    )

    assert numbers["bots"]["hft"]["pnl"] == pytest.approx(10.0)
    assert numbers["bots"]["scalp"]["pnl"] == pytest.approx(-2.0)
    assert numbers["bots"]["hft"]["win_rate"] == pytest.approx(1.0)


def test_a_trade_that_names_no_bot_has_no_breakdown():
    numbers = postmortem.stats([_closed(bot=None)])

    assert "bots" not in numbers, "a breakdown nobody can be named in is not invented"
    assert numbers["expectancy"] == pytest.approx(10.0)


def test_the_desk_is_opened_through_its_uri(tmp_path, enabled, monkeypatch):
    """A `#` in the path is a fragment to SQLite unless the path is a URI."""
    desk = _desk(tmp_path / "desk#1")
    monkeypatch.setattr(scaledown_client, "summarize", lambda text, **kw: "two lessons")

    assert [trade["id"] for trade in postmortem.closed_trades(path=desk)] == [2, 1]
    assert postmortem.run_once(path=desk)["status"] == "written"


def test_the_desk_connection_refuses_a_write(tmp_path):
    desk = _desk(tmp_path)

    with (
        pytest.raises(sqlite3.OperationalError, match="readonly"),
        closing(postmortem._desk(desk)) as conn,
    ):
        conn.execute("DELETE FROM trades")


def test_a_desk_with_no_trades_table_is_no_trades(tmp_path, enabled, monkeypatch):
    path = tmp_path / "empty.db"
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("CREATE TABLE other (x INTEGER)")
    monkeypatch.setattr(scaledown_client, "summarize", _refuse("summarize"))

    assert postmortem.run_once(path=path) == {"status": "no_trades", "db": str(postmortem.OPS_DB)}


def test_a_disabled_postmortem_reads_no_ledger(monkeypatch):
    monkeypatch.setattr(postmortem, "closed_trades", _refuse("closed_trades"))

    assert postmortem.run_once() == {"status": "disabled"}
    assert not postmortem.OPS_DB.exists()


# --- The eval ---------------------------------------------------------------


def _answer_every_case(monkeypatch):
    monkeypatch.setattr(
        scaledown_client, "summarize", lambda text, **kw: "The Fed held rates at 4.25%."
    )
    monkeypatch.setattr(
        scaledown_client,
        "extract",
        lambda text, schema, system=None: {
            "events": [
                {
                    "symbol": "BTCUSDT",
                    "kind": "flows",
                    "impact": "high",
                    "title": "ETF inflows",
                    "summary": "Spot ETFs took in $1.2bn on Tuesday.",
                }
            ]
        },
    )
    monkeypatch.setattr(
        scaledown_client,
        "classify",
        lambda text, labels, **kw: {"top_label": "high" if "exploit" in text else "noise"},
    )


def test_the_golden_set_is_scored_on_schema_and_exact(enabled, monkeypatch):
    _answer_every_case(monkeypatch)

    result = scaledown_eval.run_once()

    assert result["cases"] == len(scaledown_eval.GOLDEN)
    assert result["schema"] == len(scaledown_eval.GOLDEN)
    assert result["exact"] == len(scaledown_eval.GOLDEN)
    rows = _rows(scaledown_eval.OPS_DB, "evals")
    assert len(rows) == len(scaledown_eval.GOLDEN)
    assert all(row["score"] == 1.0 for row in rows)


def test_an_answer_that_never_came_scores_zero(enabled, monkeypatch):
    monkeypatch.setattr(scaledown_client, "summarize", lambda *a, **kw: None)
    monkeypatch.setattr(scaledown_client, "extract", lambda *a, **kw: None)
    monkeypatch.setattr(scaledown_client, "classify", lambda *a, **kw: None)

    result = scaledown_eval.run_once()

    assert result["schema"] == 0
    assert result["exact"] == 0
    assert all(row["detail"] == "no answer" for row in _rows(scaledown_eval.OPS_DB, "evals"))


def test_a_second_eval_run_replaces_the_day_instead_of_growing_it(enabled, monkeypatch):
    _answer_every_case(monkeypatch)

    scaledown_eval.run_once()
    scaledown_eval.run_once()

    assert len(_rows(scaledown_eval.OPS_DB, "evals")) == len(scaledown_eval.GOLDEN)


def test_a_disabled_eval_asks_nothing(monkeypatch):
    monkeypatch.setattr(scaledown_client, "summarize", _refuse("summarize"))
    monkeypatch.setattr(scaledown_client, "extract", _refuse("extract"))
    monkeypatch.setattr(scaledown_client, "classify", _refuse("classify"))

    assert scaledown_eval.run_once() == {"status": "disabled"}
    assert not scaledown_eval.OPS_DB.exists()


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


def test_the_research_modules_import_no_order_path():
    from trading import scaledown_news_watch, scaledown_research

    for module in (digest, events, postmortem, scaledown_eval, scaledown_research, scaledown_news_watch):
        imported: set[str] = set()
        for node in ast.walk(ast.parse(pathlib.Path(module.__file__).read_text())):
            if isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module)
        assert imported & ORDER_PATH == set(), module.__name__
