"""The desk's own documents, searchable without embeddings.

The corpus is the markdown the desk writes and reads — `docs/research/`,
`docs/design/` and the notes the ScaleDown loops append — a few dozen files,
which is far too few to justify an embedding service and far too many to
re-read on every question. SQLite's FTS5 is already in the interpreter, answers
"which note mentions funding" in one query, and returns the sentence that
matched: a snippet, not a vector.

The index is derived state. `backend/data/scaledown_memory.db` can be deleted
at any time and the next search rebuilds it. Incremental by path and mtime: a
file whose stamp and size are unchanged is not read again, a file that changed
replaces its own rows, and a file that is gone takes its rows with it. A
missing docs directory is an empty index and no file created by a read — a
checkout without research notes still serves a working memory endpoint.
"""

from __future__ import annotations

import pathlib
import re
import sqlite3
from contextlib import closing

from scaledown.store import DATA_DIR, connect

# `backend/scaledown/memory.py` -> the repository root, the same `ROOT` the
# routers and the P1 loops resolve, so a path on the wire is repo-relative.
ROOT = pathlib.Path(__file__).resolve().parents[2]
DB = DATA_DIR / "scaledown_memory.db"
SOURCES = (ROOT / "docs" / "research", ROOT / "docs" / "design")
# The notes the ScaleDown loops append. They live inside `docs/research` today
# and are named here anyway: they are the desk's own record of what it looked
# at, and a loop that moves them must not silently drop them from search.
NOTES = (
    ROOT / "docs" / "research" / "scaledown-notes.md",
    ROOT / "docs" / "research" / "scaledown-news.md",
    ROOT / "docs" / "research" / "scaledown-digest.md",
)

DEFAULT_LIMIT = 10
MAX_LIMIT = 50
MAX_QUERY = 200
# A document longer than this is indexed by its first part only. `shortcut:
# whole documents up to 200k characters; upgrade when a note outgrows a
# search result, which a snippet cannot show anyway`.
MAX_CHARS = 200_000
SNIPPET_TOKENS = 12

_TITLE = re.compile(r"^#\s+(.+)$", re.MULTILINE)
# A word, in any script, and nothing else: the query is rebuilt from these, so
# what a caller types can never reach FTS5 as syntax (a stray quote or `OR`
# would otherwise be a query error, and a query error would read as "no
# results" for a question the index could answer).
_WORD = re.compile(r"[^\W_]+", re.UNICODE)


def _files() -> list[pathlib.Path]:
    """Every document to index, deduplicated by path."""
    seen: set[pathlib.Path] = set()
    found: list[pathlib.Path] = []
    for directory in SOURCES:
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob("*.md")):
            if path.is_file() and path not in seen:
                seen.add(path)
                found.append(path)
    for path in NOTES:
        if path.is_file() and path not in seen:
            seen.add(path)
            found.append(path)
    return found


def _key(path: pathlib.Path) -> str:
    """The path as the wire carries it: repo-relative, else the file's own."""
    try:
        return path.resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return str(path)


def _title(text: str, path: pathlib.Path) -> str:
    """The document's first level-1 heading, or its name in words."""
    heading = _TITLE.search(text)
    if heading:
        return heading.group(1).strip()[:200]
    return path.stem.replace("-", " ").replace("_", " ")[:200]


def _schema(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS documents ("
        " path TEXT PRIMARY KEY,"
        " title TEXT NOT NULL,"
        " mtime REAL NOT NULL,"
        " size INTEGER NOT NULL)"
    )
    conn.execute(
        "CREATE VIRTUAL TABLE IF NOT EXISTS docs_fts"
        " USING fts5(path UNINDEXED, title, body)"
    )


def index(db: pathlib.Path | str | None = None) -> dict:
    """Bring the index up to date. `{"indexed", "unchanged", "removed", "db"}`.

    A file is read again only when its mtime or size moved, which is what makes
    a search cheap enough to run on every request: on a warm index this is one
    `stat` per document and no reads.
    """
    db = pathlib.Path(db or DB)
    files = _files()
    if not files and not db.exists():
        return {"indexed": 0, "unchanged": 0, "removed": 0, "db": str(db)}

    indexed = 0
    present: set[str] = set()
    with closing(connect(db)) as conn, conn:
        _schema(conn)
        known = {
            row[0]: (row[1], row[2])
            for row in conn.execute("SELECT path, mtime, size FROM documents")
        }
        for path in files:
            try:
                stat = path.stat()
            except OSError:
                continue
            key = _key(path)
            present.add(key)
            if known.get(key) == (stat.st_mtime, stat.st_size):
                continue
            text = path.read_text(encoding="utf-8", errors="replace")[:MAX_CHARS]
            title = _title(text, path)
            conn.execute("DELETE FROM docs_fts WHERE path = ?", (key,))
            conn.execute(
                "INSERT INTO docs_fts (path, title, body) VALUES (?, ?, ?)",
                (key, title, text),
            )
            conn.execute(
                "INSERT INTO documents (path, title, mtime, size) VALUES (?, ?, ?, ?)"
                " ON CONFLICT(path) DO UPDATE SET"
                " title=excluded.title, mtime=excluded.mtime, size=excluded.size",
                (key, title, stat.st_mtime, stat.st_size),
            )
            indexed += 1
        removed = [key for key in known if key not in present]
        for key in removed:
            conn.execute("DELETE FROM docs_fts WHERE path = ?", (key,))
            conn.execute("DELETE FROM documents WHERE path = ?", (key,))

    return {
        "indexed": indexed,
        "unchanged": len(present) - indexed,
        "removed": len(removed),
        "db": str(db),
    }


def _match(query: str) -> str | None:
    """The query as FTS5 sees it: quoted words joined by AND, or None.

    Words, never syntax. Ten of them at most — a phrase long enough to be a
    paragraph is a document, not a search.
    """
    words = _WORD.findall(query or "")[:10]
    return " AND ".join(f'"{word}"' for word in words) if words else None


def search(
    query: str, limit: int = DEFAULT_LIMIT, db: pathlib.Path | str | None = None
) -> list[dict]:
    """Documents matching `query`, best first: `{path, title, score, snippet}`.

    The index is brought up to date first, so a fresh checkout answers on the
    first request without a separate indexing run. `score` is FTS5's bm25
    negated — a bigger number is a better match, and the absolute value is not
    a probability.
    """
    if not isinstance(query, str):
        return []
    # The first 200 characters are the query: a phrase longer than that is a
    # document, and the ten-word bound below cuts it anyway.
    match = _match(query[:MAX_QUERY])
    if match is None:
        return []
    limit = max(1, min(int(limit), MAX_LIMIT))
    db = pathlib.Path(db or DB)
    index(db)
    if not db.exists():
        return []
    with closing(connect(db)) as conn:
        try:
            rows = conn.execute(
                "SELECT path, title, bm25(docs_fts) AS rank,"
                " snippet(docs_fts, 2, '', '', '…', ?) AS snippet"
                " FROM docs_fts WHERE docs_fts MATCH ? ORDER BY rank LIMIT ?",
                (SNIPPET_TOKENS, match, limit),
            ).fetchall()
        except sqlite3.Error:
            return []
    return [
        {
            "path": path,
            "title": title,
            "score": round(-float(rank), 6),
            "snippet": " ".join(str(snippet).split()),
        }
        for path, title, rank, snippet in rows
    ]


__all__ = [
    "DB",
    "DEFAULT_LIMIT",
    "MAX_LIMIT",
    "NOTES",
    "ROOT",
    "SOURCES",
    "index",
    "search",
]
