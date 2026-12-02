"""hfsync push/pull against a fake Supabase that honours the same contract as
the hf_sync_push / hf_sync_pull functions: server-assigned revisions,
compare-and-swap on `base`, idempotent op replays, rev-paged pulls and null
data as tombstones. No wire, no project — the contract is what is tested."""

from __future__ import annotations

import datetime as dt
import json

import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app import hfsync
from app.hfsync import SyncClient, SyncMeta, SyncState


class FakeSupabase:
    """The RPC contract, in memory."""

    def __init__(self):
        self.records: dict[tuple[str, str], dict] = {}
        self.ops: dict[str, int] = {}
        self.rev = 0

    def handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if request.url.path.endswith("/rpc/hf_sync_push"):
            return httpx.Response(200, json=self._push(body["ops"]))
        if request.url.path.endswith("/rpc/hf_sync_pull"):
            rows = [dict(kind=k, id=i, rev=r["rev"], data=r["data"])
                    for (k, i), r in sorted(self.records.items(), key=lambda kv: kv[1]["rev"])
                    if r["rev"] > body["after_rev"]][: body["page_size"]]
            return httpx.Response(200, json=rows)
        return httpx.Response(404)

    def _push(self, ops):
        out = []
        for op in ops:
            if op["op"] in self.ops:
                out.append({"op": op["op"], "status": "applied", "rev": self.ops[op["op"]]})
                continue
            key = (op["kind"], op["id"])
            existing = self.records.get(key)
            if (existing is None and op["base"] is None) or (
                    existing is not None and existing["rev"] == op["base"]):
                self.rev += 1
                if op["data"] is None:
                    # tombstone: keep the row, null the data
                    self.records[key] = {"rev": self.rev, "data": None}
                else:
                    self.records[key] = {"rev": self.rev, "data": op["data"]}
                self.ops[op["op"]] = self.rev
                out.append({"op": op["op"], "status": "applied", "rev": self.rev})
            else:
                out.append({"op": op["op"], "status": "conflict",
                            "rev": existing["rev"] if existing else None,
                            "data": existing["data"] if existing else None})
        return out


@pytest.fixture
def server():
    return FakeSupabase()


@pytest.fixture
def client(server):
    c = SyncClient("https://example.supabase.co", "service-key", "ds",
                   transport=httpx.MockTransport(server.handler))
    yield c
    c.close()


def _wealth_db(tmp_path):
    tmp_path.mkdir(parents=True, exist_ok=True)
    engine = create_engine(f"sqlite:///{tmp_path / 'w.db'}")
    from app.database import Base
    Base.metadata.create_all(engine)
    return engine


def _seed(session):
    from app import models as m
    inst = m.Institution(name="Demo Bank", type="bank")
    session.add(inst)
    session.flush()
    session.add(m.CashAnchor(institution_id=inst.id, date="2026-12-02",
                             amount=3000.0, currency="EUR"))
    session.commit()
    return inst


REGISTRY = hfsync.registry_for("wealth")


def test_push_exports_rows_and_tracks_state(tmp_path, client, server):
    engine = _wealth_db(tmp_path)
    with Session(engine) as s:
        inst = _seed(s)
        report = hfsync.push(s, REGISTRY, client)
    assert report.pushed == 2  # institution + cash anchor
    kinds = {k for k, _ in server.records}
    assert kinds == {"institutions", "cash_anchors"}
    assert server.records[("cash_anchors", "1")]["data"]["amount"] == 3000.0


def test_second_push_sends_nothing(tmp_path, client, server):
    engine = _wealth_db(tmp_path)
    with Session(engine) as s:
        _seed(s)
        hfsync.push(s, REGISTRY, client)
        report = hfsync.push(s, REGISTRY, client)
    assert report.pushed == 0 and report.deleted == 0


def test_push_tombstone_for_deleted_row(tmp_path, client, server):
    engine = _wealth_db(tmp_path)
    with Session(engine) as s:
        inst = _seed(s)
        hfsync.push(s, REGISTRY, client)
        s.delete(inst)
        s.commit()
        report = hfsync.push(s, REGISTRY, client)
    # deleting the institution cascades to its cash anchor: two tombstones
    assert report.deleted == 2
    assert server.records[("institutions", "1")]["data"] is None


def test_pull_applies_remote_rows(tmp_path, client, server):
    server.records[("institutions", "9")] = {
        "rev": 1, "data": {"id": 9, "name": "Pulled Bank", "type": "bank",
                           "notes": None, "created_at": "2026-12-02T00:00:00"}}
    server.rev = 1
    engine = _wealth_db(tmp_path)
    with Session(engine) as s:
        hfsync.ensure_sync_schema(engine)
        report = hfsync.pull(s, REGISTRY, client)
        from app.models import Institution
        assert s.get(Institution, 9).name == "Pulled Bank"
        assert s.get(SyncMeta, "last_pull_rev").value == "1"
    assert report.pulled == 1


def test_pull_tombstone_deletes_local_row(tmp_path, client, server):
    engine = _wealth_db(tmp_path)
    with Session(engine) as s:
        inst = _seed(s)
        hfsync.push(s, REGISTRY, client)
        s.delete(inst)
        s.commit()
        hfsync.push(s, REGISTRY, client)

    other = _wealth_db(tmp_path / "other")
    with Session(other) as s:
        hfsync.ensure_sync_schema(other)
        hfsync.pull(s, REGISTRY, client)
        from app.models import Institution, CashAnchor
        # the cascade tombstoned the anchor with its institution
        assert s.query(Institution).count() == 0
        assert s.query(CashAnchor).count() == 0


def test_conflict_reports_remote_wins(tmp_path, client, server):
    engine = _wealth_db(tmp_path)
    with Session(engine) as s:
        _seed(s)
        # someone else wrote the record first
        server.records[("institutions", "1")] = {
            "rev": 7, "data": {"id": 1, "name": "Remote", "type": "bank"}}
        server.rev = 7
        report = hfsync.push(s, REGISTRY, client)
    assert report.conflicts and report.conflicts[0]["kind"] == "institutions"
    assert server.records[("institutions", "1")]["data"]["name"] == "Remote"


def test_op_replay_returns_first_answer(tmp_path, client, server):
    op = {"op": "0cbe5a7a-0000-4000-8000-000000000001", "kind": "institutions",
          "id": "1", "base": None, "data": {"id": 1, "name": "A"}}
    first = server._push([op])
    second = server._push([op])
    assert first == second and second[0]["status"] == "applied"


def test_round_trip_between_databases(tmp_path, client):
    a = _wealth_db(tmp_path / "a")
    b = _wealth_db(tmp_path / "b")
    with Session(a) as s:
        _seed(s)
        hfsync.push(s, REGISTRY, client)
    with Session(b) as s:
        hfsync.ensure_sync_schema(b)
        hfsync.pull(s, REGISTRY, client)
        from app.models import Institution
        assert s.query(Institution).one().name == "Demo Bank"


def test_pull_skips_unknown_kinds(tmp_path, client, server):
    server.records[("paper_account", "main")] = {"rev": 1, "data": {"equity": 12000}}
    server.rev = 1
    engine = _wealth_db(tmp_path)
    with Session(engine) as s:
        hfsync.ensure_sync_schema(engine)
        hfsync.pull(s, REGISTRY, client)
        assert s.get(SyncMeta, "last_pull_rev").value == "1"
