"""Two prompts over the same golden cases, scored the same way the eval loop
scores them.

The cases are `scaledown_eval.GOLDEN` — the four the eval loop already asks —
and the scorer is `scaledown_eval.score`, so a variant's number and `/eval`'s
number mean the same thing. What a variant may change is the PROMPT and
nothing else: the case travels whole, the expected answer stays what it was,
and a variant that scores worse is a worse prompt rather than an easier test.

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
from contextlib import closing
from typing import Any

import scaledown_eval
from scaledown import gateway
from scaledown.store import DATA_DIR, connect
from scaledown.tools import _rows
from trading.scaledown_events import EVENT_SCHEMA, IMPACT_LABELS

OPS_DB = DATA_DIR / "scaledown_ops.db"

DEFAULT_VARIANT = "baseline"
MAX_CASES = 20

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
    cases: int | None = None,
    db: pathlib.Path | str | None = None,
) -> dict:
    """Ask the golden cases once under `variant` and score them.

    One variant per request. An unconfigured desk asks nothing and writes
    nothing: the task models are what a key turns on.
    """
    variant = str(variant or DEFAULT_VARIANT).strip()
    if variant not in VARIANTS:
        raise ValueError(f"unknown variant: {variant}")
    chosen = list(golden()[: _count(cases)])
    model = "+".join(sorted({case["model"] for case in chosen}))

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
    "OPS_DB",
    "VARIANTS",
    "ask",
    "golden",
    "recent",
    "run",
    "save",
]
