"""ScaleDown's read-only view: what the desk's research loop has written.

`trading/scaledown_research.py` appends one section per cycle to
`docs/research/scaledown-notes.md`, and the section heading is the only
structure the file has:

    ## 2026-12-02 22:02 UTC — family_verdicts

    <the summarizer's note>

So that heading is what this router parses it into: a stamp, the tool that
produced the note, and the note's text. Read-only on purpose — the loop owns
the file, and a second writer would interleave sections on a LAN. Nothing here
reads the environment or reports a path: a note is the only thing that leaves.
"""

from __future__ import annotations

import pathlib
import re

from fastapi import APIRouter
from pydantic import BaseModel

router = APIRouter(prefix="/api/scaledown", tags=["scaledown"])

# `backend/app/routers/scaledown.py` -> the repository root, which is the
# `ROOT.parent` the research loop writes under.
NOTES = pathlib.Path(__file__).resolve().parents[3] / "docs" / "research" / "scaledown-notes.md"

# The heading `scaledown_research.run_once` writes, exactly: the em dash is
# the one in that f-string. A hyphen is accepted too, because a note typed by
# hand is still a note.
_HEADING = re.compile(r"^##\s+(?P<stamp>.+?)\s+[—–-]\s+(?P<tool>\S+)\s*$")


def read_notes() -> dict:
    """The notes file as `{"notes": [...], "updated_at": ...}`.

    A missing file is an empty desk rather than an error: the loop has not run
    yet. A file this process cannot read or decode reads the same way — the
    dashboard should not go down over a diary entry, and the reason would name
    the file's path if it reached the wire.
    """
    try:
        text = NOTES.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return {"notes": [], "updated_at": None}

    notes: list[dict] = []
    current: dict | None = None
    body: list[str] = []

    def flush() -> None:
        if current is not None:
            notes.append({**current, "text": "\n".join(body).strip()})
            body.clear()

    for line in text.splitlines():
        # Level 2 only: `###` inside a note belongs to the note, and any level
        # 2 heading ends the section before it, parseable or not, so a
        # hand-written heading cannot swallow the note underneath it.
        if line.startswith("## "):
            flush()
            heading = _HEADING.match(line)
            current = (
                {"stamp": heading["stamp"], "tool": heading["tool"]}
                if heading
                # A heading the loop did not write keeps its own words as the
                # stamp and no tool, rather than losing the note below it.
                else {"stamp": line[3:].strip(), "tool": ""}
            )
            continue
        if current is not None:
            body.append(line)
    flush()

    # The loop appends, so the last section is the newest one. A file mtime
    # would answer "when was this checked out", not "when was this written".
    return {"notes": notes, "updated_at": notes[-1]["stamp"] if notes else None}


@router.get("/research")
def research() -> dict:
    """The research loop's notes, oldest first. Read-only, no side effects."""
    return read_notes()


class CardFieldsRequest(BaseModel):
    text: str


@router.post("/card-fields")
def card_fields(request: CardFieldsRequest) -> dict:
    """A validated proposal for a confirm card. Reads only; writes nothing."""
    from app import scaledown_chat

    return {"fields": scaledown_chat.card_fields(request.text)}
