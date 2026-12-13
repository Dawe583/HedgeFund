"""A command-line copy of the database, through SQLite's online backup API.

`python -m app.backup TARGET` copies the live database (DATABASE_URL, or
backend/data.db) onto TARGET in one step, reusing `_sqlite_copy` — the
mechanism pre-migration copies already prove every start: one read
transaction, always a state some commit left, never one caught halfway. A
plain file copy of a live WAL database is a torn state; never use cp.

This is the command `scripts/pi-backup.sh` runs on the backup timer (design
`docs/design/deployment-and-access.md` §7): every fifteen minutes into a
rotated directory. The wrapper is deliberately thin — rotation, pruning and
the off-Pi sync are the shell script's, because those are policy while this
is mechanism.

Atomicity: the copy is written to TARGET + ".part" and renamed once whole,
so a file with the target name is always a complete copy — the same rule the
pre-migration copies follow.
"""

from __future__ import annotations

import os
import re
import shutil
import sqlite3
import sys
import tempfile
from contextlib import closing, suppress
from datetime import UTC, datetime
from pathlib import Path

from app.database import _database_file, _sqlite_copy

PAPER_BOOKS = ("main", "crypto", "tradflow")


def copy_database(target: Path, *, source: Path | None = None) -> None:
    """Copy the live database onto target, atomically, or raise.

    TARGET may not exist yet — the backup API creates the destination. An
    interrupted copy leaves only a `.part` file, which the next run overwrites
    (an interrupted copy is never a backup anyone should restore).
    """
    source = source if source is not None else _database_file()
    if source is None or not source.is_file():
        raise SystemExit(
            f"backup refused: DATABASE_URL does not name an existing file ({source})."
        )
    part = target.with_name(target.name + ".part")
    if source.resolve() in (target.resolve(), part.resolve()):
        raise ValueError("backup target must not be the source database")
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        _sqlite_copy(source.resolve(), part)
        part.replace(target)
    except Exception:
        with suppress(OSError):
            part.unlink(missing_ok=True)
        raise


def copy_paper_books(directory: Path, state_root: Path) -> None:
    books = {
        book: state_root / folder / "hyperliquid-paper" / "desk.db"
        for book, folder in zip(PAPER_BOOKS, ("data", "data-crypto", "data-tradflow"), strict=True)
    }
    missing = [book for book, path in books.items() if not path.is_file()]
    if missing:
        raise SystemExit(f"paper backup refused: missing books: {', '.join(missing)}")
    admissions = state_root / "data" / "paper_admissions.db"
    if admissions.exists():
        books = {"paper_admissions": admissions, **books}
    needed = 0
    for source in books.values():
        needed += source.stat().st_size
        with suppress(FileNotFoundError):
            needed += source.with_name(source.name + "-wal").stat().st_size
    if shutil.disk_usage(directory.parent).free < 2 * needed:
        raise SystemExit("paper backup refused: not enough free space for a new snapshot")
    directory.mkdir(mode=0o700)
    for book, source in books.items():
        copy_database(directory / f"{book}.db", source=source)
    with (directory / "complete").open("x") as marker:
        if "paper_admissions" in books:
            marker.write("paper_admissions\n")


def restore_paper_drill(snapshot: Path, target: Path) -> None:
    """Reopen a complete generation in a new directory, never in a live book."""
    if not (snapshot / "complete").is_file():
        raise SystemExit("restore refused: snapshot has no complete marker")
    books = PAPER_BOOKS
    marker = (snapshot / "complete").read_text().strip()
    if marker == "paper_admissions":
        books += ("paper_admissions",)
    elif marker:
        raise SystemExit("restore refused: unrecognized snapshot marker")
    for book in books:
        if not (snapshot / f"{book}.db").is_file():
            raise SystemExit(f"restore refused: snapshot lacks {book}.db")
    target.mkdir(mode=0o700, exist_ok=False)
    for book in books:
        restored = target / f"{book}.db"
        copy_database(restored, source=snapshot / restored.name)
        with closing(sqlite3.connect(f"{restored.resolve().as_uri()}?mode=ro", uri=True)) as db:
            if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise SystemExit(f"restore failed integrity check: {book}")
            if book == "paper_admissions":
                pending = db.execute("SELECT count(*) FROM pending").fetchone()[0]
                print(f"{book}: integrity ok; pending={pending}")
                continue
            positions = db.execute("SELECT count(*) FROM open_positions").fetchone()[0]
            trades = db.execute("SELECT count(*) FROM trades").fetchone()[0]
            print(f"{book}: integrity ok; open_positions={positions}; trades={trades}")
    (target / "complete").write_text(marker)


def rotate_paper_books(root: Path, state_root: Path, *, keep: int = 24) -> None:
    """Publish a full generation before retiring any previous generation."""
    import fcntl

    if keep < 1:
        raise ValueError("at least one paper snapshot must be retained")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if root.is_symlink() or root.stat().st_mode & 0o077:
        raise ValueError("paper snapshot root must be a private directory")
    with (root / ".rotation.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise SystemExit("paper backup refused: another rotation is running") from exc
        _rotate_locked(root, state_root, keep)


def _rotate_locked(root: Path, state_root: Path, keep: int) -> None:
    # The lock excludes another writer, so staging left by an interrupted run is disposable.
    for entry in root.iterdir():
        if re.fullmatch(r"\.pending-[a-z0-9_]{8}", entry.name) and not entry.is_symlink() and entry.is_dir():
            shutil.rmtree(entry)
    name = datetime.now(UTC).strftime("paper-%Y%m%dT%H%M%S%fZ")
    with tempfile.TemporaryDirectory(prefix=".pending-", dir=root) as staging:
        snapshot = Path(staging) / name
        copy_paper_books(snapshot, state_root)
        snapshot.rename(root / name)
    completed = sorted(
        entry for entry in root.iterdir()
        if entry.name != name and re.fullmatch(r"paper-\d{8}T\d{12}Z", entry.name)
        and not entry.is_symlink() and (entry / "complete").is_file()
    )
    for expired in completed[:max(0, len(completed) - keep + 1)]:
        shutil.rmtree(expired)


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    if len(args) == 3 and args[0] == "--paper":
        copy_paper_books(Path(args[1]), Path(args[2]))
        return 0
    if len(args) == 3 and args[0] == "--rotate-paper":
        rotate_paper_books(Path(args[1]), Path(args[2]))
        return 0
    if len(args) == 3 and args[0] == "--restore-paper-drill":
        restore_paper_drill(Path(args[1]), Path(args[2]))
        return 0
    if len(args) != 1 or args[0] in ("-h", "--help"):
        print(__doc__.strip().splitlines()[0])
        print("usage: python -m app.backup TARGET")
        print("       python -m app.backup --paper TARGET_DIRECTORY STATE_ROOT")
        print("       python -m app.backup --rotate-paper PRIVATE_ROOT STATE_ROOT")
        print("       python -m app.backup --restore-paper-drill SNAPSHOT NEW_DIRECTORY")
        return 2 if len(args) != 1 else 0
    copy_database(Path(args[0]))
    return 0


if __name__ == "__main__":
    os.umask(0o077)
    raise SystemExit(main())
