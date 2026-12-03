"""Two briefs written from facts the desk already keeps, never from a guess.

`portfolio_brief` and `risk_brief` are the same shape: `scaledown.tools` reads
the records it already reads for `/ask` (the app's summary and allocation, the
desk's declared rails, killswitch and last firings), and `gateway.summarize`
writes a few sentences from that text and nothing else. The facts are
deterministic — the same records give the same string — so a brief that reads
differently is the model's doing and never a different number.

Every brief is kept in `backend/data/scaledown_ops.db` (table `briefs`) with
the text it stood on, so a reader can check every figure the sentence states.

No key, no call and no row: an unconfigured desk answers the facts with no
summary and no `at`, which is the honest reading rather than an error page. A
model that answers nothing leaves the facts as the summary — a reading, not an
invention. Nothing here writes a record, places an order or imports an order
path.
"""

from __future__ import annotations

import datetime as dt
import pathlib
from contextlib import closing

from scaledown import gateway
from scaledown.store import DATA_DIR, connect
from scaledown import tools as scaledown_tools

OPS_DB = DATA_DIR / "scaledown_ops.db"

# The kinds a brief may be asked for, and the read-only tool behind each. The
# names are `scaledown.tools`', not this module's: a brief is a reading of the
# same registry `/ask` answers from, so a tool that grows a fact grows here.
FACTS: dict[str, tuple[str, ...]] = {
    "portfolio": ("portfolio_summary", "allocation"),
    "risk": ("risk_status",),
}

MAX_SUMMARY = 1000
# A brief is read by a dashboard, and a polled GET writes one row per poll. The
# newest few hundred are the ones a reader looks at; the rest are a file that
# grows forever. Same rule as the call log's own bound.
MAX_ROWS = 500
# The tool's own ceiling. A brief reads the whole reading: clipping the facts
# is how a summary ends up describing a figure it was never shown.
EVIDENCE_LIMIT = scaledown_tools.MAX_EVIDENCE

PROMPT = (
    "Write a brief for a paper trading desk in at most four sentences, using "
    "only the facts below. Name a figure only when the facts give it, and say "
    "what the facts do not cover. No advice, no price prediction, no order.\n\n"
    "FACTS:\n"
)


def _stamp() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def facts(kind: str) -> str:
    """The compact, deterministic reading a brief of `kind` stands on."""
    lines = []
    for name in FACTS[kind]:
        reading = scaledown_tools.execute(name, {}, limit=EVIDENCE_LIMIT)
        lines.append(reading if reading else f"{name}: no reading")
    return "\n".join(lines)


def ensure(db: pathlib.Path | str) -> None:
    with closing(connect(db)) as conn, conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS briefs ("
            " id INTEGER PRIMARY KEY,"
            " created_at TEXT NOT NULL,"
            " kind TEXT NOT NULL,"
            " summary TEXT NOT NULL,"
            " evidence TEXT NOT NULL,"
            " model TEXT NOT NULL)"
        )


def save(brief: dict, model: str, db: pathlib.Path | str | None = None) -> None:
    """Keep one brief with the facts it stood on. Never deduplicated: a second
    brief is a second reading, and the gateway's cache makes it free."""
    db = db or OPS_DB
    ensure(db)
    with closing(connect(db)) as conn, conn:
        conn.execute(
            "INSERT INTO briefs (created_at, kind, summary, evidence, model)"
            " VALUES (?, ?, ?, ?, ?)",
            (brief["at"], brief["kind"], brief["summary"], brief["evidence"], model),
        )
        conn.execute(
            "DELETE FROM briefs WHERE id NOT IN ("
            " SELECT id FROM briefs ORDER BY id DESC LIMIT ?)",
            (MAX_ROWS,),
        )


def brief(kind: str, *, db: pathlib.Path | str | None = None) -> dict:
    """One brief: `{at, kind, summary, evidence}`.

    An unconfigured desk asks nothing and writes nothing, and still answers
    the facts — `summary` is None, which is the one field a model owns.
    """
    if kind not in FACTS:
        raise ValueError(f"unknown brief kind: {kind}")

    evidence = facts(kind)
    empty = {"at": None, "kind": kind, "summary": None, "evidence": evidence}
    if not gateway.enabled():
        return empty

    written = gateway.summarize(PROMPT + evidence)
    # A model that answers nothing leaves the facts whole: a reading, not an
    # invention, and the same text a reader can check the figures against.
    summary = written.strip()[:MAX_SUMMARY] if written else evidence
    result = {"at": _stamp(), "kind": kind, "summary": summary, "evidence": evidence}
    save(result, "summarize" if written else "evidence", db)
    return result


def portfolio_brief(*, db: pathlib.Path | str | None = None) -> dict:
    """Net worth, its parts and the allocation, as the app already computes them."""
    return brief("portfolio", db=db)


def risk_brief(*, db: pathlib.Path | str | None = None) -> dict:
    """The declared rails, the killswitch and the last rail firings."""
    return brief("risk", db=db)


__all__ = [
    "EVIDENCE_LIMIT",
    "FACTS",
    "MAX_ROWS",
    "OPS_DB",
    "PROMPT",
    "brief",
    "facts",
    "portfolio_brief",
    "risk_brief",
    "save",
]
