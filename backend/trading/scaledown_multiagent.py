"""One question, three steps: plan, read, criticise. Never trades.

`gateway.toolcall` chooses one tool from `scaledown.tools`' read-only registry,
`tools.execute` runs it, and `gateway.summarize` writes the critique from the
tool's own text. That is the whole loop — `MAX_STEPS` is three, because the
desk's questions are answered by one reading and a second paid call is a
second bill, not a second opinion.

The run is kept in `backend/data/scaledown_ops.db` (table `research_runs`) with
every step it took, so a reader can see what the answer stood on: the tool that
was chosen, the evidence it returned, and the sentence written from it. A
planner naming a tool that is not in the registry, arguments the schema
refuses, or a tool that cannot read are all no evidence — and no evidence is a
run that says so rather than an invented answer.

There is no order path here: the only thing a planner can reach is a reading,
`execute` refuses every other name, and this module imports none of the order
modules (`test_the_p2_modules_import_no_order_path` checks that on the source).
"""

from __future__ import annotations

import datetime as dt
import json
import pathlib
from contextlib import closing
from typing import Any

from scaledown import gateway
from scaledown.store import DATA_DIR, connect
from scaledown.tools import _clip, _rows
from scaledown import tools as scaledown_tools

OPS_DB = DATA_DIR / "scaledown_ops.db"
MAX_STEPS = 3
QUESTION_MAX = 2000
DEFAULT_LIMIT = scaledown_tools.EVIDENCE_LIMIT
MAX_SUMMARY = 1000
STEP_DETAIL = 1200

PLANNER_SYSTEM = (
    "Choose exactly one tool that reads what this question is about. The "
    "tools are read-only: none of them places an order or changes a record. "
    "When no tool fits, choose the closest one rather than answering yourself."
)

CRITIC_PROMPT = (
    "Critique this reading for a paper trading desk in at most three "
    "sentences: what it shows, what it leaves out, and what the evidence "
    "would have to contain to settle the question. Use only the evidence "
    "below; name a figure only when it is there. No advice, no price "
    "prediction, no order.\n\nEVIDENCE:\n"
)


def _stamp() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def _step(name: str, detail: Any) -> dict:
    return {"step": name, "detail": _clip(str(detail or ""), STEP_DETAIL)}


def ensure(db: pathlib.Path | str) -> None:
    with closing(connect(db)) as conn, conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS research_runs ("
            " id INTEGER PRIMARY KEY,"
            " created_at TEXT NOT NULL,"
            " question TEXT NOT NULL,"
            " status TEXT NOT NULL,"
            " steps TEXT NOT NULL,"
            " summary TEXT,"
            " model TEXT NOT NULL)"
        )


def save(run: dict, model: str, db: pathlib.Path | str | None = None) -> None:
    """Keep one run and the trail it took.

    Runs are not deduplicated: two runs of one question are two runs, and the
    second one is free anyway — the gateway answers it from its cache.
    """
    db = db or OPS_DB
    ensure(db)
    with closing(connect(db)) as conn, conn:
        conn.execute(
            "INSERT INTO research_runs"
            " (created_at, question, status, steps, summary, model)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (
                run["at"],
                run["question"],
                run["status"],
                json.dumps(run["steps"]),
                run["summary"],
                model,
            ),
        )


def _finish(
    question: str,
    status: str,
    steps: list[dict],
    summary: str | None,
    model: str,
    db: pathlib.Path | str | None,
) -> dict:
    """The run's answer, kept when there is a run worth keeping."""
    run = {
        "at": _stamp(),
        "question": question,
        "status": status,
        "steps": steps[:MAX_STEPS],
        "summary": summary,
    }
    save(run, model, db)
    return run


def run(
    question: str,
    *,
    db: pathlib.Path | str | None = None,
    limit: int = DEFAULT_LIMIT,
) -> dict:
    """One question through plan, read and critique.

    An unconfigured desk answers `disabled` and writes nothing: the two model
    calls are what a key turns on. A blank question is refused before either.
    """
    question = str(question or "").strip()[:QUESTION_MAX]
    if not question:
        return {
            "at": None,
            "question": "",
            "status": "no_question",
            "steps": [],
            "summary": None,
        }
    if not gateway.enabled():
        return {
            "at": None,
            "question": question,
            "status": "disabled",
            "steps": [],
            "summary": None,
        }

    steps: list[dict] = []
    choice = gateway.toolcall(
        [{"role": "user", "content": question}],
        scaledown_tools.definitions(),
        system=PLANNER_SYSTEM,
    )
    function = choice.get("function") if isinstance(choice, dict) else None
    function = function if isinstance(function, dict) else {}
    name = function.get("name")
    steps.append(_step("plan", f"{name} {function.get('arguments') or '{}'}"))
    if not isinstance(name, str) or name not in scaledown_tools.REGISTRY:
        return _finish(question, "no_plan", steps, None, "no_tool", db)

    evidence = scaledown_tools.execute(name, function.get("arguments"), limit=limit)
    steps.append(_step("read", evidence or f"{name}: no reading"))
    if evidence is None:
        return _finish(question, "no_evidence", steps, None, "no_evidence", db)

    written = gateway.summarize(CRITIC_PROMPT + evidence)
    summary = (written or evidence).strip()[:MAX_SUMMARY]
    steps.append(_step("critique", summary))
    return _finish(question, "ok", steps, summary, "summarize" if written else "evidence", db)


def _steps(raw: Any) -> list[dict]:
    """A stored trail, or none when the row's JSON is unreadable."""
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return []
    if not isinstance(parsed, list):
        return []
    return [step for step in parsed if isinstance(step, dict)]


def recent(limit: int = 20, db: pathlib.Path | str | None = None) -> dict:
    """The kept runs, newest first: `{"runs": [...], "latest": ...}`."""
    db = pathlib.Path(db or OPS_DB)
    # Polled before the first run: ask whether the table exists, so the answer
    # is quiet rather than a warning per request.
    if not _rows(
        db, "SELECT 1 FROM sqlite_master WHERE type='table' AND name='research_runs'"
    ):
        return {"runs": [], "latest": None}
    rows = _rows(
        db,
        "SELECT created_at, question, status, steps, summary FROM research_runs"
        " ORDER BY created_at DESC, id DESC LIMIT ?",
        (max(1, int(limit)),),
    )
    runs = [
        {
            "at": at,
            "question": question,
            "status": status,
            "steps": _steps(steps),
            "summary": summary,
        }
        for at, question, status, steps, summary in rows or []
    ]
    return {"runs": runs, "latest": runs[0] if runs else None}


__all__ = [
    "CRITIC_PROMPT",
    "MAX_STEPS",
    "OPS_DB",
    "PLANNER_SYSTEM",
    "recent",
    "run",
    "save",
]
