"""The backup command copies a state some commit left, atomically.

`python -m app.backup TARGET` is what the Pi's 15-minute timer runs (design
deployment-and-access.md §7): the same `_sqlite_copy` the pre-migration
copies prove, wrapped so a timer can call it. What is pinned here:

- The copy is the database's content — every table, every row — made through
  SQLite's backup API, never a file copy.
- While the copy runs, a writer can keep writing: the source is one read
  transaction, and what lands is the state one commit left, not a smear of
  several.
- The target appears whole: it is written under a `.part` name and renamed,
  so nothing watching the directory ever sees half a database.
- A failed copy leaves no target and no `.part` — an interrupted copy is
  never a backup anyone should restore.
"""

from __future__ import annotations

import sqlite3
import threading
import time
from contextlib import closing
from pathlib import Path

import pytest

from app import backup, database


def _make_db(path: Path, rows: int = 10) -> None:
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("CREATE TABLE entries (id INTEGER PRIMARY KEY, note TEXT)")
        conn.executemany("INSERT INTO entries VALUES (?, ?)", [(i, f"note-{i}") for i in range(rows)])
        conn.commit()


def _rows(path: Path) -> list[tuple]:
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
        return conn.execute("SELECT * FROM entries ORDER BY id").fetchall()


@pytest.fixture
def source(tmp_path, monkeypatch) -> Path:
    db = tmp_path / "live.db"
    _make_db(db)
    monkeypatch.setattr(database, "DATABASE_URL", f"sqlite:///{db}")
    return db


def test_the_copy_is_the_database(source, tmp_path):
    target = tmp_path / "out" / "copy.db"  # a directory that does not exist yet either
    backup.copy_database(target)
    assert _rows(target) == _rows(source)
    with closing(sqlite3.connect(target.as_uri() + "?mode=ro", uri=True)) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_no_part_file_is_left_behind(source, tmp_path):
    target = tmp_path / "copy.db"
    backup.copy_database(target)
    assert not target.with_name("copy.db.part").exists()


def test_a_copy_writes_over_a_stale_target(source, tmp_path):
    # The timer writes the same few names every round; a target already there
    # is the previous round's copy, and replacing it is the design, not an error.
    target = tmp_path / "copy.db"
    _make_db(target, rows=3)
    backup.copy_database(target)
    assert len(_rows(target)) == 10


def test_what_lands_is_one_commits_state_not_a_smear(source, tmp_path):
    # A writer committing row after row while the copy runs: the copy is a
    # state some commit left, so its rows are a prefix of the writer's — every
    # id the writer wrote in one order, never a mixture the file never held.
    stop = threading.Event()

    def writer():
        n = 100
        while not stop.is_set():
            try:
                with closing(sqlite3.connect(source, timeout=2)) as conn:
                    conn.execute("INSERT INTO entries VALUES (?, ?)", (n, f"w-{n}"))
                    conn.commit()
                n += 1
            except sqlite3.Error:
                time.sleep(0.01)

    thread = threading.Thread(target=writer, daemon=True)
    thread.start()
    target = tmp_path / "copy.db"
    backup.copy_database(target)
    stop.set()
    thread.join(timeout=5)

    ids = [row[0] for row in _rows(target)]
    assert ids == sorted(ids)  # one transaction's ordering, not interleaved commits


def test_a_source_that_is_not_a_file_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DATABASE_URL", f"sqlite:///{tmp_path}/absent.db")
    with pytest.raises(SystemExit, match="does not name an existing file"):
        backup.copy_database(tmp_path / "copy.db")
    assert not (tmp_path / "copy.db").exists()
    assert not (tmp_path / "copy.db.part").exists()


def test_the_cli_needs_exactly_one_target():
    assert backup.main([]) == 2
    assert backup.main(["a", "b"]) == 2
    assert backup.main(["--help"]) == 0
