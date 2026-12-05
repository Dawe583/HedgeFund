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


def _paper_books() -> schemas.OverviewPaper:
    """Latest marked equity and today's change from both paper desk books.

    The engine writes `equity_points` on every status cycle, after marking open
    positions. Reading that row is the same number the desk itself uses; the
    ledger's cash-only figure is deliberately not substituted for it."""
    import sqlite3
    from pathlib import Path

    base = Path(os.getenv("TRADING_DATA_DIR", str(Path(__file__).resolve().parents[2] / "data")))
    books = {"main": base / "hyperliquid-paper" / "desk.db", "crypto": base.parent / "data-crypto" / "hyperliquid-paper" / "desk.db"}
    out = schemas.OverviewPaper(currency=os.getenv("TRADING_PAPER_EQUITY_CURRENCY", "USD"))
    total = 0.0
    day = 0.0
    seen = False
    stamps = []
    for name, path in books.items():
        if not path.exists():
            continue
        try:
            con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
            latest = con.execute("select equity, ts from equity_points where bot='portfolio' order by ts desc, id desc limit 1").fetchone()
            first = con.execute("select equity from equity_points where bot='portfolio' and date(ts)=date('now') order by ts asc, id asc limit 1").fetchone()
            if first is None:
                first = con.execute("select equity from equity_points where bot='portfolio' and date(ts)=date('now','-1 day') order by ts desc, id desc limit 1").fetchone()
            positions = con.execute("select count(*) from open_positions").fetchone()[0]
            con.close()
        except sqlite3.Error:
            continue
        if latest is None:
            # Some books write fills before their first equity point. Mark the
            # open book from its own ledger instead of dropping it to zero.
            try:
                con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
                realized = con.execute("select coalesce(sum(pnl), 0) from trades").fetchone()[0]
                rows = con.execute("select symbol, side, qty, entry_price from open_positions").fetchall()
                unrealized = 0.0
                unpriced = 0
                for symbol, side, qty, entry in rows:
                    mark = con.execute("select close from candles where symbol=? order by open_time desc limit 1", (symbol,)).fetchone()
                    px = float(mark[0]) if mark else None
                    if px is None:
                        try:
                            from quant import store as quant_store
                            if quant_store.DB_PATH.exists():
                                px = quant_store.latest_mark(symbol)
                        except Exception:
                            px = None
                    if px is None:
                        unpriced += 1
                        continue
                    unrealized += (float(px) - float(entry)) * float(qty) * (1 if str(side).lower() == "long" else -1)
                con.close()
                value = float(os.getenv("TRADING_PAPER_EQUITY_START", "15000")) + float(realized) + unrealized
                stamp = "marked-from-fills"
                first = None
            except sqlite3.Error:
                continue
        seen = True
        value, stamp = latest if latest is not None else (value, stamp)
        total += float(value)
        if first is not None:
            day += float(value) - float(first[0])
        stamps.append(str(stamp))
        if name == "main":
            out.main_equity = float(value)
        else:
            out.crypto_equity = float(value)
        out.open_positions += int(positions)
        if latest is None:
            out.unpriced_positions += unpriced
    if seen:
        out.available = True
        out.total_equity = total
        out.day_pnl = day
        out.as_of = max(stamps) if stamps else None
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
