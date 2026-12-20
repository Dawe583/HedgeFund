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
    # The backup contract is a WAL database (design hedge-fund-os.md §3).
    # In rollback mode this nonstop commit loop measures lock starvation,
    # not the consistency property pinned here.
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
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
    written = len(ids) - 10
    assert ids == list(range(10)) + list(range(100, 100 + written))  # a prefix, never a mixture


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


def test_paper_snapshot_copies_each_book_and_only_marks_complete_on_success(tmp_path, monkeypatch):
    for i, folder in enumerate(("data", "data-crypto", "data-tradflow"), start=1):
        path = tmp_path / folder / "hyperliquid-paper" / "desk.db"
        path.parent.mkdir(parents=True)
        _make_db(path, rows=i)
    target = tmp_path / "snapshot"
    backup.copy_paper_books(target, tmp_path)
    assert (target / "complete").is_file()
    assert [len(_rows(target / f"{book}.db")) for book in ("main", "crypto", "tradflow")] == [1, 2, 3]

    with monkeypatch.context() as patch:
        from types import SimpleNamespace

        patch.setattr(backup.shutil, "disk_usage", lambda _: SimpleNamespace(free=1))
        with pytest.raises(SystemExit, match="not enough free space"):
            backup.copy_paper_books(tmp_path / "no-space", tmp_path)
        assert not (tmp_path / "no-space").exists()

    copy = backup.copy_database

    def fail_on_crypto(target, *, source):
        if target.name == "crypto.db":
            raise OSError("disk full")
        copy(target, source=source)

    monkeypatch.setattr(backup, "copy_database", fail_on_crypto)
    failed = tmp_path / "failed"
    with pytest.raises(OSError, match="disk full"):
        backup.copy_paper_books(failed, tmp_path)
    assert not (failed / "complete").exists()


def test_rotation_keeps_latest_success_and_ignores_other_files(tmp_path, monkeypatch):
    root = tmp_path / "snapshots"
    root.mkdir(mode=0o700)
    old = root / "paper-20260101T000000000000Z"
    old.mkdir()
    (old / "complete").touch()
    unrelated = root / "manual"
    unrelated.mkdir()
    interrupted = root / ".pending-a1234_z9"
    interrupted.mkdir()
    (interrupted / "partial.db").touch()

    def fail(directory, state_root):
        directory.mkdir()
        raise OSError("disk full")

    monkeypatch.setattr(backup, "copy_paper_books", fail)
    with pytest.raises(OSError, match="disk full"):
        backup.rotate_paper_books(root, tmp_path, keep=1)
    assert set(root.iterdir()) == {old, unrelated, root / ".rotation.lock"}

    def succeed(directory, state_root):
        directory.mkdir()
        (directory / "complete").touch()

    monkeypatch.setattr(backup, "copy_paper_books", succeed)
    backup.rotate_paper_books(root, tmp_path, keep=1)
    assert not old.exists()
    assert unrelated.is_dir()
    assert len(list(root.glob("paper-*/complete"))) == 1


def test_second_rotation_cannot_remove_an_active_stage(tmp_path):
    import fcntl

    root = tmp_path / "snapshots"
    root.mkdir(mode=0o700)
    active = root / ".pending-a1234_z9"
    active.mkdir()
    with (root / ".rotation.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with pytest.raises(SystemExit, match="another rotation is running"):
            backup.rotate_paper_books(root, tmp_path)
    assert active.is_dir()


def test_paper_admissions_survive_backup_and_missing_sidecar_fails_restore(tmp_path):
    for folder in ("data", "data-crypto", "data-tradflow"):
        path = tmp_path / folder / "hyperliquid-paper" / "desk.db"
        path.parent.mkdir(parents=True)
        with closing(sqlite3.connect(path)) as db:
            db.executescript("CREATE TABLE open_positions (id); CREATE TABLE trades (id);")
    with closing(sqlite3.connect(tmp_path / "data/paper_admissions.db")) as db:
        db.executescript("CREATE TABLE pending (amount); INSERT INTO pending VALUES (27);")
    snapshot = tmp_path / "snapshot"
    backup.copy_paper_books(snapshot, tmp_path)
    backup.restore_paper_drill(snapshot, tmp_path / "restored")
    with closing(sqlite3.connect(tmp_path / "restored/paper_admissions.db")) as db:
        assert db.execute("SELECT amount FROM pending").fetchall() == [(27,)]
    (snapshot / "paper_admissions.db").rename(snapshot / "missing")
    with pytest.raises(SystemExit, match="lacks paper_admissions"):
        backup.restore_paper_drill(snapshot, tmp_path / "incomplete")


def test_restore_drill_requires_complete_snapshot_and_new_destination(tmp_path):
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    target = tmp_path / "restored"
    with pytest.raises(SystemExit, match="no complete marker"):
        backup.restore_paper_drill(snapshot, target)
    assert not target.exists()

    for i, book in enumerate(backup.PAPER_BOOKS, 1):
        with closing(sqlite3.connect(snapshot / f"{book}.db")) as db, db:
            db.executescript("CREATE TABLE open_positions (id); CREATE TABLE trades (id);")
            db.executemany("INSERT INTO trades VALUES (?)", [(n,) for n in range(i)])
    (snapshot / "complete").touch()
    assert backup.main(["--restore-paper-drill", str(snapshot), str(target)]) == 0
    assert (target / "complete").is_file()
    assert target.stat().st_mode & 0o077 == 0
    assert [(target / f"{book}.db").is_file() for book in backup.PAPER_BOOKS] == [True] * 3
    with pytest.raises(FileExistsError):
        backup.restore_paper_drill(snapshot, target)
