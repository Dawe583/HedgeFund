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

import sys
from contextlib import suppress
from pathlib import Path

from app.database import _database_file, _sqlite_copy


def copy_database(target: Path) -> None:
    """Copy the live database onto target, atomically, or raise.

    TARGET may not exist yet — the backup API creates the destination. An
    interrupted copy leaves only a `.part` file, which the next run overwrites
    (an interrupted copy is never a backup anyone should restore).
    """
    source = _database_file()
    if source is None or not source.is_file():
        raise SystemExit(
            f"backup refused: DATABASE_URL does not name an existing file ({source})."
        )
    part = target.with_name(target.name + ".part")
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        _sqlite_copy(source, part)
        part.replace(target)
    except Exception:
        with suppress(OSError):
            part.unlink(missing_ok=True)
        raise


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    if len(args) != 1 or args[0] in ("-h", "--help"):
        print(__doc__.strip().splitlines()[0])
        print("usage: python -m app.backup TARGET")
        return 2 if len(args) != 1 else 0
    copy_database(Path(args[0]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
