"""Filings and earnings dates for the symbols the desk already watches.

The providers are the app's own market readers (`app.market`), read through
their cached helpers: no second client, no second key, and no write anywhere —
the desk's records and the providers are both left as they were. The watchlist
supplies the symbols, because those are the companies the reader already said
they are thinking about; an empty watchlist is an empty feed.

Each item is summarized by `gateway.summarize` when a key is present, and by
its own provider fields when it is not. Either way every figure in the row
came from the provider: a summary is allowed to be shorter than its source,
never to know more than it. If no provider answers, there are no items — an
honest empty feed rather than an invented one.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import logging
import pathlib
import time
from contextlib import closing
from typing import Any

from scaledown import gateway
from scaledown.store import DATA_DIR, connect
from scaledown.tools import _SYMBOL, _rows

logger = logging.getLogger(__name__)

OPS_DB = DATA_DIR / "scaledown_ops.db"
MAX_SYMBOLS = 5
MAX_ITEMS = 8
INSIDER_PER_SYMBOL = 3
MAX_TITLE = 300
MAX_SUMMARY = 1000

SUMMARY_PROMPT = (
    "Write one sentence about this filing or earnings date for a paper "
    "trading desk. Use only the fields given: keep the figures, the dates and "
    "the names, and say nothing the fields do not. No advice, no price "
    "prediction, no order.\n\n"
)

EARNINGS_URL = "https://www.nasdaq.com/market-activity/stocks/{symbol}/earnings"
EARNINGS_FIELDS = ("nextEarningsDate", "lastEarningsDate", "epsForecast", "epsActual")
INSIDER_FIELDS = (
    "ownerName",
    "ownerTitle",
    "transactionCode",
    "acquiredDisposed",
    "shares",
    "pricePerShare",
    "value",
    "transactionDate",
    "filingDate",
)


def _stamp() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def symbols() -> list[str]:
    """The tickers already on the watchlist, newest first, at most five.

    A watchlist line may name a fund by ISIN with no ticker at all; those
    lines have no symbol to ask a filing provider about and are skipped.
    """
    from app import crud
    from app.database import SessionLocal

    with SessionLocal() as db:
        items = crud.get_watchlist_items(db)
    found: list[str] = []
    for item in items:
        symbol = (item.symbol or "").strip().upper()
        if symbol and _SYMBOL.match(symbol) and symbol not in found:
            found.append(symbol)
    return found[:MAX_SYMBOLS]


def _earnings(symbols: list[str]) -> list[dict]:
    """Earnings dates from the app's cached TradingView read."""
    from app import market

    rows = market._cached(
        f"scaledown-filings:earnings:{','.join(symbols)}",
        3600,
        lambda: market._fetch_tv_earnings_calendar(symbols),
    )
    return [row for row in rows or [] if isinstance(row, dict)]


def _insider(symbols: list[str]) -> list[dict]:
    """Recent SEC Form 4 transactions, each tagged with the symbol asked about."""
    from app import market

    found: list[dict] = []
    for symbol in symbols:
        try:
            rows = market._cached(
                f"scaledown-filings:insider:{symbol}",
                3600,
                lambda s=symbol: market._fetch_edgar_insider(s, INSIDER_PER_SYMBOL),
            )
        except Exception:  # noqa: BLE001 — one symbol's provider failing is no rows
            logger.warning("scaledown filings: insider provider failed for %s", symbol, exc_info=True)
            continue
        found.extend({**row, "symbol": symbol} for row in rows or [] if isinstance(row, dict))
    return found


def _at(raw: Any) -> str | None:
    """A provider's date as an ISO stamp: unix seconds, or the string it sent."""
    if raw is None or raw == "":
        return None
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        try:
            return dt.datetime.fromtimestamp(float(raw), dt.timezone.utc).isoformat(
                timespec="seconds"
            )
        except (OverflowError, OSError, ValueError):
            return None
    return str(raw).strip()[:32] or None


def _facts(row: dict, fields: tuple[str, ...]) -> str:
    return "; ".join(
        f"{field}: {row[field]}"
        for field in fields
        if row.get(field) not in (None, "")
    )


def _earnings_item(row: dict) -> dict | None:
    """One earnings date as the API's shape, or None when it names no symbol."""
    symbol = str(row.get("symbol") or "").strip().upper()
    at = _at(row.get("nextEarningsDate") or row.get("lastEarningsDate"))
    if not symbol or not at:
        return None
    due = "due" if row.get("nextEarningsDate") else "reported"
    facts = _facts(row, EARNINGS_FIELDS)
    return {
        "at": at,
        "symbol": symbol,
        "kind": "earnings",
        "title": f"{symbol} earnings {due} {at[:10]}",
        "summary": f"{symbol} earnings — {facts}" if facts else f"{symbol} earnings {due}",
        "url": EARNINGS_URL.format(symbol=symbol.lower()),
    }


def _insider_item(row: dict) -> dict | None:
    """One Form 4 transaction as the API's shape, or None when undated."""
    symbol = str(row.get("symbol") or "").strip().upper()
    at = _at(row.get("filingDate"))
    if not symbol or not at:
        return None
    action = "sold" if str(row.get("acquiredDisposed") or "").upper() == "D" else "acquired"
    owner = str(row.get("ownerName") or "").strip() or "an insider"
    shares = row.get("shares")
    title = f"{symbol} insider {owner} {action} {shares or 'an unstated number of'} shares"
    facts = _facts(row, INSIDER_FIELDS)
    return {
        "at": at,
        "symbol": symbol,
        "kind": "filing",
        "title": title[:MAX_TITLE],
        "summary": facts[:MAX_SUMMARY] or title[:MAX_SUMMARY],
        # The provider row carries no accession number, so there is no filing
        # page to link to. A made-up URL is worse than none.
        "url": None,
    }


def collect(watch: list[str] | None = None) -> list[dict]:
    """The items the providers have right now, newest first, at most eight.

    A provider that fails is no items from that provider — and no items at all
    when both fail, which is the honest empty feed rather than a crash in a
    loop that is meant to keep running.
    """
    if watch is None:
        try:
            watch = symbols()
        except Exception:  # noqa: BLE001 — an unreadable watchlist is no symbols
            logger.warning("scaledown filings: the watchlist could not be read", exc_info=True)
            return []
    if not watch:
        return []
    items: list[dict] = []
    for name, provider, normalize in (
        ("earnings", _earnings, _earnings_item),
        ("insider", _insider, _insider_item),
    ):
        try:
            rows = provider(watch)
        except Exception:  # noqa: BLE001 — a provider that is down is no items
            logger.warning("scaledown filings: %s provider failed", name, exc_info=True)
            continue
        for row in rows:
            item = normalize(row)
            if item is not None:
                items.append(item)
    items.sort(key=lambda item: str(item["at"]), reverse=True)
    return items[:MAX_ITEMS]


def item_hash(item: dict) -> str:
    """The identity of one item: what it is about, and when it is dated."""
    identity = "|".join(
        [item["kind"], item["symbol"], str(item["at"]), item["title"]]
    )
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()


def ensure(db: pathlib.Path | str) -> None:
    with closing(connect(db)) as conn, conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS filings ("
            " id INTEGER PRIMARY KEY,"
            " hash TEXT NOT NULL UNIQUE,"
            " at TEXT NOT NULL,"
            " symbol TEXT NOT NULL,"
            " kind TEXT NOT NULL,"
            " title TEXT NOT NULL,"
            " summary TEXT NOT NULL,"
            " url TEXT,"
            " model TEXT NOT NULL,"
            " created_at TEXT NOT NULL)"
        )


def _keep(conn, digest: str, item: dict, model: str) -> bool:
    """One item through an open connection. False when it was already kept."""
    return (
        conn.execute(
            "INSERT OR IGNORE INTO filings"
            " (hash, at, symbol, kind, title, summary, url, model, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                digest,
                item["at"],
                item["symbol"],
                item["kind"],
                item["title"][:MAX_TITLE],
                item["summary"][:MAX_SUMMARY],
                item.get("url"),
                model,
                _stamp(),
            ),
        ).rowcount
        > 0
    )


def save(item: dict, digest: str, model: str, db: pathlib.Path | str | None = None) -> bool:
    """Keep one item. False when that item was already kept."""
    db = db or OPS_DB
    ensure(db)
    with closing(connect(db)) as conn, conn:
        return _keep(conn, digest, item, model)


def _summarized(item: dict) -> tuple[str, str]:
    """(summary, model) — the summarizer's sentence, or the provider's fields.

    The paid call only happens with a key: without one the item's own fields
    are the summary, which is shorter than a sentence but never wider than the
    provider's row.
    """
    if gateway.enabled():
        written = gateway.summarize(
            SUMMARY_PROMPT + item["title"] + "\n" + item["summary"]
        )
        if written:
            return written.strip()[:MAX_SUMMARY], "summarize"
    return item["summary"][:MAX_SUMMARY], "provider"


def run_once(
    db: pathlib.Path | str | None = None, watch: list[str] | None = None
) -> dict:
    """One collection. Nothing is summarized twice and no row is rewritten.

    One table check, one connection and one write per run: the kept hashes are
    read first, the paid summaries happen outside a write transaction, and the
    new rows land in a single commit.
    """
    db = pathlib.Path(db or OPS_DB)
    items = collect(watch)
    if not items:
        return {"status": "no_items", "db": str(db)}

    pending = [(item, item_hash(item)) for item in items]
    ensure(db)
    new = 0
    with closing(connect(db)) as conn:
        kept = {row[0] for row in conn.execute("SELECT hash FROM filings")}
        fresh = []
        for item, digest in pending:
            if digest in kept:
                continue
            summary, model = _summarized(item)
            fresh.append(({**item, "summary": summary}, digest, model))
        with conn:
            for item, digest, model in fresh:
                new += _keep(conn, digest, item, model)
    return {
        "status": "written" if new else "unchanged",
        "items": len(items),
        "new": new,
        "db": str(db),
    }


def recent(limit: int = 20, db: pathlib.Path | str | None = None) -> list[dict]:
    """The kept items, newest first, in the API's shape."""
    db = pathlib.Path(db or OPS_DB)
    # Polled before the loop's first run: ask whether the table exists, so the
    # answer is quiet rather than a warning per request.
    if not _rows(db, "SELECT 1 FROM sqlite_master WHERE type='table' AND name='filings'"):
        return []
    rows = _rows(
        db,
        "SELECT at, symbol, kind, title, summary, url FROM filings"
        " ORDER BY at DESC, id DESC LIMIT ?",
        (max(1, int(limit)),),
    )
    if not rows:
        return []
    return [
        {
            "at": at,
            "symbol": symbol,
            "kind": kind,
            "title": title,
            "summary": summary,
            "url": url,
        }
        for at, symbol, kind, title, summary, url in rows
    ]


def main() -> None:
    parser = argparse.ArgumentParser(prog="trading.scaledown_filings")
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--interval", type=int, default=3600)
    args = parser.parse_args()
    while True:
        try:
            print(json.dumps(run_once()), flush=True)
        except Exception as exc:  # noqa: BLE001 — the loop must survive one bad read
            print(f"cycle failed: {type(exc).__name__}: {exc}", flush=True)
        if args.once:
            return
        time.sleep(max(60, args.interval))


if __name__ == "__main__":
    main()


__all__ = [
    "MAX_ITEMS",
    "MAX_SYMBOLS",
    "OPS_DB",
    "collect",
    "item_hash",
    "recent",
    "run_once",
    "save",
    "symbols",
]
