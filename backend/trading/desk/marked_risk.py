"""Read-only shadow accounting. Never supplies an order admission decision."""

import datetime as dt
import math
import sqlite3
from collections import defaultdict
from contextlib import closing
from pathlib import Path

from trading.desk.hyperliquid import instrument_id

BOOKS = frozenset({"main", "crypto", "tradflow"})
# The three books are three directories on one data root (the layout
# fund_budget walks). The folder name is what the fund sidecar records, so it
# is also how a reservation is named back to its book.
BOOK_FOLDERS = {"main": "data", "crypto": "data-crypto", "tradflow": "data-tradflow"}


def marked_exposure(books, marks, pending, *, asof, max_age):
    """Marks map canonical instrument IDs to (price, aware observed time).

    Pending orders are reported at their reserved notional, not repriced or
    netted. The caller must supply explicit empty collections when observed.
    """
    if asof.utcoffset() is None or max_age <= dt.timedelta(0):
        raise ValueError("expected an aware cutoff and positive mark lifetime")
    issues = []
    per_symbol = defaultdict(lambda: {"gross": 0.0, "net": 0.0, "books": set()})
    if set(books) != BOOKS:
        issues.append("book_set_incomplete")
    for book in sorted(BOOKS & books.keys()):
        for position in books[book]:
            iid = str(instrument_id(position["symbol"]))
            qty, side, started = position["qty"], position["side"], position["opened_at"]
            mark = marks.get(iid)
            if mark is None:
                issues.append(f"{book}:{iid}:mark_missing")
                continue
            price, observed = mark
            if (
                observed.utcoffset() is None or started.utcoffset() is None
                or not dt.timedelta(0) <= asof - observed <= max_age or observed < started
                or side not in ("long", "short") or not (qty > 0 and price > 0)
                or not math.isfinite(qty * price)
            ):
                issues.append(f"{book}:{iid}:mark_or_position_invalid")
                continue
            entry = per_symbol[iid]
            amount = qty * price
            entry["gross"] += amount
            entry["net"] += amount if side == "long" else -amount
            entry["books"].add(book)
    by_symbol = {k: {**row, "books": sorted(row["books"])} for k, row in sorted(per_symbol.items())}
    if pending is not None:
        pending = tuple(pending)
    pending_ok = pending is not None and all(math.isfinite(v) and v > 0 for v in pending)
    gross = sum(row["gross"] for row in by_symbol.values())
    net = sum(row["net"] for row in by_symbol.values())
    if not (math.isfinite(gross) and math.isfinite(net)):
        issues.append("marked_total_nonfinite")
        by_symbol = {}
    pending_total = sum(pending) if pending_ok else None
    if pending_total is None or not math.isfinite(pending_total):
        pending_total = None
        issues.append("pending_unavailable")
    return {"asof": asof.isoformat(), "issues": sorted(issues), "observed_by_symbol": by_symbol,
            "gross": None if issues else gross, "net": None if issues else net,
            "pending_notional": pending_total}


def _utc(value) -> dt.datetime | None:
    """A book's timestamps are UTC as written and naive as stored."""
    try:
        parsed = value if isinstance(value, dt.datetime) else dt.datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    return parsed.astimezone(dt.UTC) if parsed.tzinfo else parsed.replace(tzinfo=dt.UTC)


def _ro(path: Path) -> sqlite3.Connection:
    # mode=ro refuses to create the file: an absent book stays absent.
    return sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=1)


def book_positions(path) -> tuple[list[dict], list[str]] | None:
    """Open positions in marked_exposure's shape, plus the rows it cannot price.

    None means the book was not readable — an unread state, never an empty one.
    A row whose symbol or open time cannot be resolved is named in the issues
    instead of being dropped: a hole in the total must be visible as one.
    """
    path = Path(path)
    if not path.is_file():
        return None
    try:
        with closing(_ro(path)) as db:
            rows = db.execute("select symbol, side, qty, opened_at from open_positions").fetchall()
    except sqlite3.Error:
        return None
    positions, issues = [], []
    for symbol, side, qty, opened_at in rows:
        try:
            iid = str(instrument_id(symbol))
        except (TypeError, ValueError):
            issues.append(f"{symbol}:symbol_unrecognised")
            continue
        opened = _utc(opened_at)
        if not isinstance(qty, (int, float)) or opened is None:
            issues.append(f"{iid}:position_unreadable")
            continue
        positions.append({"symbol": symbol, "side": side, "qty": qty, "opened_at": opened})
    return positions, issues


def pending_reservations(path) -> list[dict] | None:
    """In-flight notional the fund sidecar reserved, named back to its book.

    The sidecar is created by the first admission, so a missing file is a
    measured zero reservations; an unreadable one stays None. A row whose
    amount is not a usable number keeps its place with `notional` None — the
    caller must then treat the whole pending total as unavailable, not sum the
    rows it could read.
    """
    path = Path(path)
    if not path.is_file():
        return []
    try:
        with closing(_ro(path)) as db:
            rows = db.execute("select folder, instrument, amount from pending").fetchall()
    except sqlite3.Error:
        return None
    by_folder = {folder: name for name, folder in BOOK_FOLDERS.items()}
    out = []
    for folder, instrument, amount in rows:
        usable = isinstance(amount, (int, float)) and math.isfinite(amount) and amount > 0
        out.append({"book": by_folder.get(folder, str(folder)), "instrument": str(instrument),
                    "notional": float(amount) if usable else None})
    return sorted(out, key=lambda row: (row["book"], row["instrument"]))


def cross_book_marked_risk(books, pending_path, *, asof, max_age, mark) -> dict:
    """Marked exposure across the three books, read strictly read-only.

    `books` maps a book name to its database path and `mark` answers a
    canonical instrument ID with (price, aware observed) or None — marks live
    in the quant store, which no book can answer for. A book that is absent or
    unreadable is left OUT of the set, never recorded as an empty one, so the
    totals stay None until every book has been observed. Exposure is not
    equity: nothing here belongs in a wealth total.
    """
    positions_by_book, state, book_issues = {}, {}, []
    for name, path in books.items():
        read = book_positions(path)
        if read is None:
            state[name] = "unavailable"
            book_issues.append(f"{name}:book_unavailable")
            continue
        positions, issues = read
        state[name] = "observed"
        positions_by_book[name] = positions
        book_issues.extend(f"{name}:{issue}" for issue in issues)
    reservations = pending_reservations(pending_path)
    pending = None
    # A layout with no readable book cannot claim zero reservations either, and
    # one unreadable reservation makes the whole pending total unavailable.
    if reservations is not None and positions_by_book and all(r["notional"] is not None for r in reservations):
        pending = [r["notional"] for r in reservations]
    marks = {}
    for position in (p for rows in positions_by_book.values() for p in rows):
        iid = str(instrument_id(position["symbol"]))
        if iid not in marks:
            marks[iid] = mark(iid)
    report = marked_exposure(positions_by_book, marks, pending, asof=asof, max_age=max_age)
    report["issues"] = sorted({*report["issues"], *book_issues})
    report["books"] = state
    report["pending"] = reservations
    report["available"] = report["gross"] is not None and report["net"] is not None
    return report
