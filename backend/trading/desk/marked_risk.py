"""Read-only shadow accounting. Never supplies an order admission decision."""

import datetime as dt
import math
from collections import defaultdict

from trading.desk.hyperliquid import instrument_id

BOOKS = frozenset({"main", "crypto", "tradflow"})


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
