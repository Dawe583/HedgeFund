"""Two prompts over the same cases, scored the same way the eval loop scores
them.

The cases are `scaledown_eval.GOLDEN` by default — the four the eval loop
already asks — and the scorer is `scaledown_eval.score`, so a variant's number
and `/eval`'s number mean the same thing. What a variant may change is the
PROMPT and nothing else: the case travels whole, the expected answer stays what
it was, and a variant that scores worse is a worse prompt rather than an easier
test.

A caller may hand `run` a case set of its own instead, and `load_ops_cases`
builds one from the events the desk has already recorded: the same questions,
asked of the stories the desk actually kept, with the answers it recorded as
the expectations. Nothing there is labelled by this module.

`classify` takes labels, not a prompt, so its cases run identically under every
variant. That is said here rather than papered over: the comparison is real for
`summarize` and `extract`, and flat for the two classify cases by construction.

Each run is kept in `backend/data/scaledown_ops.db` (table
`prompt_experiments`) with every case's score, so a reader can see which case
moved. One request runs one variant: no sweep, no provider tuning, no `optimize`
endpoint — a model that tunes its own prompt is a different feature, and this
one is a measurement.
"""

from __future__ import annotations

import datetime as dt
import json
import pathlib
import sqlite3
from collections.abc import Sequence
from contextlib import closing
from typing import Any

import scaledown_eval
from scaledown import gateway
from scaledown.store import DATA_DIR, connect
from scaledown.tools import _rows
from trading.scaledown_events import EVENT_SCHEMA, IMPACT_LABELS, KINDS

OPS_DB = DATA_DIR / "scaledown_ops.db"

DEFAULT_VARIANT = "baseline"
MAX_CASES = 20
# How many recorded events `load_ops_cases` reads when no bound is given: the
# same dozen the news watch keeps per cycle (`scaledown_events.MAX_EVENTS`).
OPS_CASES = 12
# The task models a case may name. `ask` and `score` branch on this word, and
# an unknown one would fall through to `classify`, so it is checked here.
CASE_MODELS = ("classify", "extract", "summarize")

# A variant is the extra instruction a task model is given, per model. An empty
# entry means "ask it the way the eval loop asks it", which is what makes
# `baseline` the baseline.
VARIANTS: dict[str, dict[str, str]] = {
    "baseline": {},
    "terse": {
        "summarize": "Answer in one sentence and keep every figure exactly as written.",
        "extract": (
            "Fill every field from the text alone. Use flows when money moved "
            "into or out of a fund."
        ),
    },
}


def _stamp() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def golden() -> tuple[dict, ...]:
    """The golden cases, as the eval loop keeps them."""
    return scaledown_eval.GOLDEN


def _count(cases: int | None) -> int:
    """How many cases to ask: the whole set unless a smaller bound is given."""
    if cases is None:
        return len(golden())
    if isinstance(cases, bool) or not isinstance(cases, int):
        raise ValueError("cases must be a whole number")
    if not 1 <= cases <= MAX_CASES:
        raise ValueError(f"cases must be between 1 and {MAX_CASES}")
    return min(cases, len(golden()))


def _case_set(cases: int | Sequence[dict] | None) -> list[dict]:
    """The cases one run asks: the golden set, a bound on it, or a set given.

    A whole number is the bound the API sends and bounds the golden set exactly
    as it always did. A sequence is a set of its own, and is validated here, at
    the boundary where a case `ask` or `score` cannot read would otherwise
    become a `KeyError` halfway through a run somebody paid for.
    """
    if cases is None:
        return list(golden())
    if isinstance(cases, int):
        return list(golden()[: _count(cases)])
    if isinstance(cases, (str, bytes)) or not isinstance(cases, Sequence):
        raise ValueError("cases must be a whole number or a list of cases")
    chosen = list(cases)
    if len(chosen) > MAX_CASES:
        raise ValueError(f"cases must hold at most {MAX_CASES} cases")
    for case in chosen:
        if (
            not isinstance(case, dict)
            or not str(case.get("id") or "").strip()
            or not str(case.get("input") or "").strip()
            or case.get("model") not in CASE_MODELS
        ):
            raise ValueError(
                "every case needs an id, an input and a model: "
                + ", ".join(CASE_MODELS)
            )
    return chosen


def ask(case: dict, variant: str) -> Any:
    """Run one case through the task model it names, under `variant`."""
    prompts = VARIANTS[variant]
    if case["model"] == "summarize":
        prompt = prompts.get("summarize")
        text = f"{prompt}\n\n{case['input']}" if prompt else case["input"]
        return gateway.summarize(text, max_tokens=200)
    if case["model"] == "extract":
        return gateway.extract(case["input"], EVENT_SCHEMA, system=prompts.get("extract"))
    return gateway.classify(case["input"], list(IMPACT_LABELS))


def ensure(db: pathlib.Path | str) -> None:
    with closing(connect(db)) as conn, conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS prompt_experiments ("
            " id INTEGER PRIMARY KEY,"
            " created_at TEXT NOT NULL,"
            " variant TEXT NOT NULL,"
            " model TEXT NOT NULL,"
            " score REAL NOT NULL,"
            " cases INTEGER NOT NULL,"
            " schema_n INTEGER NOT NULL,"
            " exact_n INTEGER NOT NULL,"
            " detail TEXT NOT NULL)"
        )


def save(run: dict, db: pathlib.Path | str | None = None) -> None:
    db = db or OPS_DB
    ensure(db)
    with closing(connect(db)) as conn, conn:
        conn.execute(
            "INSERT INTO prompt_experiments"
            " (created_at, variant, model, score, cases, schema_n, exact_n, detail)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                run["at"],
                run["variant"],
                run["model"],
                run["score"],
                run["cases"],
                run["schema"],
                run["exact"],
                json.dumps(run["rows"]),
            ),
        )


def run(
    variant: str = DEFAULT_VARIANT,
    *,
    cases: int | Sequence[dict] | None = None,
    db: pathlib.Path | str | None = None,
) -> dict:
    """Ask the cases once under `variant` and score them.

    `cases` is the golden set unless a caller says otherwise: a whole number
    bounds it, a sequence replaces it. One variant per request. An unconfigured
    desk asks nothing and writes nothing: the task models are what a key turns
    on. A set with no cases in it is not a measurement either — it asks
    nothing, writes nothing and says so, rather than keeping a run scored 0.
    """
    variant = str(variant or DEFAULT_VARIANT).strip()
    if variant not in VARIANTS:
        raise ValueError(f"unknown variant: {variant}")
    chosen = _case_set(cases)
    model = "+".join(sorted({case["model"] for case in chosen}))

    if not chosen:
        return {
            "at": None,
            "variant": variant,
            "model": model,
            "score": None,
            "cases": 0,
            "schema": 0,
            "exact": 0,
            "rows": [],
            "status": "no_cases",
        }

    if not gateway.enabled():
        return {
            "at": None,
            "variant": variant,
            "model": model,
            "score": None,
            "cases": 0,
            "schema": 0,
            "exact": 0,
            "rows": [],
            "status": "disabled",
        }

    rows = []
    for case in chosen:
        scored = scaledown_eval.score(case, ask(case, variant))
        rows.append({"case_id": case["id"], "model": case["model"], **scored})

    result = {
        "at": _stamp(),
        "variant": variant,
        "model": model,
        "score": round(sum(row["score"] for row in rows) / len(rows), 4) if rows else 0.0,
        "cases": len(rows),
        "schema": sum(1 for row in rows if row["schema_ok"]),
        "exact": sum(1 for row in rows if row["exact_ok"]),
        "rows": rows,
        "status": "ok",
    }
    save(result, db)
    return result


def _ops_rows(
    db: pathlib.Path, sql: str, params: tuple = ()
) -> list[tuple] | None:
    """Rows from the ops file, or None when it cannot be read.

    Read-only by construction: `mode=ro` can neither create a missing file nor
    write a row. `as_uri` quotes the path, so a directory with a space or a `?`
    in it is the file asked for rather than a second, different one. A file
    without the table is None, not an exception — the lab is not the place to
    decide the desk's schema is wrong.
    """
    if not db.is_file():
        return None
    try:
        connection = sqlite3.connect(
            f"{db.resolve().as_uri()}?mode=ro", uri=True, timeout=5.0
        )
    except sqlite3.Error:
        return None
    try:
        return connection.execute(sql, params).fetchall()
    except sqlite3.Error:
        return None
    finally:
        connection.close()


def load_ops_cases(
    ops_db: pathlib.Path | str | None = None, limit: int = OPS_CASES
) -> list[dict]:
    """Eval cases from the events the desk has already recorded, newest first.

    One persisted `events` row is one `extract` case: the story as it was kept
    and the five fields recorded for it. `kind` becomes the case's expectation,
    because it is a closed vocabulary the desk filters on and re-deriving it is
    a real question. `symbol`, `title` and `summary` travel as recorded truth
    and not as exact expectations: many wordings are right, so matching them
    would measure a string rather than a prompt. `impact` is recorded and is
    deliberately NOT an `expect_label` — `classify_impact` writes it from the
    classifier's own answer, so scoring against it would call agreement with a
    past answer ground truth, and the two classify cases are flat under every
    variant anyway. A recorded word outside the vocabulary keeps the word and
    gets no expectation: no label is invented here.

    A missing file, or a file without the table, is no cases and not a database
    created by a read.
    """
    if isinstance(limit, bool) or not isinstance(limit, int):
        raise ValueError("limit must be a whole number")
    if not 1 <= limit <= MAX_CASES:
        raise ValueError(f"limit must be between 1 and {MAX_CASES}")
    rows = _ops_rows(
        pathlib.Path(ops_db or OPS_DB),
        "SELECT id, symbol, kind, impact, title, summary FROM events"
        " ORDER BY created_at DESC, id DESC LIMIT ?",
        (limit,),
    )
    cases: list[dict] = []
    for event_id, symbol, kind, impact, title, summary in rows or ():
        recorded = {
            "symbol": str(symbol or "").strip().upper(),
            "kind": str(kind or "").strip().lower(),
            "impact": str(impact or "").strip().lower(),
            "title": str(title or "").strip(),
            "summary": str(summary or "").strip(),
        }
        if not (recorded["title"] or recorded["summary"]):
            continue  # nothing was kept to ask about
        case = {
            "id": f"ops-event-{event_id}",
            "model": "extract",
            "input": ". ".join(
                part for part in (recorded["title"], recorded["summary"]) if part
            ),
            **recorded,
        }
        if recorded["kind"] in KINDS:
            case["expect"] = {"kind": recorded["kind"]}
        cases.append(case)
    return cases


def recent(limit: int = 20, db: pathlib.Path | str | None = None) -> dict:
    """The kept runs, newest first: `{"runs": [...], "latest": ...}`."""
    db = pathlib.Path(db or OPS_DB)
    # Polled before the first run: ask whether the table exists, so the answer
    # is quiet rather than a warning per request.
    if not _rows(
        db,
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='prompt_experiments'",
    ):
        return {"runs": [], "latest": None}
    rows = _rows(
        db,
        "SELECT created_at, variant, model, score, cases FROM prompt_experiments"
        " ORDER BY created_at DESC, id DESC LIMIT ?",
        (max(1, int(limit)),),
    )
    runs = [
        {"at": at, "variant": variant, "model": model, "score": float(score), "cases": int(cases)}
        for at, variant, model, score, cases in rows or []
    ]
    return {"runs": runs, "latest": runs[0] if runs else None}


__all__ = [
    "DEFAULT_VARIANT",
    "MAX_CASES",
    "OPS_CASES",
    "OPS_DB",
    "VARIANTS",
    "ask",
    "golden",
    "load_ops_cases",
    "recent",
    "run",
    "save",
]
