"""The paper desk's daily digest, written by `summarize`. Never trades.

Once a run: read what the desk already recorded — recent candles and funding,
both paper engines' health, the notes the research and news loops append —
hand that to the summarizer, and keep the answer in
`backend/data/scaledown_ops.db` (table `digests`) and in
`docs/research/scaledown-digest.md`.

A day has one digest. A run whose gathered text is unchanged writes nothing
and appends nothing, so a loop that wakes every few hours does not fill the
notes file with the same paragraph; a run that sees new data replaces the
day's row and appends one section.

Without `SCALEDOWN_API_KEY` a run does nothing at all: no reader is called,
no file is created, and the loop keeps waiting. That is the rule every
ScaleDown path here follows — a key is what turns the paid call on.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import pathlib
import time
from collections.abc import Callable
from contextlib import closing

import scaledown_client
from scaledown.store import DATA_DIR, connect

try:  # POSIX only; every deploy target has it
    import fcntl
except ImportError:  # pragma: no cover — Windows dev boxes
    fcntl = None  # type: ignore[assignment]

ROOT = pathlib.Path(__file__).resolve().parent.parent
OPS_DB = DATA_DIR / "scaledown_ops.db"
NOTES = pathlib.Path(os.environ.get("SCALEDOWN_DIGEST_NOTES", ROOT.parent / "docs" / "research" / "scaledown-digest.md")).expanduser()
NOTES_SOURCES = (
    pathlib.Path(os.environ.get("SCALEDOWN_NOTES", ROOT.parent / "docs" / "research" / "scaledown-notes.md")).expanduser(),
    pathlib.Path(os.environ.get("SCALEDOWN_NEWS_NOTES", ROOT.parent / "docs" / "research" / "scaledown-news.md")).expanduser(),
)

PROMPT = (
    "Write a short daily digest for a paper crypto trading desk. Use only the "
    "sections given: keep their figures, dates and caveats, and say plainly "
    "when a section was unavailable. Five sentences at most. No advice, no "
    "profit promise, no trade idea."
)

FALLBACK_CHARS = 2000


def _stamp() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def _day() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")


def _research_notes(limit: int = 2000) -> str:
    """The tail of the notes the other loops append — the desk's own words
    about what it has been looking at."""
    tails = []
    for path in NOTES_SOURCES:
        try:
            text = path.read_text()[-limit:].strip()
        except OSError:
            continue
        if text:
            tails.append(f"{path.name}:\n{text}")
    return "\n\n".join(tails) or "no research notes yet"


def _readers() -> dict[str, Callable[[], str]]:
    """The desk's own readers, looked up at call time so a test can replace one.

    They are the existing research loop's readings, not a second copy of them:
    the digest should say what the desk says, in the desk's own numbers.
    """
    from trading import scaledown_research as desk

    return {
        "market": desk.market_snapshot,
        "funding": desk.funding_snapshot,
        "engine": desk.engine_health,
        "research": _research_notes,
    }


def gather() -> dict[str, str]:
    """Every section, with a failed read kept as its own line.

    A missing store is a sentence in the digest, never a crash: the digest's
    job is to report the desk, including the parts of it that are down.
    """
    sections: dict[str, str] = {}
    for name, read in _readers().items():
        try:
            sections[name] = str(read())
        except Exception as exc:  # noqa: BLE001 — a broken store is a section
            sections[name] = f"unavailable: {type(exc).__name__}: {exc}"
    return sections


def _source_text(sections: dict[str, str]) -> str:
    return "\n\n".join(f"## {name}\n{text}" for name, text in sections.items())


def _digest(sections: dict[str, str]) -> tuple[str, str]:
    """(text, model) — the summarizer's words, or the sections it never saw."""
    source = _source_text(sections)
    written = scaledown_client.summarize(PROMPT + "\n\n" + source)
    if written:
        return written.strip(), "summarize"
    return "model unavailable — sections only:\n\n" + source[:FALLBACK_CHARS], "sections"


def ensure(db: pathlib.Path | str) -> None:
    with closing(connect(db)) as conn, conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS digests ("
            " id INTEGER PRIMARY KEY,"
            " day TEXT NOT NULL UNIQUE,"
            " content TEXT NOT NULL,"
            " model TEXT NOT NULL,"
            " source_chars INTEGER NOT NULL,"
            " created_at TEXT NOT NULL,"
            " updated_at TEXT NOT NULL)"
        )


def save(
    content: str,
    model: str,
    source_chars: int,
    db: pathlib.Path | str | None = None,
) -> bool:
    """Keep the day's digest. True when the row was written or changed.

    One row a day is the idempotency: an unchanged run is a read and no
    write, and a changed run replaces the day rather than adding a second.
    """
    db = db or OPS_DB
    ensure(db)
    stamp = _stamp()
    with closing(connect(db)) as conn, conn:
        row = conn.execute(
            "SELECT content FROM digests WHERE day = ?", (_day(),)
        ).fetchone()
        if row is not None and row[0] == content:
            return False
        conn.execute(
            "INSERT INTO digests (day, content, model, source_chars, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(day) DO UPDATE SET"
            " content=excluded.content, model=excluded.model,"
            " source_chars=excluded.source_chars, updated_at=excluded.updated_at",
            (_day(), content, model, int(source_chars), stamp, stamp),
        )
        return True


def append_note(path: pathlib.Path | str, body: str) -> None:
    """Append one section to the notes file under a lock.

    The lock is a file beside the notes, so the two loops that append here
    (and a reader's editor) cannot interleave half a paragraph.
    """
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_name(path.name + ".lock").open("a+") as lock:
        if fcntl is not None:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        try:
            with path.open("a") as notes:
                notes.write(body)
        finally:
            if fcntl is not None:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def run_once(
    db: pathlib.Path | str | None = None,
    notes: pathlib.Path | str | None = None,
) -> dict:
    """One digest. A disabled desk answers without reading or writing."""
    if not scaledown_client.enabled():
        return {"status": "disabled"}

    sections = gather()
    content, model = _digest(sections)
    db = pathlib.Path(db or OPS_DB)
    notes = pathlib.Path(notes or NOTES)
    changed = save(content, model, len(_source_text(sections)), db)
    if changed:
        append_note(
            notes,
            f"\n## {_stamp()} — digest\n\n{content}\n",
        )
    return {
        "status": "written" if changed else "unchanged",
        "model": model,
        "chars": len(content),
        "db": str(db),
        "notes": str(notes),
    }


def main() -> None:
    parser = argparse.ArgumentParser(prog="trading.scaledown_digest")
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--interval", type=int, default=21600)
    args = parser.parse_args()
    while True:
        try:
            print(json.dumps(run_once()), flush=True)
        except Exception as exc:  # noqa: BLE001 — the loop must survive one bad read
            print(f"cycle failed: {type(exc).__name__}: {exc}", flush=True)
        if args.once:
            return
        time.sleep(max(60, args.interval))


if __name__ == "__main__":
    main()
