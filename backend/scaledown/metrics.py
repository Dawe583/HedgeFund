"""The gateway's call log: one row per attempt, and the summary the API reads.

What a row keeps is what an operator can act on — which model, how long, did
it work, was it served from cache, when, and how many tokens it moved. It
deliberately keeps no payload, no prompt and no key: the log is read by a
dashboard, and a question about a portfolio is not the dashboard's business.

`error` is a short code (`http_500`, `transport`, `circuit_open`, …), never a
message: an exception string can carry a URL or a response body.

What the log cannot say on its own is whether a model is any good, so
`quality_by_model` reads the eval rows beside it — both files through a
`mode=ro` connection, because a report is not a writer.
"""

from __future__ import annotations

import datetime as dt
import logging
import math
import os
import pathlib
import sqlite3
import threading
import time
from contextlib import closing
from typing import Any

from scaledown.store import DEFAULT_DB, connect

log = logging.getLogger(__name__)
DEFAULT_MAX_ROWS = 5000


def _percentile(values: list[float], p: float) -> float | None:
    """Nearest-rank percentile — no interpolation, no numpy for six numbers."""
    if not values:
        return None
    ordered = sorted(values)
    rank = max(0, math.ceil(p / 100.0 * len(ordered)) - 1)
    return round(ordered[rank], 2)


def _stamp(at: float) -> str:
    return dt.datetime.fromtimestamp(at, dt.UTC).isoformat(timespec="seconds")


class Metrics:
    """A bounded, append-only record of calls, in the gateway's SQLite file."""

    def __init__(
        self,
        path: pathlib.Path | str = DEFAULT_DB,
        *,
        max_rows: int = DEFAULT_MAX_ROWS,
    ) -> None:
        self.path = pathlib.Path(path)
        self.max_rows = max(1, int(max_rows))
        self._write_lock = threading.Lock()
        self._ready = False
        self._warned = False

    def _ensure(self) -> None:
        if self._ready and self.path.exists():
            return
        with self._write_lock:
            if self._ready and self.path.exists():
                return
            with closing(connect(self.path)) as conn, conn:
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS calls ("
                    " id INTEGER PRIMARY KEY AUTOINCREMENT,"
                    " at REAL NOT NULL,"
                    " model TEXT NOT NULL,"
                    " latency_ms REAL NOT NULL,"
                    " ok INTEGER NOT NULL,"
                    " cache_hit INTEGER NOT NULL,"
                    " tokens INTEGER NOT NULL DEFAULT 0,"
                    " tokens_estimated INTEGER NOT NULL DEFAULT 0,"
                    " cost_usd REAL NOT NULL DEFAULT 0.0,"
                    " error TEXT)"
                )
                conn.execute("CREATE INDEX IF NOT EXISTS calls_at ON calls (at)")
            self._ready = True

    def record(
        self,
        *,
        model: str,
        latency_ms: float,
        ok: bool,
        cache_hit: bool,
        tokens: int = 0,
        tokens_estimated: bool = False,
        cost_usd: float = 0.0,
        error: str | None = None,
        at: float | None = None,
    ) -> None:
        """Append one call and keep the table to `max_rows`, newest first.

        Accounting must never be the reason a call fails, so a store that
        cannot be written is not raised: the call already happened, and a
        lost row costs less than a lost answer.
        """
        when = time.time() if at is None else at
        try:
            self._ensure()
            with self._write_lock, closing(connect(self.path)) as conn, conn:
                conn.execute(
                    "INSERT INTO calls"
                    " (at, model, latency_ms, ok, cache_hit, tokens,"
                    "  tokens_estimated, cost_usd, error)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        when,
                        model,
                        round(float(latency_ms), 2),
                        1 if ok else 0,
                        1 if cache_hit else 0,
                        max(0, int(tokens)),
                        1 if tokens_estimated else 0,
                        round(float(cost_usd), 6),
                        error,
                    ),
                )
                conn.execute(
                    "DELETE FROM calls WHERE id NOT IN ("
                    " SELECT id FROM calls ORDER BY id DESC LIMIT ?)",
                    (self.max_rows,),
                )
            self._warned = False
        except sqlite3.Error as exc:
            if not self._warned:
                self._warned = True
                log.warning("scaledown metrics write failed: %s", exc)

    def totals_since(self, since: float) -> dict[str, Any]:
        """Calls, tokens and estimated spend from `since` on — the budget's read."""
        if not self.path.exists():
            return {"calls": 0, "tokens": 0, "estimated_usd": 0.0}
        try:
            with closing(connect(self.path)) as conn:
                row = conn.execute(
                    "SELECT COUNT(*), COALESCE(SUM(tokens), 0),"
                    " COALESCE(SUM(cost_usd), 0.0) FROM calls WHERE at >= ?",
                    (since,),
                ).fetchone()
        except sqlite3.Error:
            return {"calls": 0, "tokens": 0, "estimated_usd": 0.0}
        return {
            "calls": int(row[0]),
            "tokens": int(row[1]),
            "estimated_usd": round(float(row[2]), 6),
        }

    def summary(self) -> dict[str, Any]:
        """Everything the metrics endpoint reports, over every row kept."""
        empty = {
            "calls": 0,
            "ok": 0,
            "errors": 0,
            "cache_hits": 0,
            "tokens": 0,
            "estimated_usd": 0.0,
            "latency_ms": {"p50": None, "p95": None, "avg": None},
            "per_model": [],
        }
        if not self.path.exists():
            return empty
        try:
            with closing(connect(self.path)) as conn:
                rows = conn.execute(
                    "SELECT model, latency_ms, ok, cache_hit, tokens,"
                    " tokens_estimated, cost_usd FROM calls"
                ).fetchall()
        except sqlite3.Error:
            return empty

        latencies: list[float] = []
        per_model: dict[str, dict[str, Any]] = {}
        totals = {"ok": 0, "errors": 0, "cache_hits": 0, "tokens": 0, "usd": 0.0}
        for model, latency_ms, ok, cache_hit, tokens, _estimated, cost_usd in rows:
            latencies.append(float(latency_ms))
            entry = per_model.setdefault(
                model,
                {
                    "model": model,
                    "calls": 0,
                    "errors": 0,
                    "cache_hits": 0,
                    "tokens": 0,
                    "estimated_usd": 0.0,
                    "_latencies": [],
                },
            )
            entry["calls"] += 1
            entry["tokens"] += int(tokens)
            entry["estimated_usd"] = round(entry["estimated_usd"] + float(cost_usd), 6)
            entry["_latencies"].append(float(latency_ms))
            totals["tokens"] += int(tokens)
            totals["usd"] += float(cost_usd)
            if cache_hit:
                entry["cache_hits"] += 1
                totals["cache_hits"] += 1
            if ok:
                totals["ok"] += 1
            else:
                entry["errors"] += 1
                totals["errors"] += 1

        breakdown = []
        for entry in sorted(per_model.values(), key=lambda item: item["model"]):
            values = entry.pop("_latencies")
            entry["latency_ms"] = {
                "p50": _percentile(values, 50),
                "p95": _percentile(values, 95),
            }
            breakdown.append(entry)

        return {
            "calls": len(rows),
            "ok": totals["ok"],
            "errors": totals["errors"],
            "cache_hits": totals["cache_hits"],
            "tokens": totals["tokens"],
            "estimated_usd": round(totals["usd"], 6),
            "latency_ms": {
                "p50": _percentile(latencies, 50),
                "p95": _percentile(latencies, 95),
                "avg": round(sum(latencies) / len(latencies), 2) if latencies else None,
            },
            "per_model": breakdown,
        }

    def recent(self, limit: int = 50) -> list[dict[str, Any]]:
        """The last `limit` calls, newest first, as the tasks endpoint shows them."""
        if not self.path.exists():
            return []
        try:
            with closing(connect(self.path)) as conn:
                rows = conn.execute(
                    "SELECT at, model, latency_ms, ok, cache_hit, tokens,"
                    " tokens_estimated, cost_usd, error FROM calls"
                    " ORDER BY id DESC LIMIT ?",
                    (max(1, int(limit)),),
                ).fetchall()
        except sqlite3.Error:
            return []
        return [
            {
                "at": _stamp(at),
                "model": model,
                "latency_ms": float(latency_ms),
                "ok": bool(ok),
                "cache_hit": bool(cache_hit),
                "tokens": int(tokens),
                "tokens_estimated": bool(tokens_estimated),
                "estimated_usd": float(cost_usd),
                "error": error,
            }
            for at, model, latency_ms, ok, cache_hit, tokens, tokens_estimated, cost_usd, error in rows
        ]


# --- Quality beside the cost --------------------------------------------------


def _ro_rows(path: pathlib.Path, sql: str) -> list[tuple] | None:
    """Rows from `path` through a connection that cannot write, or None.

    `mode=ro` is the guarantee and not a convention: SQLite itself refuses to
    create a missing file or change a row on this handle, so a report can never
    be the reason a store exists. A file without the table is None as well —
    an absent table is "not measured", which is a different answer from a zero.
    """
    if not path.is_file():
        return None
    try:
        connection = sqlite3.connect(
            f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=5.0
        )
    except sqlite3.Error:
        return None
    try:
        return connection.execute(sql).fetchall()
    except sqlite3.Error:
        return None
    finally:
        connection.close()


def _calls_db() -> pathlib.Path:
    """The file the call log is written to, named the way `gateway.from_env` names it."""
    return pathlib.Path(os.environ.get("SCALEDOWN_GATEWAY_DB") or DEFAULT_DB)


def quality_by_model(ops_db: pathlib.Path | str) -> dict[str, Any]:
    """Each model's calls, spend and latency beside its eval scores.

    The calls come from the gateway's log (`SCALEDOWN_GATEWAY_DB`, or
    `store.DEFAULT_DB`) and the scores from `ops_db` — the file the eval loop
    and the prompt lab write. Both are read `mode=ro`, and a table that is not
    there is None rather than a zero: this is a report, and a report that
    invents a score is worse than one that says it does not know.
    """
    ops = pathlib.Path(ops_db)
    calls: dict[str, dict[str, Any]] = {}
    latencies: dict[str, list[float]] = {}
    for model, latency_ms, ok, cache_hit, tokens, cost_usd in _ro_rows(
        _calls_db(),
        "SELECT model, latency_ms, ok, cache_hit, tokens, cost_usd FROM calls",
    ) or ():
        entry = calls.setdefault(
            model,
            {"calls": 0, "errors": 0, "cache_hits": 0, "tokens": 0, "estimated_usd": 0.0},
        )
        entry["calls"] += 1
        entry["errors"] += 0 if ok else 1
        entry["cache_hits"] += 1 if cache_hit else 0
        entry["tokens"] += int(tokens)
        entry["estimated_usd"] = round(entry["estimated_usd"] + float(cost_usd), 6)
        latencies.setdefault(model, []).append(float(latency_ms))

    scored: dict[str, dict[str, Any]] = {}
    for model, score, schema_ok, exact_ok in _ro_rows(
        ops, "SELECT model, score, schema_ok, exact_ok FROM evals"
    ) or ():
        entry = scored.setdefault(
            model, {"cases": 0, "schema_ok": 0, "exact_ok": 0, "_scores": []}
        )
        entry["cases"] += 1
        entry["schema_ok"] += 1 if schema_ok else 0
        entry["exact_ok"] += 1 if exact_ok else 0
        entry["_scores"].append(float(score))

    tried: dict[str, dict[str, Any]] = {}
    for models_run, score in _ro_rows(
        ops, "SELECT model, score FROM prompt_experiments"
    ) or ():
        # A prompt-lab run names every model it scored, joined ("summarize+
        # extract"), because one variant is scored over the whole golden set:
        # the run's score is a score for each model it asked.
        for model in (name for name in str(models_run or "").split("+") if name):
            entry = tried.setdefault(model, {"runs": 0, "_scores": []})
            entry["runs"] += 1
            entry["_scores"].append(float(score))

    models = []
    for model in sorted({*calls, *scored, *tried}):
        measured, quality, experiments = calls.get(model), scored.get(model), tried.get(model)
        models.append(
            {
                "model": model,
                "calls": measured["calls"] if measured else None,
                "errors": measured["errors"] if measured else None,
                "cache_hits": measured["cache_hits"] if measured else None,
                "tokens": measured["tokens"] if measured else None,
                "estimated_usd": measured["estimated_usd"] if measured else None,
                "latency_ms": {
                    "p50": _percentile(latencies.get(model, []), 50),
                    "p95": _percentile(latencies.get(model, []), 95),
                },
                "quality": (
                    {
                        "score": round(sum(quality["_scores"]) / quality["cases"], 4),
                        "cases": quality["cases"],
                        "schema_ok": quality["schema_ok"],
                        "exact_ok": quality["exact_ok"],
                    }
                    if quality
                    else None
                ),
                "experiments": (
                    {
                        "runs": experiments["runs"],
                        "score": round(sum(experiments["_scores"]) / experiments["runs"], 4),
                    }
                    if experiments
                    else None
                ),
            }
        )
    return {"models": models}
