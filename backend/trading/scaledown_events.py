"""Market events read from the news and kept as rows. Never trades.

Each run: one keyless news search, one `extract` over the headlines into
`{symbol, kind, impact, title, summary}`, then a `classify` per event to put
its impact on the desk's own four-word scale (high, medium, low, noise). Rows
land in `backend/data/scaledown_ops.db` (table `events`), keyed by a hash of
what the event is, so the same headline is one row however often it is seen.

`kind` and `impact` are closed vocabularies validated here, at the boundary
where a model's free text enters the database — a model that answers with a
word outside them has said nothing the desk can filter on.

Without `SCALEDOWN_API_KEY` nothing is fetched and nothing is written.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import pathlib
import re
import time
from contextlib import closing
from typing import Any

import scaledown_client
from scaledown.store import DATA_DIR, connect

OPS_DB = DATA_DIR / "scaledown_ops.db"

IMPACTS = ("high", "medium", "low", "noise")
KINDS = ("regulation", "flows", "listing", "hack", "macro", "earnings", "other")
EVENT_FIELDS = ("symbol", "kind", "impact", "title", "summary")

IMPACT_LABELS = (
    {
        "name": "high",
        "rubric": (
            "Moves a whole market or one large asset within days: a ban, a "
            "major exploit, a central bank decision, a large ETF flow surprise."
        ),
    },
    {
        "name": "medium",
        "rubric": (
            "Matters to one asset or one venue but not the whole market: a "
            "listing, a product launch, a moderate flow week, a court date."
        ),
    },
    {
        "name": "low",
        "rubric": (
            "Worth recording and unlikely to move a price: a minor partnership, "
            "a routine upgrade, a scheduled maintenance."
        ),
    },
    {
        "name": "noise",
        "rubric": (
            "Commentary, price recaps, sponsored content, or a story with no "
            "actor and no event in it."
        ),
    },
)

EVENT_SCHEMA = {
    "type": "object",
    "properties": {
        "events": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "symbol": {"type": "string"},
                    "kind": {"type": "string"},
                    "impact": {"type": "string"},
                    "title": {"type": "string"},
                    "summary": {"type": "string"},
                },
                "required": list(EVENT_FIELDS),
            },
        }
    },
    "required": ["events"],
}

EVENT_SYSTEM = (
    "Extract market events from crypto news headlines. One event per distinct "
    "story, at most one sentence each. symbol is the ticker the story is "
    "about (BTCUSDT, ETHUSDT, or the venue's own name); leave it empty when no "
    "single symbol fits. kind is one of " + ", ".join(KINDS) + ". impact is "
    "one of " + ", ".join(IMPACTS) + ". title is the headline in at most 20 "
    "words. summary states what happened, with the figures and the date the "
    "headline gives, and nothing the headline does not say."
)

QUERIES = (
    "bitcoin ethereum crypto market news today",
    "crypto regulation SEC ETF news today",
    "crypto exchange hack liquidation funding news today",
)

MAX_EVENTS = 12
MAX_TITLE = 300
MAX_SUMMARY = 1000
MAX_SYMBOL = 32


def _stamp() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def _fetch_news(query: str, limit: int) -> list[dict]:
    """One keyless news fetch, behind a helper so a test never reaches out."""
    from app import market

    return market._fetch_top_news(query)[: max(1, int(limit))]


def _text(value: Any, limit: int) -> str:
    return str(value or "").strip()[:limit]


def _word(value: Any, limit: int) -> str:
    return _text(value, limit).lower()


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def event_hash(event: dict) -> str:
    """The identity of an event: the symbol, the kind, the words of the title.

    Impact is deliberately not in the key — the same story re-classified is
    the same event, and the row keeps the first classification it got.
    """
    identity = "|".join(
        [event["symbol"], event["kind"], _norm(event["title"] or event["summary"])]
    )
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()


def impact_label(body: Any) -> str | None:
    """The impact a classify answer names, if it names one of ours.

    `top_label` is what the API returns; the other shapes are accepted because
    a task model is a network service and a changed key is not a reason for
    the loop to break.
    """
    if not isinstance(body, dict):
        return None
    raw = body.get("top_label")
    if raw is None:
        raw = body.get("label")
    if raw is None:
        listed = body.get("labels") or body.get("classifications")
        if isinstance(listed, list) and listed:
            first = listed[0]
            raw = first.get("label") if isinstance(first, dict) else first
    if not isinstance(raw, str):
        return None
    label = raw.strip().lower()
    return label if label in IMPACTS else None


def _normalized(raw: Any) -> dict | None:
    """One extracted event, validated. None when there is nothing to keep."""
    if not isinstance(raw, dict):
        return None
    title = _text(raw.get("title"), MAX_TITLE)
    summary = _text(raw.get("summary"), MAX_SUMMARY)
    if not title and not summary:
        return None
    kind = _word(raw.get("kind"), 32)
    return {
        "symbol": _text(raw.get("symbol"), MAX_SYMBOL).upper(),
        "kind": kind if kind in KINDS else "other",
        "impact": _word(raw.get("impact"), 16),
        "title": title,
        "summary": summary,
    }


def classify_impact(event: dict) -> str:
    """The event's impact on the desk's scale.

    A classifier that answers nothing leaves the extractor's own word when it
    is one of ours, and `unknown` otherwise: an impact nobody measured is not
    the same claim as `noise`.
    """
    body = scaledown_client.classify(
        f"{event['title']}. {event['summary']}".strip(". "), list(IMPACT_LABELS)
    )
    label = impact_label(body)
    if label:
        return label
    return event["impact"] if event["impact"] in IMPACTS else "unknown"


def collect(query: str, limit: int = 8) -> list[dict]:
    """One news fetch, one extraction, one classification per event."""
    items = _fetch_news(query, limit)
    if not items:
        return []
    headlines = "\n".join(
        f"- {_text(item.get('title'), MAX_TITLE)}"
        f" ({_text(item.get('publisher'), 80)}, {_text(item.get('publishedAt'), 40)})"
        for item in items
        if item.get("title")
    )
    answer = scaledown_client.extract(headlines, EVENT_SCHEMA, system=EVENT_SYSTEM)
    if isinstance(answer, dict) and isinstance(answer.get("structured_result"), dict):
        answer = answer["structured_result"]
    if isinstance(answer, dict):
        extracted = answer.get("events")
    else:
        extracted = answer
    if not isinstance(extracted, list):
        return []

    events: list[dict] = []
    seen: set[str] = set()
    for raw in extracted[:MAX_EVENTS]:
        event = _normalized(raw)
        if event is None:
            continue
        event["impact"] = classify_impact(event)
        digest = event_hash(event)
        if digest in seen:
            continue
        seen.add(digest)
        events.append(event | {"hash": digest})
    return events


def ensure(db: pathlib.Path | str) -> None:
    with closing(connect(db)) as conn, conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS events ("
            " id INTEGER PRIMARY KEY,"
            " hash TEXT NOT NULL UNIQUE,"
            " symbol TEXT NOT NULL,"
            " kind TEXT NOT NULL,"
            " impact TEXT NOT NULL,"
            " title TEXT NOT NULL,"
            " summary TEXT NOT NULL,"
            " created_at TEXT NOT NULL)"
        )


def save(events: list[dict], db: pathlib.Path | str | None = None) -> tuple[int, int]:
    """(new, duplicates) — the hash is the dedupe, so a rerun adds nothing."""
    db = db or OPS_DB
    ensure(db)
    stamp = _stamp()
    new = 0
    with closing(connect(db)) as conn, conn:
        for event in events:
            new += conn.execute(
                "INSERT OR IGNORE INTO events"
                " (hash, symbol, kind, impact, title, summary, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    event["hash"],
                    event["symbol"],
                    event["kind"],
                    event["impact"],
                    event["title"],
                    event["summary"],
                    stamp,
                ),
            ).rowcount
    return new, len(events) - new


def run_once(
    index: int = 0,
    db: pathlib.Path | str | None = None,
    limit: int = 8,
) -> dict:
    """One news cycle. A disabled desk fetches nothing."""
    if not scaledown_client.enabled():
        return {"status": "disabled"}

    query = QUERIES[index % len(QUERIES)]
    events = collect(query, limit)
    new, duplicates = save(events, db)
    return {
        "status": "ok",
        "query": query,
        "events": len(events),
        "new": new,
        "duplicates": duplicates,
        "db": str(pathlib.Path(db or OPS_DB)),
    }


def main() -> None:
    parser = argparse.ArgumentParser(prog="trading.scaledown_events")
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--interval", type=int, default=1800)
    parser.add_argument("--limit", type=int, default=8)
    args = parser.parse_args()
    index = 0
    while True:
        try:
            print(json.dumps(run_once(index, limit=args.limit)), flush=True)
        except Exception as exc:  # noqa: BLE001 — the loop must survive one bad search
            print(f"cycle failed: {type(exc).__name__}: {exc}", flush=True)
        if args.once:
            return
        index += 1
        time.sleep(max(60, args.interval))


if __name__ == "__main__":
    main()
