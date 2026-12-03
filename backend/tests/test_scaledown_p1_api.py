from __future__ import annotations

import sqlite3

from app.routers import scaledown


def _db(path):
    con = sqlite3.connect(path)
    con.executescript(
        """
        create table digests(day text unique, content text, updated_at text);
        create table events(id integer primary key, created_at text, kind text, symbol text,
                            impact text, title text, summary text);
        create table postmortems(id integer primary key, created_at text, trades_n int, wins_n int,
                                 losses_n int, pnl real, window_start text, window_end text, lessons text);
        create table evals(id integer primary key, day text, model text, score real, created_at text);
        """
    )
    con.executemany(
        "insert into digests values (?,?,?)",
        [("2026-12-03", "digest body", "2026-12-03T23:00:00Z")],
    )
    con.execute(
        "insert into events(created_at,kind,symbol,impact,title,summary) values (?,?,?,?,?,?)",
        ("2026-12-03T23:00:00Z", "macro", "BTC", "high", "CPI", "cooling"),
    )
    con.execute(
        "insert into postmortems(created_at,trades_n,wins_n,losses_n,pnl,window_start,window_end,lessons) "
        "values (?,?,?,?,?,?,?,?)",
        ("2026-12-03T23:00:00Z", 2, 1, 1, -1.5, "a", "b", "wait for the close"),
    )
    con.executemany(
        "insert into evals(day,model,score,created_at) values (?,?,?,?)",
        [("2026-12-03", "extract", 0.75, "x"), ("2026-12-03", "extract", 1.0, "y")],
    )
    con.commit()
    con.close()


def test_empty_ops_db_is_an_empty_desk(tmp_path, monkeypatch):
    monkeypatch.setattr(scaledown, "OPS_DB", tmp_path / "missing.db")
    assert scaledown.digest(limit=20) == {"items": [], "updated_at": None}
    assert scaledown.events(limit=20) == {"events": []}
    assert scaledown.postmortems(limit=10) == {"items": []}
    assert scaledown.eval_runs(limit=20) == {"runs": [], "latest": None}


def test_routes_read_the_p1_tables(tmp_path, monkeypatch):
    path = tmp_path / "ops.db"
    _db(path)
    monkeypatch.setattr(scaledown, "OPS_DB", path)

    assert scaledown.digest(limit=20)["items"][0]["summary"] == "digest body"
    assert scaledown.events(limit=20)["events"][0]["impact"] == "high"
    assert scaledown.postmortems(limit=10)["items"][0]["pnl"] == -1.5
    ev = scaledown.eval_runs(limit=20)
    assert ev["latest"]["model"] == "extract"
    assert ev["latest"]["cases"] == 2
    assert ev["latest"]["score"] == 0.875
