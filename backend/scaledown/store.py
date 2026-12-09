"""One SQLite file behind the gateway's cache and its call log.

The two stores share a file because they answer the same question from two
sides — what was asked before, and what it cost — and one file is one thing to
back up or delete. A connection is opened per operation and closed again: the
gateway is reached from FastAPI's threadpool and from async callers, and a
sqlite3 connection is safe to share across neither.
"""

from __future__ import annotations

import os
import pathlib
import sqlite3

# `backend/scaledown/store.py` -> `backend/data/`, next to the app's own
# records. `backend/data/*` is ignored by git, so the cache and the call log
# never end up in a commit.
DATA_DIR = pathlib.Path(os.environ.get("SCALEDOWN_DATA_DIR", pathlib.Path(__file__).resolve().parents[1] / "data")).expanduser()
DEFAULT_DB = DATA_DIR / "scaledown_gateway.db"
BUSY_TIMEOUT_S = 5.0


def connect(path: pathlib.Path | str) -> sqlite3.Connection:
    """A connection with the pragmas a file two writers share needs.

    WAL lets the metrics endpoint read while a call is being recorded; the
    busy timeout turns whatever lock contention is left into a short wait
    instead of an immediate `database is locked` under a burst.
    """
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=BUSY_TIMEOUT_S)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute(f"PRAGMA busy_timeout={int(BUSY_TIMEOUT_S * 1000)}")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn
