"""Response cache for the ScaleDown gateway, keyed by content.

The key is SHA-256 over (model, payload, system), canonicalised so a dict
built in a different order is the same question. Entries carry an expiry and
the table is kept to a fixed size, newest first, so a long-running desk cannot
grow the file without bound.
"""

from __future__ import annotations

import hashlib
import json
import logging
import pathlib
import sqlite3
import threading
import time
from contextlib import closing
from typing import Any

from scaledown.store import DEFAULT_DB, connect

logger = logging.getLogger(__name__)

DEFAULT_TTL_S = 24 * 3600
DEFAULT_MAX_ENTRIES = 2000


def key(model: str, payload: dict[str, Any], system: str | None = None) -> str:
    """The cache key of one question: the model, the payload, the system prompt.

    `default=str` keeps a caller's datetime or enum from raising on the way to
    a key; the payload was JSON-serialisable to be sent anyway.
    """
    blob = json.dumps(
        {"model": model, "payload": payload, "system": system},
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


class Cache:
    """A TTL- and size-bounded store of raw response bodies.

    Raw bodies rather than parsed values: parsing is deterministic on the
    body, and keeping the body means a hit answers the same way a miss does.
    """

    def __init__(
        self,
        path: pathlib.Path | str = DEFAULT_DB,
        *,
        ttl_s: int = DEFAULT_TTL_S,
        max_entries: int = DEFAULT_MAX_ENTRIES,
    ) -> None:
        self.path = pathlib.Path(path)
        self.ttl_s = max(0, int(ttl_s))
        self.max_entries = max(1, int(max_entries))
        self._write_lock = threading.Lock()
        self._ready = False
        self._warned = False

    def _warn(self, action: str, exc: Exception) -> None:
        if not self._warned:
            self._warned = True
            logger.warning("scaledown cache %s failed at %s: %s", action, self.path, exc)

    def _ensure(self) -> None:
        """Create the table once per process; SQLite's DDL is idempotent, so
        two processes starting at once is not a problem either."""
        if self._ready and self.path.exists():
            return
        with self._write_lock:
            if self._ready and self.path.exists():
                return
            with closing(connect(self.path)) as conn, conn:
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS cache ("
                    " key TEXT PRIMARY KEY,"
                    " model TEXT NOT NULL,"
                    " body TEXT NOT NULL,"
                    " created_at REAL NOT NULL,"
                    " expires_at REAL NOT NULL)"
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS cache_expiry ON cache (expires_at)"
                )
            self._ready = True

    def get(self, key: str, *, now: float | None = None) -> dict[str, Any] | None:
        """The cached body, or None when absent, expired, or unreadable. An
        expired row is removed on the way out, so a miss is also the cleanup."""
        try:
            self._ensure()
            at = time.time() if now is None else now
            with closing(connect(self.path)) as conn, conn:
                row = conn.execute(
                    "SELECT body, expires_at FROM cache WHERE key = ?", (key,)
                ).fetchone()
                if row is None:
                    return None
                body, expires_at = row
                if expires_at <= at:
                    conn.execute("DELETE FROM cache WHERE key = ?", (key,))
                    return None
        except (sqlite3.Error, OSError) as exc:
            self._warn("get", exc)
            return None
        try:
            parsed = json.loads(body)
        except ValueError:
            return None
        return parsed if isinstance(parsed, dict) else None

    def put(
        self,
        key: str,
        model: str,
        body: dict[str, Any],
        *,
        now: float | None = None,
    ) -> None:
        """Store one body, then drop expired rows and everything past the cap."""
        at = time.time() if now is None else now
        blob = json.dumps(body, default=str)
        try:
            self._ensure()
            with self._write_lock, closing(connect(self.path)) as conn, conn:
                conn.execute(
                    "INSERT OR REPLACE INTO cache (key, model, body, created_at, expires_at)"
                    " VALUES (?, ?, ?, ?, ?)",
                    (key, model, blob, at, at + self.ttl_s),
                )
                conn.execute("DELETE FROM cache WHERE expires_at <= ?", (at,))
                # Newest `max_entries` stay; LIMIT -1 means "no limit, just the offset".
                conn.execute(
                    "DELETE FROM cache WHERE key IN ("
                    " SELECT key FROM cache ORDER BY created_at DESC LIMIT -1 OFFSET ?)",
                    (self.max_entries,),
                )
        except (sqlite3.Error, OSError) as exc:
            self._warn("put", exc)

    def size(self) -> int:
        """Live entries. Zero when the file does not exist yet — a status read
        must not bring a database into being."""
        if not self.path.exists():
            return 0
        try:
            self._ensure()
            with closing(connect(self.path)) as conn:
                row = conn.execute(
                    "SELECT COUNT(*) FROM cache WHERE expires_at > ?", (time.time(),)
                ).fetchone()
                return int(row[0])
        except (sqlite3.Error, OSError):
            # A status page must not go down over its own scratch file.
            return 0
