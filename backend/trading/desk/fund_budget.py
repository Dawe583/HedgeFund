"""Serialize new Hyperliquid paper entries across the three local books.

The sidecar owns only in-flight notional. A crashed submitter leaves a
conservative reservation for reconciliation, never a timed-out free slot.
"""
from __future__ import annotations

import datetime as dt
import logging
import math
import sqlite3
from contextlib import closing
from pathlib import Path

from trading.backtest.engine import BTConfig
from trading.desk.hyperliquid import instrument_id
from trading.kernel import ExposureBook
from trading.risk_policy import DESK_RISK_BUDGET, positive_finite

log = logging.getLogger(__name__)
BOOKS = ("data", "data-crypto", "data-tradflow")
MAX_AGE_S = 120  # Same two monitor periods as the desk heartbeat.
SYMBOL_CAP = BTConfig().max_symbol_exposure


def _snapshot(root: Path, now: dt.datetime) -> tuple[ExposureBook, float]:
    exposure = ExposureBook()
    total = 0.0
    for folder in BOOKS:
        path = root / folder / "hyperliquid-paper" / "desk.db"
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
            db.execute("BEGIN")
            point = db.execute(
                "SELECT equity,ts FROM equity_points WHERE bot='portfolio' ORDER BY ts DESC,id DESC LIMIT 1"
            ).fetchone()
            if not point or not math.isfinite(point[0]) or point[0] <= 0:
                raise ValueError("missing or invalid book equity")
            stamp = dt.datetime.fromisoformat(point[1])
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=dt.UTC)
            if not 0 <= (now - stamp).total_seconds() <= MAX_AGE_S:
                raise ValueError("stale or future book equity")
            total += point[0]
            for row, symbol, qty, price in db.execute("SELECT id,symbol,qty,entry_price FROM open_positions"):
                if not (qty > 0 and price > 0 and math.isfinite(qty * price)):
                    raise ValueError("invalid open position")
                exposure.add(instrument_id(symbol), f"{folder}:{row}", qty * price)
    return exposure, total


class FundBudget:
    def __init__(self, paper_dir: Path, bot: str, local_budget):
        self.root = paper_dir.resolve().parents[1]
        self.folder = paper_dir.parent.name
        if self.folder not in BOOKS or paper_dir.resolve() != self.root / self.folder / "hyperliquid-paper":
            raise ValueError("unexpected three-book paper layout")
        self.bot = bot
        self.local_budget = local_budget
        path = self.root / "data" / "paper_admissions.db"
        self.uri = path.as_uri() + "?mode=rw"
        # First run only. Re-issuing the DDL over an existing file would repair a
        # truncated or corrupt sidecar into an empty table, which verdict() then
        # reads as zero reserved notional; and connecting to a corrupt file would
        # raise here, taking the desk down with open positions unmanaged.
        # shortcut: a sidecar deleted outright still looks like a first run, so
        # the operator must restore it (app/backup.py already refuses a snapshot
        # without paper_admissions.db); upgrade with a creation marker if a desk
        # ever runs where the data dir can vanish under it.
        if not path.exists():
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("""CREATE TABLE IF NOT EXISTS pending (
                    folder TEXT, bot TEXT, instrument TEXT NOT NULL, amount REAL NOT NULL,
                    PRIMARY KEY(folder,bot))""")

    def verdict(self, book, iid: str, notional: float, desk_equity: float) -> dict | None:
        if not positive_finite(notional):
            return {"reason": "fund_invalid_notional", "instrument": iid, "notional": notional}
        if self.local_budget is not None:
            veto = self.local_budget.verdict(book, iid, notional, desk_equity)
            if veto:
                return veto
        try:
            with closing(sqlite3.connect(self.uri, uri=True, timeout=2)) as db, db:
                db.execute("BEGIN IMMEDIATE")
                exposure, total = _snapshot(self.root, dt.datetime.now(dt.UTC))
                if not math.isfinite(total):
                    raise ValueError("invalid fund equity")
                for folder, bot, instrument, amount in db.execute("SELECT folder,bot,instrument,amount FROM pending"):
                    if (folder, bot) == (self.folder, self.bot):
                        return {"reason": "fund_unresolved_entry", "instrument": iid}
                    if not math.isfinite(amount) or amount <= 0:
                        raise ValueError("invalid pending amount")
                    exposure.add(instrument, f"pending:{folder}:{bot}", amount)
                veto = DESK_RISK_BUDGET.verdict(exposure, iid, notional, total)
                if veto:
                    return {**veto, "scope": "fund", "reason": "fund_" + veto["reason"]}
                opened = exposure.instrument_notional(iid)
                if opened + notional > total * SYMBOL_CAP:
                    return {"reason": "fund_symbol_cap", "instrument": iid, "symbol_open": opened,
                            "notional": notional, "fund_equity": total, "symbol_cap": SYMBOL_CAP}
                db.execute("INSERT INTO pending VALUES (?,?,?,?)", (self.folder, self.bot, iid, notional))
        except (OSError, sqlite3.Error, ValueError, TypeError, OverflowError):
            log.exception("fund admission unavailable for %s/%s", self.folder, self.bot)
            return {"reason": "fund_evidence_unavailable", "instrument": iid}
        return None

    def committed(self) -> None:
        # Called only after the position row has committed in the owning book.
        try:
            with closing(sqlite3.connect(self.uri, uri=True, timeout=2)) as db, db:
                db.execute("DELETE FROM pending WHERE folder=? AND bot=?", (self.folder, self.bot))
        except sqlite3.Error:
            log.exception("retaining unresolved reservation for %s/%s", self.folder, self.bot)
