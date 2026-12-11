"""Supabase sync layer for HedgeFund: bidirectional push/pull between the
local SQLite databases and the `hf_sync_*` record store in Supabase.

The cloud copy is the dataset David's RPi4 will run against once it comes
online: `push` publishes local rows, `pull` applies remote rows, and the
server (never a device clock) assigns revisions, so two writers cannot
silently overwrite each other — a write against a stale revision comes back
as a conflict, which the remote row wins.

Layout:

- `hf_sync_records(owner, kind, id)` holds one JSON record per local row:
  `kind` is the table name (or a pseudo-kind like `paper_account` /
  `engine_state` with no table), `id` the primary key as text, `data` the
  serialized row — or null for a tombstone, kept so a stale device cannot
  resurrect a deleted row.
- `hf_sync_ops` remembers applied op ids, so a retried push after a lost
  response returns the first answer instead of double-writing.
- Locally, `hfsync_state` tracks each record's server revision and a content
  hash (what we last knew remotely + what we last pushed), which is how the
  exporter finds changed rows without any write hooks.

What syncs and what does not: owner's records only — wealth, portfolio,
paper trading, engine state. Market tapes (candles, funding, ingest runs),
price/fx caches and the instrument catalogue are re-fetchable and are left
out on purpose, as are `settings` (may hold secrets) and chat history.

Usage:

    python -m app.hfsync push               # local -> Supabase
    python -m app.hfsync push --push-demo   # ... plus the €25k demo records
    python -m app.hfsync pull               # Supabase -> local
    python -m app.hfsync status             # what would move, without moving it
    python -m app.hfsync daemon             # push+pull every --interval seconds

Environment: SUPABASE_URL (or HFSYNC_URL), SUPABASE_SERVICE_ROLE_KEY (or
HFSYNC_SERVICE_KEY — the service key, never the publishable one; the store
refuses every other role) and HFSYNC_DATASET for the dataset uuid. Databases
come from DATABASE_URL (wealth) and TRADING_DATABASE_URL (trading), falling
back to backend/data.db and backend/data/trading.db.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import logging
import os
import time
import uuid
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Iterable

import httpx
from sqlalchemy import DateTime, Date, Float, Integer, MetaData, Table, Column, String, BigInteger, select, text
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

log = logging.getLogger(__name__)

# The one dataset id shared by every device that holds David's HedgeFund
# data (VM, RPi4, workstation). A second dataset (a demo copy, a test rig)
# takes another uuid via HFSYNC_DATASET and never touches this one's rows.
DEFAULT_DATASET = uuid.UUID("7f3d2c1a-8e4b-4a5e-9c6d-2b1f0a3e5d7c")

OPS_BATCH = 200  # hf_sync_push rejects more than 200 ops
PULL_PAGE = 500  # hf_sync_pull accepts up to 500 rows per page


# ---------------------------------------------------------------------------
# What syncs: table name -> (source db, model class). Pseudo-kinds without a
# table are exported by seed scripts as plain records (see scripts/seed_demo).
# ---------------------------------------------------------------------------

def _wealth_tables() -> dict[str, type]:
    from app import models as m

    return {cls.__tablename__: cls for cls in [
        m.Institution, m.Snapshot, m.Holding,
        m.RealAsset, m.RealAssetValuation,
        m.Liability, m.LiabilityBalance,
        m.IncomeSource, m.Expense, m.CashAnchor, m.Transfer,
        m.Goal, m.WatchlistItem, m.Transaction,
        m.AccumulationPlan, m.PlanTarget, m.PlanUnfilledOccurrence,
    ]}


def _trading_tables() -> dict[str, type]:
    from trading import models as t

    return {cls.__tablename__: cls for cls in [
        t.Trade, t.OpenPosition, t.SignalRecord, t.EquityPoint,
        t.BotStatus, t.AgentInsight, t.AgentMemory, t.AgentPrediction,
        t.ModelVersion, t.BacktestRun, t.BacktestValidation,
        # engine state: strategy registry, states, mandates, approvals,
        # order cards, risk events, predictions and the audit chain
        t.Strategy, t.StrategyVersion, t.StrategyState, t.StrategyMandate,
        t.Approval, t.OrderCard, t.RiskEvent, t.Prediction,
        t.AuditLedger, t.AuditSignoff,
    ]}


SOURCES = ("wealth", "trading")


def registry_for(source: str) -> dict[str, type]:
    if source == "wealth":
        return _wealth_tables()
    if source == "trading":
        return _trading_tables()
    raise ValueError(f"unknown source {source!r}; one of {SOURCES}")


# ---------------------------------------------------------------------------
# Local bookkeeping (created lazily in whichever database a sync runs on)
# ---------------------------------------------------------------------------

class SyncBase(DeclarativeBase):
    pass


class SyncState(SyncBase):
    """What we last knew about a record: the rev the server gave it and the
    hash of the row content we last pushed or pulled. A row whose current
    hash differs is dirty and needs pushing; a hash is also how a pull sees
    that a local edit and a remote edit raced (remote wins, reported)."""

    __tablename__ = "hfsync_state"
    kind: Mapped[str] = mapped_column(String(64), primary_key=True)
    id: Mapped[str] = mapped_column(String(100), primary_key=True)
    rev: Mapped[int] = mapped_column(BigInteger, default=0)
    hash: Mapped[str] = mapped_column(String(64), default="")
    deleted: Mapped[bool] = mapped_column(default=False)


class SyncMeta(SyncBase):
    __tablename__ = "hfsync_meta"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(String(256), default="")


def ensure_sync_schema(engine) -> None:
    SyncBase.metadata.create_all(engine)


# ---------------------------------------------------------------------------
# Row <-> record
# ---------------------------------------------------------------------------

def _jsonable(value: Any) -> Any:
    if isinstance(value, (dt.datetime, dt.date, dt.time)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).hex()
    if isinstance(value, uuid.UUID):
        return str(value)
    return value


def record_of(row: Any) -> dict[str, Any]:
    """A model row as a plain JSON object, one entry per column."""
    mapper = row.__mapper__
    return {c.key: _jsonable(getattr(row, c.key)) for c in mapper.column_attrs}


def record_id(row: Any) -> str:
    pks = row.__mapper__.primary_key
    if len(pks) != 1:
        raise ValueError(f"{row.__mapper__.class_.__name__}: composite keys cannot sync")
    return str(getattr(row, pks[0].key))


def _coerce(column, value: Any) -> Any:
    """A JSON value back to the column's Python type."""
    if value is None:
        return None
    try:
        pytype = column.type.python_type
    except NotImplementedError:
        return value
    if pytype is dt.datetime and isinstance(value, str):
        return dt.datetime.fromisoformat(value)
    if pytype is dt.date and isinstance(value, str):
        return dt.date.fromisoformat(value)
    if pytype is bool and isinstance(value, str):
        return value.lower() in ("true", "1")
    try:
        return pytype(value)
    except (TypeError, ValueError):
        return value


def apply_record(session: Session, model: type, rec: dict[str, Any]) -> None:
    """Insert or update the row a remote record describes, or delete it for a
    tombstone. Primary keys travel with the record, so every device names the
    same rows the same way."""
    mapper = model.__mapper__
    pk = mapper.primary_key[0]
    raw_id: Any = rec["id"]
    pk_value: Any = int(raw_id) if _pytype_is(pk, int) else raw_id
    if rec.get("data") is None:
        existing = session.get(model, pk_value)
        if existing is not None:
            session.delete(existing)
        return
    existing = session.get(model, pk_value)
    target = existing if existing is not None else model()
    for col in mapper.column_attrs:
        if col.key in rec["data"]:
            setattr(target, col.key, _coerce(col.columns[0], rec["data"][col.key]))
    if existing is None:
        session.add(target)


def _pytype_is(column, t: type) -> bool:
    try:
        return column.type.python_type is t
    except NotImplementedError:
        return False


def _hash(data: dict[str, Any] | None) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()[:32]


# ---------------------------------------------------------------------------
# Supabase client (PostgREST RPC)
# ---------------------------------------------------------------------------

class SyncClient:
    """PostgREST caller for hf_sync_push / hf_sync_pull. `request` is the only
    network seam — tests hand it a transport and never touch the wire."""

    def __init__(self, base_url: str, service_key: str, dataset: uuid.UUID | str,
                 transport: httpx.BaseTransport | None = None):
        self.dataset = str(dataset)
        self._http = httpx.Client(
            base_url=base_url.rstrip("/") + "/rest/v1",
            headers={"apikey": service_key, "Authorization": f"Bearer {service_key}"},
            transport=transport,
            timeout=30.0,
        )

    def push(self, ops: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for i in range(0, len(ops), OPS_BATCH):
            resp = self._http.post("/rpc/hf_sync_push",
                                   json={"dataset": self.dataset, "ops": ops[i:i + OPS_BATCH]})
            resp.raise_for_status()
            out.extend(resp.json())
        return out

    def pull(self, after_rev: int) -> list[dict[str, Any]]:
        resp = self._http.post("/rpc/hf_sync_pull",
                               json={"dataset": self.dataset, "after_rev": after_rev,
                                     "page_size": PULL_PAGE})
        resp.raise_for_status()
        return resp.json()

    def close(self) -> None:
        self._http.close()


def client_from_env() -> SyncClient:
    url = os.getenv("HFSYNC_URL") or os.getenv("SUPABASE_URL")
    key = os.getenv("HFSYNC_SERVICE_KEY") or os.getenv("SUPABASE_SERVICE_ROLE_KEY")
    dataset = os.getenv("HFSYNC_DATASET") or str(DEFAULT_DATASET)
    if not url or not key:
        log.error("set SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY before enabling cloud sync")
        raise SystemExit(2)
    return SyncClient(url, key, dataset)


# ---------------------------------------------------------------------------
# Demo records: the €25,000 demo dataset's pseudo-kinds (no local table)
# ---------------------------------------------------------------------------

DEMO_PAPER_EQUITY_EUR = 12_000


def demo_records() -> list[dict[str, Any]]:
    """The demo account/engine records that have no local table: the account
    the engine's config stands behind, and the engine state a cold Pi reads
    first. scripts/seed_demo.py writes the rows these stand behind."""
    now = dt.datetime.now(dt.UTC).isoformat()
    return [
        {"kind": "paper_account", "id": "main",
         "data": {"currency": "EUR", "start_equity": float(DEMO_PAPER_EQUITY_EUR),
                  "equity": float(DEMO_PAPER_EQUITY_EUR),
                  "mode": "paper", "seeded_at": now}},
        {"kind": "engine_state", "id": "config",
         "data": {"paper_equity_start_eur": float(DEMO_PAPER_EQUITY_EUR),
                  "env": {"TRADING_PAPER_EQUITY_START": str(DEMO_PAPER_EQUITY_EUR)},
                  "note": "the desk reads its start equity from TRADING_PAPER_EQUITY_START"}},
    ]


def push_demo_records(client: SyncClient) -> int:
    """Publish the demo pseudo-records. Returns how many ops applied."""
    ops = [{"op": str(uuid.uuid4()), "kind": r["kind"], "id": r["id"],
            "base": None, "data": r["data"]} for r in demo_records()]
    return sum(1 for r in client.push(ops) if r["status"] == "applied")


# ---------------------------------------------------------------------------
# Push / pull
# ---------------------------------------------------------------------------

@dataclass
class SyncReport:
    pushed: int = 0
    deleted: int = 0
    pulled: int = 0
    conflicts: list[dict[str, Any]] = field(default_factory=list)
    skipped_dirty_pull: list[str] = field(default_factory=list)

    def line(self) -> str:
        s = (f"pushed {self.pushed} (+{self.deleted} tombstones), "
             f"pulled {self.pulled}, {len(self.conflicts)} conflicts")
        if self.skipped_dirty_pull:
            s += f", {len(self.skipped_dirty_pull)} remote rows kept over local edits"
        return s


def _iter_rows(session: Session, model: type) -> Iterable[tuple[str, dict[str, Any]]]:
    for row in session.execute(select(model)).scalars():
        yield record_id(row), record_of(row)


def push(session: Session, registry: dict[str, type], client: SyncClient,
         report: SyncReport | None = None) -> SyncReport:
    """Publish every locally changed (or deleted) synced row.

    A record is dirty when its content hash differs from the hash the last
    push or pull stored; state rows whose row vanished push a tombstone."""
    report = report or SyncReport()
    ensure_sync_schema(session.get_bind())
    state = {(s.kind, s.id): s for s in session.execute(select(SyncState)).scalars()}

    ops: list[dict[str, Any]] = []
    op_keys: dict[str, tuple[str, str, str]] = {}  # op_id -> (kind, id, hash)

    for kind, model in registry.items():
        seen: set[str] = set()
        for rid, data in _iter_rows(session, model):
            seen.add(rid)
            h = _hash(data)
            st = state.get((kind, rid))
            if st is not None and st.hash == h and not st.deleted:
                continue
            op_id = str(uuid.uuid4())
            ops.append({"op": op_id, "kind": kind, "id": rid,
                        "base": st.rev if st else None, "data": data})
            op_keys[op_id] = (kind, rid, h)
        # rows we knew remotely that are gone locally -> tombstones
        for (k, rid), st in state.items():
            if k == kind and rid not in seen and not st.deleted:
                op_id = str(uuid.uuid4())
                ops.append({"op": op_id, "kind": kind, "id": rid,
                            "base": st.rev, "data": None})
                op_keys[op_id] = (kind, rid, "")

    for result in client.push(ops):
        key = op_keys.get(result["op"])
        if key is None:
            continue
        kind, rid, h = key
        st = session.get(SyncState, (kind, rid)) or SyncState(kind=kind, id=rid)
        if result["status"] == "applied":
            st.rev, st.hash, st.deleted = result["rev"], h, h == ""
            if h:
                report.pushed += 1
            else:
                report.deleted += 1
            session.merge(st)
        else:
            # server holds a newer copy: adopt it locally next pull; for now
            # keep our state row so the conflict stays visible
            report.conflicts.append({"kind": kind, "id": rid,
                                     "remote_rev": result.get("rev"),
                                     "remote": result.get("data")})
    session.commit()
    return report


def pull(session: Session, registry: dict[str, type], client: SyncClient,
         report: SyncReport | None = None) -> SyncReport:
    """Apply every remote change since our last pull into the local tables."""
    report = report or SyncReport()
    ensure_sync_schema(session.get_bind())
    meta = session.get(SyncMeta, "last_pull_rev")
    after = int(meta.value) if meta else 0

    while True:
        rows = client.pull(after)
        if not rows:
            break
        for rec in rows:
            model = registry.get(rec["kind"])
            if model is None:
                after = rec["rev"]
                continue  # a kind this build does not map (e.g. pseudo-kind); still advance
            st = session.get(SyncState, (rec["kind"], rec["id"]))
            incoming = _hash(rec.get("data"))
            if st is not None and st.hash == incoming:
                st.rev, st.deleted = rec["rev"], rec["data"] is None
            else:
                apply_record(session, model, rec)
                if st is None:
                    st = SyncState(kind=rec["kind"], id=rec["id"])
                st.rev, st.hash, st.deleted = rec["rev"], incoming, rec["data"] is None
                session.merge(st)
                report.pulled += 1
            after = rec["rev"]
        session.commit()
        if len(rows) < PULL_PAGE:
            break

    meta = meta or SyncMeta(key="last_pull_rev")
    meta.value = str(after)
    session.merge(meta)
    session.commit()
    return report


# ---------------------------------------------------------------------------
# Engines + CLI
# ---------------------------------------------------------------------------

def database_url_for(source: str) -> str:
    if source == "wealth":
        url = os.getenv("DATABASE_URL")
        if not url:
            url = f"sqlite:///{os.path.join(os.path.dirname(__file__), '..', 'data.db')}"
    else:
        url = os.getenv("TRADING_DATABASE_URL")
        if not url:
            url = f"sqlite:///{os.path.join(os.path.dirname(__file__), '..', 'data', 'trading.db')}"
    return url


def same_database(first_url: str, second_url: str) -> bool:
    """Whether two configured URLs name the same database file/service.

    SQLite paths need path normalization: production historically reaches the
    wealth DB through `backend/app/../data.db` while the trading env names the
    canonical `backend/data.db`. Strings alone miss that identity."""
    from sqlalchemy.engine import make_url
    try:
        first = make_url(first_url)
        second = make_url(second_url)
    except Exception:  # noqa: BLE001 — an unparseable pair is simply not the same target
        return first_url == second_url
    if first.drivername.startswith("sqlite") and second.drivername.startswith("sqlite"):
        def norm(value: str | None) -> str:
            if not value or value == ":memory:":
                return value or ""
            return os.path.realpath(os.path.expanduser(value))
        return norm(first.database) == norm(second.database)
    return ((first.drivername, first.host, first.port, first.database)
            == (second.drivername, second.host, second.port, second.database))


def engine_for(source: str):
    """The local database a source lives in, opened without importing the
    app's global engine (DATABASE_URL is honored through each model's own
    settings so a scratch path works the same as the real one)."""
    from sqlalchemy import create_engine
    url = database_url_for(source)
    eng = create_engine(url)
    if url.startswith("sqlite"):
        eng = eng.execution_options()
    return eng


def ensure_source_schema(engine, source: str) -> None:
    """Create the source's tables only when the database is completely
    empty — the empty file a cold Pi pulls into needs them before the first
    remote row lands. A database that holds anything is left alone: its
    schema belongs to Alembic (wealth) or init_schema's owner (trading), and
    create_all on it would fork the migration lineage."""
    from sqlalchemy import inspect
    if inspect(engine).get_table_names():
        return
    if source == "wealth":
        import app.models  # noqa: F401  registers every wealth table on Base
        from app.database import Base
        Base.metadata.create_all(engine)
    else:
        from trading.models import init_schema
        init_schema(engine)


def ensure_combined_schema(engine) -> None:
    """Create both planes in a completely empty shared SQLite file.

    The same empty-file rule as ensure_source_schema applies once to the
    combined file: after either plane exists, schema ownership returns to
    Alembic/init_schema's writer and sync does no DDL."""
    from sqlalchemy import inspect
    if inspect(engine).get_table_names():
        return
    import app.models  # noqa: F401  registers every wealth table on Base
    from app.database import Base
    Base.metadata.create_all(engine)
    from trading.models import init_schema
    init_schema(engine)


def sync_targets(source: str):
    """Resolved sync targets. When both planes share one database they must
    also share one revision cursor; otherwise a pull of the first plane would
    advance past rows only the second plane can apply."""
    if source == "all" and same_database(database_url_for("wealth"), database_url_for("trading")):
        return [("combined", {**registry_for("wealth"), **registry_for("trading")},
                 engine_for("wealth"), "combined")]
    return [(src, registry_for(src), engine_for(src), src)
            for src in SOURCES if source in ("all", src)]


def sync_once(client: SyncClient, source: str = "all") -> SyncReport:
    """One sync round over the chosen databases: push first (so a conflict is
    reported against what we wrote rather than silently adopted), then pull."""
    report = SyncReport()
    for _label, registry, engine, schema in sync_targets(source):
        if schema == "combined":
            ensure_combined_schema(engine)
        else:
            ensure_source_schema(engine, schema)
        ensure_sync_schema(engine)
        with Session(engine) as session:
            push(session, registry, client, report)
            pull(session, registry, client, report)
    return report


def run_daemon(client: SyncClient, interval: float, source: str = "all",
               cycles: int | None = None, sleep=time.sleep) -> None:
    """Sync on a fixed cadence, forever. A failed cycle is logged and the next
    tick retries — a daemon that dies on the first flaky response is no
    daemon. `cycles` and `sleep` exist for tests."""
    n = 0
    while cycles is None or n < cycles:
        n += 1
        try:
            report = sync_once(client, source)
            log.info("cycle %d: %s", n, report.line())
        except Exception:
            log.exception("cycle %d failed; retrying on the next tick", n)
        if cycles is not None and n >= cycles:
            break
        sleep(interval)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=["push", "pull", "status", "daemon"])
    parser.add_argument("--source", choices=SOURCES + ("all",), default="all")
    parser.add_argument("--push-demo", action="store_true",
                        help="with push/daemon: also publish the €25k demo "
                             "paper_account/engine_state records")
    parser.add_argument("--interval", type=float, default=300.0,
                        help="daemon: seconds between sync cycles (default 300)")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    client = None if args.command == "status" else client_from_env()

    if args.command == "daemon":
        try:
            if args.push_demo:
                log.info("demo: %d account/engine records pushed",
                         push_demo_records(client))
            run_daemon(client, args.interval, args.source)
        finally:
            client.close()
        return

    for label, registry, engine, schema in sync_targets(args.source):
        if schema == "combined":
            ensure_combined_schema(engine)
        else:
            ensure_source_schema(engine, schema)
        ensure_sync_schema(engine)
        with Session(engine) as session:
            if args.command == "status":
                state = {(s.kind, s.id): s for s in session.execute(select(SyncState)).scalars()}
                dirty = 0
                for kind, model in registry.items():
                    for rid, data in _iter_rows(session, model):
                        st = state.get((kind, rid))
                        if st is None or st.hash != _hash(data):
                            dirty += 1
                print(f"{label}: {dirty} dirty rows across {len(registry)} tables")
            elif args.command == "push":
                print(f"{label}: {push(session, registry, client).line()}")
            else:
                print(f"{label}: {pull(session, registry, client).line()}")
    if client:
        if args.command == "push" and args.push_demo:
            print(f"demo: {push_demo_records(client)} account/engine records pushed")
        client.close()


if __name__ == "__main__":
    main()
