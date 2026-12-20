"""REST endpoints for the fund overview: ledger wealth beside the engine's
own figure, and the reconciliation between them (design §8, rule D13).

The consolidated total is LEDGER wealth — the trading account is already
inside it through the broker statement, so the engine's equity is shown
beside it and never summed in (summing counts the same money twice). Both
sides of the reconciliation are statements about the same money: the
photograph is the broker statement, the events are the fills, and the gap
is what stands between them.

Everything here is honest about absence: an engine that never wrote an
equity row, an account never photographed, a dollar the feed cannot convert
— each is a measured answer to a question, not an error page.
"""

from __future__ import annotations

import datetime as dt
import os
import sqlite3
from contextlib import closing
from math import isfinite
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import func, inspect, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app import analytics, dated, fx, models, positions, schemas
from app.database import commit, get_db

router = APIRouter(prefix="/api/overview", tags=["overview"])

# The settings key declaring which ledger institution is the trading desk's
# account. The mapping is a declaration, never a guess: two brokerage
# accounts side by side are indistinguishable to anything that would infer.
MAPPING_KEY = "trading_institution_id"

PAPER_MARK_MAX_AGE = 600
# The same window the paper marks are read in: a mark the desk itself would
# refuse to act on is not a mark this report may price a book with.
MARKED_RISK_MAX_AGE = dt.timedelta(seconds=PAPER_MARK_MAX_AGE)


def _paper_mark(symbol: str, now: int) -> tuple[float, int] | None:
    from quant import store
    from quant.providers import desk_symbol

    canonical = symbol if ":" in symbol else desk_symbol(symbol)
    try:
        with closing(sqlite3.connect(f"{store.DB_PATH.resolve().as_uri()}?mode=ro", uri=True)) as db:
            row = db.execute(
                """SELECT mark_price, ts FROM funding
                   WHERE venue='hyperliquid' AND source='hyperliquid' AND symbol=?
                     AND ts BETWEEN ? AND ? AND mark_price > 0
                   ORDER BY ts DESC LIMIT 1""",
                (canonical, now - PAPER_MARK_MAX_AGE, now),
            ).fetchone()
    except sqlite3.Error:
        return None
    return (float(row[0]), int(row[1])) if row and isfinite(row[0]) else None


def _paper_mark_before(symbol: str, when: int) -> tuple[float, int] | None:
    from quant import store
    from quant.providers import desk_symbol

    canonical = symbol if ":" in symbol else desk_symbol(symbol)
    try:
        with closing(sqlite3.connect(f"{store.DB_PATH.resolve().as_uri()}?mode=ro", uri=True)) as db:
            row = db.execute(
                """SELECT mark_price, ts FROM funding
                   WHERE venue='hyperliquid' AND source='hyperliquid' AND symbol=?
                     AND ts <= ? AND mark_price > 0
                   ORDER BY ts DESC LIMIT 1""",
                (canonical, when),
            ).fetchone()
    except sqlite3.Error:
        return None
    return (float(row[0]), int(row[1])) if row and isfinite(row[0]) else None


def _paper_utc(value) -> dt.datetime | None:
    try:
        parsed = value if isinstance(value, dt.datetime) else dt.datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    return parsed.astimezone(dt.UTC) if parsed.tzinfo else parsed.replace(tzinfo=dt.UTC)


def _desk_mark(iid: str, now: int) -> tuple[float, dt.datetime] | None:
    """The quant store's mark for a canonical instrument, in the desk's window.

    The store keys marks by the venue's own symbol ("BTC-USD"); a book names the
    canonical instrument ID, and the settlement suffix is the whole difference.
    No print in the window is None — never a made-up price, never zero.
    """
    found = _paper_mark(iid.split("-PERP.")[0], now)
    return (found[0], dt.datetime.fromtimestamp(found[1], dt.UTC)) if found else None


def _paper_base() -> Path:
    return Path(os.getenv("TRADING_DATA_DIR", str(Path(__file__).resolve().parents[2] / "data")))


def _paper_book_paths() -> dict[str, Path]:
    """The three local paper books, on the layout `fund_budget` also walks."""
    base = _paper_base()
    return {
        "main": base / "hyperliquid-paper" / "desk.db",
        "crypto": base.parent / "data-crypto" / "hyperliquid-paper" / "desk.db",
        "tradflow": base.parent / "data-tradflow" / "hyperliquid-paper" / "desk.db",
    }


def _paper_books() -> schemas.OverviewPaper:
    """Latest marked equity and today's change from the three paper desk books.

    Main, crypto and TradFlow are three isolated books, each under its own state
    root (`backup.copy_paper_books` names the same three). A book that is not on
    disk is skipped, not invented. The portfolio points record realized equity;
    current marks are added separately, never to the owner's wealth ledger."""
    books = _paper_book_paths()
    out = schemas.OverviewPaper(currency=os.getenv("TRADING_PAPER_EQUITY_CURRENCY", "USD"))
    total = 0.0
    day_realized = 0.0
    day_unrealized = 0.0
    day_books = 0
    day_unrealized_books = 0
    marked_books = 0
    stamps = []
    now = dt.datetime.now(dt.UTC)
    marks: dict[str, tuple[float, int] | None] = {}
    window_marks: dict[tuple[str, int], tuple[float, int] | None] = {}
    for name, path in books.items():
        if not path.exists():
            continue
        try:
            with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as con:
                con.execute("BEGIN")  # equity and positions from one committed view of the book
                latest = con.execute("select equity, ts from equity_points where bot='portfolio' order by ts desc, id desc limit 1").fetchone()
                first = con.execute("select equity, ts from equity_points where bot='portfolio' and date(ts)=date('now') order by ts asc, id asc limit 1").fetchone()
                position_columns = {row[1] for row in con.execute("pragma table_info(open_positions)")}
                opened_column = "opened_at" if "opened_at" in position_columns else "null as opened_at"
                rows = con.execute(f"select symbol, side, qty, entry_price, {opened_column} from open_positions").fetchall()
                trade_columns = {row[1] for row in con.execute("pragma table_info(trades)")}
                trade_fields = {"symbol", "side", "qty", "entry_price", "entry_time", "exit_time"}
                trades_readable = trade_fields <= trade_columns
                trade_rows = (
                    con.execute(
                        """select symbol, side, qty, entry_price, entry_time, exit_time
                           from trades where date(exit_time)=date('now')"""
                    ).fetchall()
                    if trades_readable else []
                )
        except sqlite3.Error:
            continue
        unrealized = 0.0
        window_unrealized = 0.0
        unpriced = 0
        window_start = _paper_utc(first[1]) if first is not None else None
        window_ts = int(window_start.timestamp()) if window_start is not None else None
        inputs_complete = trades_readable and window_ts is not None
        mark_times = []

        def window_mark(symbol: str, at: int) -> tuple[float, int] | None:
            key = (symbol, at)
            if key not in window_marks:
                window_marks[key] = _paper_mark_before(symbol, at)
            return window_marks[key]

        for symbol, side, qty, entry, opened_at in rows:
            if symbol not in marks:
                marks[symbol] = _paper_mark(symbol, int(now.timestamp()))
            mark = marks[symbol]
            opened = _paper_utc(opened_at)
            valid = (mark is not None and str(side).lower() in ("long", "short")
                     and (opened is None or mark[1] >= opened.timestamp())
                     and all(isfinite(v) and v > 0 for v in (qty, entry)))
            if not valid:
                unpriced += 1
                inputs_complete = False
            else:
                px, ts = mark
                mark_times.append(dt.datetime.fromtimestamp(ts, dt.UTC))
                direction = 1 if str(side).lower() == "long" else -1
                unrealized += (px - float(entry)) * float(qty) * direction
            if opened is None or window_start is None:
                inputs_complete = False
            elif opened < window_start:
                if not valid:
                    continue
                before = window_mark(symbol, window_ts)
                if before is None:
                    inputs_complete = False
                else:
                    direction = 1 if str(side).lower() == "long" else -1
                    window_unrealized += (before[0] - float(entry)) * float(qty) * direction
        for symbol, side, qty, entry, entry_time, exit_time in trade_rows:
            entered = _paper_utc(entry_time)
            exited = _paper_utc(exit_time)
            if entered is None or exited is None:
                inputs_complete = False
                continue
            if window_start is None or not entered < window_start <= exited:
                continue
            valid = (str(side).lower() in ("long", "short")
                     and all(isfinite(v) and v > 0 for v in (qty, entry)))
            before = window_mark(symbol, window_ts) if valid else None
            if before is None:
                inputs_complete = False
            else:
                direction = 1 if str(side).lower() == "long" else -1
                window_unrealized += (before[0] - float(entry)) * float(qty) * direction
        out.open_positions += len(rows)
        out.unpriced_positions += unpriced
        if inputs_complete:
            day_unrealized += unrealized - window_unrealized
            day_unrealized_books += 1
        if latest is None or not isfinite(latest[0]):
            continue
        try:
            stamp = dt.datetime.fromisoformat(latest[1])
        except (TypeError, ValueError):
            continue
        stamp = stamp.astimezone(dt.UTC) if stamp.tzinfo else stamp.replace(tzinfo=dt.UTC)
        if first is not None and isfinite(first[0]) and stamp.date() == now.date():
            day_realized += float(latest[0]) - float(first[0])
            day_books += 1
        if unpriced or not 0 <= (now - stamp).total_seconds() <= PAPER_MARK_MAX_AGE:
            continue
        value = float(latest[0]) + unrealized
        marked_books += 1
        total += value
        stamps.append(min([stamp, *mark_times]))
        setattr(out, f"{name}_equity", value)
    out.available = marked_books > 0
    out.total_equity = total if marked_books == len(books) else None
    out.day_realized_pnl = day_realized if day_books == len(books) else None
    out.day_unrealized_pnl = day_unrealized if day_unrealized_books == len(books) else None
    out.day_pnl = (
        out.day_realized_pnl + out.day_unrealized_pnl
        if out.day_realized_pnl is not None and out.day_unrealized_pnl is not None else None
    )
    out.as_of = min(stamps).isoformat() if stamps else None
    return out


def _engine_equity(db: Session, on: str | None = None) -> schemas.OverviewTradingEquity:
    """The latest portfolio equity overall or on the specified UTC day.

    The equity_points table lives in the one shared database (design D3) but
    is written by the engine process, so a wealth-only schema — the test
    database, a database Alembic has not migrated — simply has nothing to
    report: `available` false, which is a state of the desk, not a failure
    of this endpoint."""
    try:
        names = inspect(db.get_bind()).get_table_names()
    except SQLAlchemyError:
        names = []
    if "equity_points" not in names:
        return schemas.OverviewTradingEquity(available=False)

    from trading.models import EquityPoint

    query = select(EquityPoint).where(EquityPoint.bot == "portfolio")
    if on is not None:
        start = dt.datetime.combine(dt.date.fromisoformat(on), dt.time.min, tzinfo=dt.UTC)
        query = query.where(EquityPoint.ts >= start, EquityPoint.ts < start + dt.timedelta(days=1))
    row = db.scalars(query.order_by(EquityPoint.ts.desc(), EquityPoint.id.desc()).limit(1)).first()
    if row is None:
        return schemas.OverviewTradingEquity(available=False)

    # The ts arrives naive out of SQLite; the engine writes UTC, which the
    # frontend renders as such.
    ts = row.ts if isinstance(row.ts, dt.datetime) else None
    conv = fx.Converter(db, on=on)
    currency = os.getenv("TRADING_PAPER_EQUITY_CURRENCY", "USD")
    return schemas.OverviewTradingEquity(
        available=True,
        value=row.equity,
        # Strict conversion: `to_base` answers None when no rate exists, and
        # a dollar figure passed through as if it were euro would be the
        # wrong answer wearing the right one's clothes.
        value_base=conv.to_base(row.equity, currency),
        as_of=ts.isoformat() if ts is not None else str(row.ts),
        currency=currency,
    )


def _reconciliation(db: Session, engine: schemas.OverviewTradingEquity | None = None) -> schemas.OverviewReconciliation:
    """Ledger statement vs engine equity for the mapped trading account.

    Both readings use the latest statement date. When the desk recorded
    nothing on that UTC day, there is no comparable gap."""
    missing: list[str] = []
    out = schemas.OverviewReconciliation()

    raw = db.get(models.Setting, MAPPING_KEY)
    institution_id: int | None = None
    if raw is not None and (raw.value or "").strip():
        try:
            institution_id = int((raw.value or "").strip())
        except ValueError:
            institution_id = None
    if institution_id is None:
        missing.append("no-mapping")

    inst = db.get(models.Institution, institution_id) if institution_id else None
    if institution_id is not None and inst is None:
        missing.append("institution-gone")

    if engine is None:
        engine = _engine_equity(db)
    if not engine.available:
        missing.append("no-engine-equity")

    if inst is not None:
        out.institution_id = inst.id
        out.institution_name = inst.name
        today = dated.today()
        snap = positions.latest_snapshot_by_institution(db, as_of=today).get(inst.id)
        cash_day = db.scalar(select(func.max(models.CashAnchor.date)).where(
            models.CashAnchor.institution_id == inst.id, models.CashAnchor.date <= today,
        ))
        day = max(snap.date if snap else "", cash_day or "")
        if not day:
            missing.append("no-statement")
        else:
            out.statement_date = day
            conv = fx.Converter(db, on=day)
            inputs = positions.load_projection_inputs(db, institution_id=inst.id)
            held = positions.project(db, conv, as_of=day, inputs=inputs)
            values = [p.current_value for p in held]
            # Missing rates for closed positions or cost basis need not affect statement equity.
            missing_value_fx = any(
                values != [p.current_value for p in positions.project(db, conv.fork(zero=code), as_of=day, inputs=inputs)]
                for code in conv.unconverted
            )
            cash_conv = conv.fork()
            cash = analytics.compute_cash_position(db, inst.id, as_of=dt.date.fromisoformat(day), conv=cash_conv)
            if missing_value_fx or cash_conv.unconverted:
                missing.append("statement-unconvertible")
            else:
                out.statement_positions = sum(values) if snap is not None or held else None
                out.statement_cash = cash["projected"] if cash and cash["anchor_date"] is not None else None
                out.statement_total = (out.statement_positions or 0.0) + (out.statement_cash or 0.0)

    if out.statement_date and engine.available:
        engine = _engine_equity(db, on=out.statement_date)
        if not engine.available:
            missing.append("no-engine-equity-on-statement-date")
    if engine.available:
        out.engine_as_of = engine.as_of
        out.engine_equity_base = engine.value_base
        if engine.value_base is None:
            missing.append("equity-unconvertible")

    if out.statement_total is not None and out.engine_equity_base is not None:
        out.gap = out.statement_total - out.engine_equity_base
    out.missing = missing
    return out


@router.get("/fund", response_model=schemas.OverviewFund)
def get_fund_overview(db: Session = Depends(get_db)) -> schemas.OverviewFund:
    """Total wealth (the ledger's own figure, reused, never reimplemented),
    the engine's equity beside it, and the reconciliation gap between the
    broker statement and the engine — each honestly absent when it cannot
    be measured."""
    equity = _engine_equity(db)
    return schemas.OverviewFund(
        total_wealth=analytics.compute_summary(db),
        trading_equity=equity,
        reconciliation=_reconciliation(db, equity),
        paper=_paper_books(),
    )


@router.get("/marked-risk")
def get_marked_risk() -> dict:
    """Cross-book marked exposure: overlaps, stale marks and pending orders.

    Read strictly read-only from the three paper books and the fund sidecar —
    no session, no table and no file is created, and a book that is absent or
    uninitialised is reported as unavailable with the totals left None, because
    a missing observation is not a flat one. Shadow accounting only: nothing
    here is an admission input, and engine equity is deliberately absent from
    this payload — the broker statement already carries the money, so adding
    the engine's figure would count it twice (design D13)."""
    from trading.desk.marked_risk import cross_book_marked_risk

    asof = dt.datetime.now(dt.UTC)
    now = int(asof.timestamp())
    report = cross_book_marked_risk(
        _paper_book_paths(),
        _paper_base() / "paper_admissions.db",
        asof=asof,
        max_age=MARKED_RISK_MAX_AGE,
        mark=lambda iid: _desk_mark(iid, now),
    )
    return {**report, "currency": os.getenv("TRADING_PAPER_EQUITY_CURRENCY", "USD")}


@router.put("/trading-account", response_model=schemas.OverviewReconciliation)
def put_trading_account(
    payload: schemas.TradingAccountMapping, db: Session = Depends(get_db)
) -> schemas.OverviewReconciliation:
    """Declare which ledger institution is the trading desk's account — the
    declaration the reconciliation measures against. The institution must
    exist: mapping to a row that is not there would reconcile against air."""
    institution = db.get(models.Institution, payload.institution_id)
    if institution is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="That institution does not exist. The trading account is a declaration about a real account, not a name to come.",
        )
    row = db.get(models.Setting, MAPPING_KEY)
    if row is None:
        db.add(models.Setting(key=MAPPING_KEY, value=str(payload.institution_id)))
    else:
        row.value = str(payload.institution_id)
    commit(db)
    return _reconciliation(db)
