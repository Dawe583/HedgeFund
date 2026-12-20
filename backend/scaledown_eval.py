"""A small golden set for the three task models the desk leans on.

Each case is an input with an expected shape and, where the answer is a field
or a single word, an expected value. `summarize`, `extract` and `classify` are
run through `scaledown_client` — so the gateway's cache, budget and call log
see them like any other call — scored on schema and on the exact answer, and
kept in `backend/data/scaledown_ops.db` (table `evals`).

This is a smoke test, not a benchmark: four cases can say a model is broken
and cannot say it is good. The rows are replaced per day, so running it twice
does not grow the table.

Without `SCALEDOWN_API_KEY` no case is asked and nothing is written.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import pathlib
from contextlib import closing
from typing import Any

import scaledown_client
from scaledown.store import DATA_DIR, connect
from trading.scaledown_events import (
    EVENT_FIELDS,
    EVENT_SCHEMA,
    EVENT_SYSTEM,
    IMPACT_LABELS,
    impact_label,
)

OPS_DB = DATA_DIR / "scaledown_ops.db"

GOLDEN: tuple[dict, ...] = (
    {
        "id": "summarize-fed-hold",
        "model": "summarize",
        "input": (
            "The Federal Reserve held its policy rate at 4.25%-4.50% on "
            "Wednesday, as expected, and said inflation had eased but remained "
            "above its target."
        ),
        "must_contain": ("fed", "4.25"),
    },
    {
        "id": "extract-btc-etf-inflows",
        "model": "extract",
        "input": (
            "Spot bitcoin ETFs took in $1.2 billion of net inflows on Tuesday, "
            "the largest single day since they launched in January."
        ),
        "expect": {"kind": "flows"},
    },
    {
        "id": "classify-exchange-exploit",
        "model": "classify",
        "input": "A major exchange halted withdrawals after a $60m bridge exploit.",
        "expect_label": "high",
    },
    {
        "id": "classify-routine-blog",
        "model": "classify",
        "input": "An exchange published its monthly proof-of-reserves blog post.",
        "expect_label": "noise",
    },
)


def _stamp() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def _day() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")


def ask(case: dict) -> Any:
    """Run one case through the task model it names."""
    if case["model"] == "summarize":
        return scaledown_client.summarize(case["input"], max_tokens=200)
    if case["model"] == "extract":
        return scaledown_client.extract(
            case["input"], EVENT_SCHEMA, system=EVENT_SYSTEM
        )
    return scaledown_client.classify(case["input"], list(IMPACT_LABELS))


def score(case: dict, answer: Any) -> dict:
    """(schema_ok, exact_ok, score, detail) for one answer.

    Schema is "the answer has the shape the desk can use"; exact is "and it
    says what this case expects". A call that returned nothing fails both.
    """
    if answer is None:
        return {
            "schema_ok": False,
            "exact_ok": False,
            "score": 0.0,
            "detail": "no answer",
        }

    if case["model"] == "summarize":
        schema_ok = isinstance(answer, str) and bool(answer.strip())
        exact_ok = schema_ok and all(
            word.lower() in answer.lower() for word in case.get("must_contain", ())
        )
        detail = str(answer)[:200]
    elif case["model"] == "extract":
        events = answer.get("events") if isinstance(answer, dict) else None
        item = events[0] if isinstance(events, list) and events and isinstance(events[0], dict) else None
        schema_ok = item is not None and all(
            isinstance(item.get(field), str) and item[field].strip()
            for field in EVENT_FIELDS
        )
        exact_ok = schema_ok and all(
            str(item.get(field, "")).strip().lower() == expected.lower()
            for field, expected in case.get("expect", {}).items()
        )
        detail = json.dumps(answer, default=str)[:200]
    else:
        label = impact_label(answer)
        schema_ok = label is not None
        exact_ok = label == case.get("expect_label")
        detail = json.dumps(answer, default=str)[:200]

    return {
        "schema_ok": schema_ok,
        "exact_ok": exact_ok,
        "score": (float(schema_ok) + float(exact_ok)) / 2.0,
        "detail": detail,
    }


def ensure(db: pathlib.Path | str) -> None:
    with closing(connect(db)) as conn, conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS evals ("
            " id INTEGER PRIMARY KEY,"
            " day TEXT NOT NULL,"
            " model TEXT NOT NULL,"
            " case_id TEXT NOT NULL,"
            " schema_ok INTEGER NOT NULL,"
            " exact_ok INTEGER NOT NULL,"
            " score REAL NOT NULL,"
            " detail TEXT NOT NULL,"
            " created_at TEXT NOT NULL,"
            " UNIQUE(day, model, case_id))"
        )


def save(rows: list[dict], db: pathlib.Path | str | None = None) -> None:
    """Keep today's scores, replacing today's row for a case that ran again."""
    db = db or OPS_DB
    ensure(db)
    stamp = _stamp()
    with closing(connect(db)) as conn, conn:
        for row in rows:
            conn.execute(
                "INSERT OR REPLACE INTO evals"
                " (day, model, case_id, schema_ok, exact_ok, score, detail, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    _day(),
                    row["model"],
                    row["case_id"],
                    int(row["schema_ok"]),
                    int(row["exact_ok"]),
                    float(row["score"]),
                    row["detail"],
                    stamp,
                ),
            )


def run_once(db: pathlib.Path | str | None = None) -> dict:
    """Ask every case once, score it, keep it. A disabled desk asks nothing."""
    if not scaledown_client.enabled():
        return {"status": "disabled"}

    rows = []
    for case in GOLDEN:
        scored = score(case, ask(case))
        rows.append(
            {"case_id": case["id"], "model": case["model"], **scored}
        )
    save(rows, db)
    return {
        "status": "ok",
        "cases": len(rows),
        "schema": sum(1 for row in rows if row["schema_ok"]),
        "exact": sum(1 for row in rows if row["exact_ok"]),
        "rows": rows,
        "db": str(pathlib.Path(db or OPS_DB)),
    }


def main() -> None:
    parser = argparse.ArgumentParser(prog="scaledown_eval")
    parser.add_argument("--once", action="store_true", help="run once (the only mode)")
    parser.parse_args()
    print(json.dumps(run_once(), indent=2), flush=True)


if __name__ == "__main__":
    main()
