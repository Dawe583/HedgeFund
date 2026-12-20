"""Severity for the events P1 recorded, triaged once and kept as alerts.

The `events` table in `backend/data/scaledown_ops.db` is read through a
read-only connection, each new event is triaged by `gateway.classify` onto the
desk's own four-word scale, and the verdict lands in the same file's `alerts`
table. The event's own row id is the dedupe: a loop that wakes every few
minutes triages each event once, costs one paid call, and writes one row.

A classifier that answers nothing does not lose the alert. `fallback` reads the
event's own kind and words, so an unconfigured desk still has a feed — and it
never answers `noise`, which is a claim about a story's worth that only the
classifier is asked to make. `source` records which of the two decided, so a
reader can tell a model's verdict from a rule's.

A row the rules wrote is a placeholder, not a verdict: a later run asks the
classifier once more and replaces the row in place when a label arrives, while
a row a classifier wrote is never asked about again. So a desk that gains a key
mid-life does not keep a word list's severity forever, and a classified event
still costs one call in total.

Nothing here writes to the events table, imports an order path or places a
trade; the only rows this module creates are its own.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import logging
import pathlib
import time
from contextlib import closing
from typing import Any

from scaledown import gateway
from scaledown.store import DATA_DIR, connect
from scaledown.tools import _rows
from trading.scaledown_events import IMPACT_LABELS, impact_label

logger = logging.getLogger(__name__)

OPS_DB = DATA_DIR / "scaledown_ops.db"
BATCH = 20
MAX_TITLE = 300
MAX_SUMMARY = 1000

# The rules' vocabulary. Deliberately short and literal: a word here is one a
# headline uses when the thing it names happened, not a theme.
HIGH_WORDS = (
    "hack",
    "exploit",
    "ban",
    "halt",
    "liquidat",
    "bankrupt",
    "insolven",
    "default",
    "indict",
    "lawsuit",
    "sues",
    "outage",
    "stolen",
    "drained",
)
MEDIUM_WORDS = (
    "listing",
    "delist",
    "launch",
    "partner",
    "upgrade",
    "court",
    "fine",
    "settle",
    "approval",
    "etf",
    "funding",
    "flow",
)
MEDIUM_KINDS = ("regulation", "macro", "flows", "listing", "earnings")


def _stamp() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def _text(value: Any, limit: int) -> str:
    return str(value or "").strip()[:limit]


def _events(limit: int, db: pathlib.Path | str | None = None, *, untriaged_only: bool = False) -> list[dict]:
    """The most recent P1 events, newest first, read and never written.

    A missing file, or a file whose `events` table the loop has not created
    yet, is no events — the same reading `app/routers/scaledown.py` gives it.

    `untriaged_only` means "no alert yet, or one the rules wrote": a rule's row
    is a placeholder a classifier may still replace. The never-triaged events
    come first, so a batch of re-reads can never fill the batch in front of an
    event nobody has looked at.
    """
    path = pathlib.Path(db or OPS_DB)
    where = ""
    order = "created_at DESC, id DESC"
    if untriaged_only and _rows(path, "SELECT 1 FROM sqlite_master WHERE type='table' AND name='alerts'"):
        where = " WHERE id NOT IN (SELECT event_id FROM alerts WHERE source <> 'rule')"
        order = "(id IN (SELECT event_id FROM alerts)) ASC, " + order
    rows = _rows(
        path,
        "SELECT id, created_at, kind, symbol, impact, title, summary FROM events"
        f"{where} ORDER BY {order} LIMIT ?",
        (max(1, int(limit)),),
    )
    if not rows:
        return []
    return [
        {
            "id": event_id,
            "created_at": _text(created_at, 40),
            "kind": _text(kind, 32),
            "symbol": _text(symbol, 32).upper(),
            "impact": _text(impact, 16).lower(),
            "title": _text(title, MAX_TITLE),
            "summary": _text(summary, MAX_SUMMARY),
        }
        for event_id, created_at, kind, symbol, impact, title, summary in rows
    ]


def fallback(event: dict) -> str:
    """The severity the event's own words name, with no model involved.

    Never `noise`: an event recorded by the P1 loop is a story somebody judged
    worth keeping, and calling it worthless is the classifier's call to make.
    """
    text = f"{event.get('title') or ''} {event.get('summary') or ''}".lower()
    kind = str(event.get("kind") or "").lower()
    if kind == "hack" or any(word in text for word in HIGH_WORDS):
        return "high"
    if any(word in text for word in MEDIUM_WORDS) or kind in MEDIUM_KINDS:
        return "medium"
    return "low"


def triage(event: dict) -> tuple[str, str]:
    """(severity, source) — the classifier's word, or the rules' when it has none.

    `source` is `classify` or `rule`, and it travels with the row: a feed that
    cannot say whether a human-scale judgement came from a model or from a
    word list is a feed a reader cannot calibrate.
    """
    text = f"{event.get('title') or ''}. {event.get('summary') or ''}".strip(". ")
    label = impact_label(gateway.classify(text, list(IMPACT_LABELS))) if text else None
    if label:
        return label, "classify"
    return fallback(event), "rule"


def ensure(db: pathlib.Path | str) -> None:
    with closing(connect(db)) as conn, conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS alerts ("
            " id INTEGER PRIMARY KEY,"
            " event_id INTEGER NOT NULL UNIQUE,"
            " created_at TEXT NOT NULL,"
            " severity TEXT NOT NULL,"
            " source TEXT NOT NULL,"
            " kind TEXT NOT NULL,"
            " symbol TEXT NOT NULL,"
            " title TEXT NOT NULL,"
            " summary TEXT NOT NULL,"
            " triaged_at TEXT NOT NULL)"
        )


def _seen(db: pathlib.Path) -> set[int]:
    rows = _rows(db, "SELECT event_id FROM alerts")
    return {int(row[0]) for row in rows} if rows else set()


def _keep(conn, event: dict, severity: str, source: str) -> bool:
    """One alert through an open connection. False when it was already there."""
    return (
        conn.execute(
            "INSERT OR IGNORE INTO alerts"
            " (event_id, created_at, severity, source, kind, symbol, title,"
            " summary, triaged_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                int(event["id"]),
                event["created_at"],
                severity,
                source,
                event["kind"],
                event["symbol"],
                event["title"],
                event["summary"],
                _stamp(),
            ),
        ).rowcount
        > 0
    )


def save(event: dict, severity: str, source: str, db: pathlib.Path | str | None = None) -> bool:
    """Keep one alert. False when that event was already triaged."""
    db = db or OPS_DB
    ensure(db)
    with closing(connect(db)) as conn, conn:
        return _keep(conn, event, severity, source)


def run_once(batch: int = BATCH, db: pathlib.Path | str | None = None) -> dict:
    """Triage the events that have no alert yet, and re-read the rules' rows.

    A rule's row is replaced in place when the classifier now answers; when it
    still answers nothing the row is left exactly as it was.
    """
    db = pathlib.Path(db or OPS_DB)
    events = _events(batch, db, untriaged_only=True)
    if not events:
        if _rows(db, "SELECT 1 FROM events LIMIT 1"):
            return {"status": "unchanged", "events": 0, "new": 0, "db": str(db)}
        return {"status": "no_events", "db": str(db)}

    # The events came out of this file, so creating the alerts table adds a
    # table to a database that already exists rather than a file to a checkout.
    ensure(db)
    new = 0
    retriaged = 0
    with closing(connect(db)) as conn, conn:
        ruled = {
            int(row[0])
            for row in conn.execute("SELECT event_id FROM alerts WHERE source = 'rule'")
        }
        for event in events:
            severity, source = triage(event)
            if int(event["id"]) in ruled:
                if source == "classify":
                    conn.execute(
                        "UPDATE alerts SET severity = ?, source = ?, triaged_at = ?"
                        " WHERE event_id = ?",
                        (severity, source, _stamp(), int(event["id"])),
                    )
                    retriaged += 1
                continue
            new += _keep(conn, event, severity, source)
    return {
        "status": "written" if new or retriaged else "unchanged",
        "events": len(events),
        "new": new,
        "retriaged": retriaged,
        "db": str(db),
    }


def recent(limit: int = 20, db: pathlib.Path | str | None = None) -> list[dict]:
    """The triaged alerts, newest event first, in the API's shape."""
    db = pathlib.Path(db or OPS_DB)
    # A dashboard polls this before the loop's first run. Asking whether the
    # table exists keeps that answer quiet: `_rows` warns about a query it
    # could not run, which is right for a store that should have the table.
    if not _rows(db, "SELECT 1 FROM sqlite_master WHERE type='table' AND name='alerts'"):
        return []
    rows = _rows(
        db,
        "SELECT created_at, severity, kind, symbol, title, summary FROM alerts"
        " ORDER BY created_at DESC, id DESC LIMIT ?",
        (max(1, int(limit)),),
    )
    if not rows:
        return []
    return [
        {
            "at": at,
            "severity": severity,
            "kind": kind,
            "symbol": symbol,
            "title": title,
            "summary": summary,
        }
        for at, severity, kind, symbol, title, summary in rows
    ]


def main() -> None:
    parser = argparse.ArgumentParser(prog="trading.scaledown_alerts")
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--interval", type=int, default=300)
    parser.add_argument("--batch", type=int, default=BATCH)
    args = parser.parse_args()
    while True:
        try:
            print(json.dumps(run_once(args.batch)), flush=True)
        except Exception as exc:  # noqa: BLE001 — the loop must survive one bad read
            print(f"cycle failed: {type(exc).__name__}: {exc}", flush=True)
        if args.once:
            return
        time.sleep(max(60, args.interval))


if __name__ == "__main__":
    main()


__all__ = [
    "BATCH",
    "OPS_DB",
    "ensure",
    "fallback",
    "recent",
    "run_once",
    "save",
    "triage",
]
