"""ScaleDown's own surface: what the gateway is configured to do, what it has
been asked, and what it cost.

Read-only. The calls leave from `scaledown.gateway`; these endpoints report the
gateway's records and never a prompt, a key or a file path. Every one of them
answers while ScaleDown is disabled — an unconfigured desk reports zeros, not
an error page — because the frontend asks whether the feature is on before it
asks anything else.

`/research` is the older contract, kept as it was: the research loop appends
one section per cycle to `docs/research/scaledown-notes.md`, and this router
parses that file. Read-only on purpose — the loop owns the file, and a second
writer would interleave sections on a LAN.

`/card-fields` is the one route that may reach a task model: it forwards to
`app.scaledown_chat`, which validates the answer whole and writes nothing. It
answers `{"fields": null}` whenever the key is absent or the answer is not a
valid card, so a caller never has to tell "off" from "refused".
"""

from __future__ import annotations

import os
import pathlib
import re

from fastapi import APIRouter, Query
from pydantic import BaseModel

from scaledown import gateway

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


@router.get("/status")
def status() -> dict:
    """Whether ScaleDown is configured, and the rails around it.

    `toolcall` and `forecast` are the two switches the dashboard's research
    panel names. They are the process's reading of its environment, not a
    measurement, and they stay here so there is one status route rather than a
    router's and an app's.
    """
    live = gateway.default()
    return {
        "enabled": live.enabled,
        "toolcall": os.environ.get("SCALEDOWN_TOOLCALL") == "1",
        "forecast": os.environ.get("SCALEDOWN_FORECAST") == "1",
        "models": list(gateway.MODELS),
        "cache": {
            "entries": live.cache.size(),
            "ttl_s": live.cache.ttl_s,
            "max_entries": live.cache.max_entries,
        },
        "rate_limit": live.limiter.stats(),
        "circuit": live.breaker.state(),
        "budget": live.budget.summary(),
    }


@router.get("/metrics")
def metrics() -> dict:
    """Calls, errors, cache hits, latency and spend, overall and per model."""
    live = gateway.default()
    return {**live.metrics.summary(), "budget": live.budget.summary()}


@router.get("/tasks")
def tasks(limit: int = Query(50, ge=1, le=500)) -> dict:
    """The most recent calls, newest first. No prompts, no payloads, no keys."""
    return {"tasks": gateway.default().metrics.recent(limit=limit)}


class CardFieldsRequest(BaseModel):
    text: str


@router.post("/card-fields")
def card_fields(request: CardFieldsRequest) -> dict:
    """A validated proposal for a confirm card. Reads only; writes nothing."""
    from app import scaledown_chat

    return {"fields": scaledown_chat.card_fields(request.text)}
