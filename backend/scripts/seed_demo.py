"""Seed the €25,000 HedgeFund demo into the local databases.

- Wealth (DATABASE_URL, default backend/demo.db): €13,000 across two invented
  institutions — €10,000 of investments at "Demo Broker" priced near the
  market and €3,000 of cash at "Demo Bank". Same invented-household idea as
  app/demo.py, but sized to David's budget and written straight through the
  models so it also runs where the HTTP API does not.
- Trading (TRADING_DATABASE_URL, default backend/data/demo_trading.db): a
  €12,000 paper account — a baseline equity point, a `paper_account` /
  `engine_state` record for the cloud dataset, and the matching
  TRADING_PAPER_EQUITY_START the Pi will read from its env.

    uv run python scripts/seed_demo.py

The script then pushes the seeded rows to Supabase when SUPABASE_URL and
SUPABASE_SERVICE_ROLE_KEY are set (skip with --no-push), so the cloud
dataset starts holding the same demo the Pi will pull.

It refuses to write into an existing non-empty database, the way app/demo
refuses data.db: a demo you can delete whole can never mix into real records.
"""

from __future__ import annotations

import argparse
import datetime as dt
import os
import sys
import uuid
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

WEALTH_TOTAL = 13_000.0
PAPER_TOTAL = 12_000.0


def _today() -> str:
    return dt.date.today().isoformat()


def seed_wealth(session) -> None:
    from app import models as m

    if session.query(m.Institution).count():
        raise SystemExit("wealth database already has institutions — refusing to mix demo into real records")

    broker = m.Institution(name="Demo Broker", type="broker", notes="€10,000 demo portfolio")
    bank = m.Institution(name="Demo Bank", type="bank", notes="€3,000 demo cash")
    session.add_all([broker, bank])
    session.flush()

    snap = m.Snapshot(institution_id=broker.id, date=_today(), note="demo seed")
    session.add(snap)
    session.flush()

    holdings = [
        # name, class, symbol, isin, qty, unit_price, currency — €10,000 total
        ("iShares Core MSCI World UCITS ETF USD (Acc)", "fund_etf", "EUNL.DE", "IE00B4L5Y983", 60.0, 100.0),
        ("iShares Core MSCI Emerging Markets IMI UCITS ETF (Acc)", "fund_etf", "IS3N.DE", "IE00BKM4GZ66", 12.0, 166.67),
        ("SAP", "equity", "SAP.DE", None, 4.0, 250.0),
        ("iShares Core Euro Government Bond UCITS ETF (Dist)", "bond", None, "IE00B4WXJJ64", 8.0, 125.0),
    ]
    for name, klass, symbol, isin, qty, price in holdings:
        session.add(m.Holding(
            snapshot_id=snap.id, asset_name=name, asset_class=klass, symbol=symbol,
            isin=isin, quantity=qty, unit_price=price, value=qty * price,
            currency="EUR", distribution_policy="acc",
        ))

    session.add(m.CashAnchor(institution_id=bank.id, date=_today(),
                             amount=WEALTH_TOTAL - 10_000.0, currency="EUR",
                             note="demo cash"))
    session.commit()


def seed_trading(session) -> None:
    from trading.models import BotStatus, EquityPoint

    if session.query(EquityPoint).count():
        raise SystemExit("trading database already has equity history — refusing to mix demo into real records")

    session.add(EquityPoint(bot="portfolio", ts=dt.datetime.now(dt.UTC), equity=PAPER_TOTAL))
    for bot in ("hft", "scalp"):
        session.add(BotStatus(name=bot, running=False, mode="paper",
                              note=f"paper desk seeded at €{PAPER_TOTAL:,.0f}"))
    session.commit()


def cloud_records() -> list[dict]:
    """The pseudo-records that have no local table: the account the engine's
    config stands behind, and the engine state a cold Pi reads first."""
    now = dt.datetime.now(dt.UTC).isoformat()
    return [
        {"kind": "paper_account", "id": "main",
         "data": {"currency": "EUR", "start_equity": PAPER_TOTAL, "equity": PAPER_TOTAL,
                  "mode": "paper", "seeded_at": now}},
        {"kind": "engine_state", "id": "config",
         "data": {"paper_equity_start_eur": PAPER_TOTAL,
                  "env": {"TRADING_PAPER_EQUITY_START": str(int(PAPER_TOTAL))},
                  "note": "the desk reads its start equity from TRADING_PAPER_EQUITY_START"}},
    ]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--no-push", action="store_true",
                        help="seed locally only; publish later with `python -m app.hfsync push`")
    args = parser.parse_args()

    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from app import hfsync

    wealth_url = os.getenv("DATABASE_URL", f"sqlite:///{BACKEND / 'demo.db'}")
    trading_url = os.getenv("TRADING_DATABASE_URL", f"sqlite:///{BACKEND / 'data' / 'demo_trading.db'}")

    wealth_engine = create_engine(wealth_url)
    from app.database import Base as WealthBase  # noqa: E402
    import app.models  # noqa: F401,E402  (registers every wealth table on Base)
    WealthBase.metadata.create_all(wealth_engine)
    with Session(wealth_engine) as s:
        seed_wealth(s)
        hfsync.ensure_sync_schema(wealth_engine)
    print(f"wealth: €{WEALTH_TOTAL:,.0f} demo seeded into {wealth_url}")

    trading_engine = create_engine(trading_url)
    from trading.models import init_schema  # noqa: E402
    init_schema(trading_engine)
    with Session(trading_engine) as s:
        seed_trading(s)
        hfsync.ensure_sync_schema(trading_engine)
    print(f"trading: €{PAPER_TOTAL:,.0f} paper account seeded into {trading_url}")

    if args.no_push:
        print("--no-push: run `python -m app.hfsync push` to publish the dataset")
        return

    client = hfsync.client_from_env()
    report = hfsync.SyncReport()
    with Session(wealth_engine) as s:
        hfsync.push(s, hfsync.registry_for("wealth"), client, report)
    with Session(trading_engine) as s:
        hfsync.push(s, hfsync.registry_for("trading"), client, report)

    ops = [{"op": str(uuid.uuid4()), "kind": r["kind"], "id": r["id"],
            "base": None, "data": r["data"]} for r in cloud_records()]
    applied = client.push(ops)
    print(f"supabase: {report.line()}; {len(applied)} account/engine records pushed")
    client.close()


if __name__ == "__main__":
    main()
