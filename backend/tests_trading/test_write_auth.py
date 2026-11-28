"""Behavior tests for the trading write plane's shared bearer lock.

The lock's contract, in the order a deployment meets it: unconfigured means
locked (503, fail-closed — silently open is the failure shape the guard
exists to prevent), an absent or wrong credential is 401 with a detail
written for the operator, the right credential passes the request through
to the endpoint's own logic, and the read surface never asks for anything.
"""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.routers.trading import get_trading_db, router
from trading.models import init_schema, make_engine, make_session_factory


@pytest.fixture
def client(tmp_path):
    engine = make_engine(f"sqlite:///{tmp_path}/trading.db")
    init_schema(engine)
    factory = make_session_factory(engine)

    def override():
        db = factory()
        try:
            yield db
        finally:
            db.close()

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_trading_db] = override
    yield TestClient(app, raise_server_exceptions=False)
    app.dependency_overrides.clear()
    engine.dispose()


def test_unconfigured_token_locks_writes_closed(client, monkeypatch):
    """No TRADING_ENGINE_TOKEN in the environment: every write endpoint
    answers 503 before the body is even looked at — fail-closed, because a
    control surface that cannot check its credential must refuse rather
    than run open."""
    monkeypatch.delenv("TRADING_ENGINE_TOKEN", raising=False)
    for path, body in [
        ("/api/trading/kill-switch", {"enabled": True, "note": ""}),
        ("/api/trading/registry/1/approve", {"fingerprint": "x", "note": "x"}),
        ("/api/trading/mandates", {}),
        ("/api/trading/order-cards", {}),
        ("/api/trading/order-cards/1/confirm", {"fingerprint": "x"}),
        ("/api/trading/audit-signoffs", {"version_id": 1, "document_ref": "x", "note": "x"}),
    ]:
        res = client.post(path, json=body)
        assert res.status_code == 503, f"{path}: {res.status_code}"
        assert "TRADING_ENGINE_TOKEN is not set" in res.json()["detail"]


def test_absent_header_is_a_401_written_for_the_operator(client, monkeypatch):
    monkeypatch.setenv("TRADING_ENGINE_TOKEN", "deployed-secret")
    res = client.post("/api/trading/kill-switch", json={"enabled": True, "note": ""})
    assert res.status_code == 401
    assert "bearer token" in res.json()["detail"]


def test_wrong_token_is_a_401_that_names_no_secret(client, monkeypatch):
    """The refusal says the tokens differ and nothing more — the detail must
    never echo either side, because a refusal that quotes the deployment's
    secret is a leak wearing a lock."""
    monkeypatch.setenv("TRADING_ENGINE_TOKEN", "deployed-secret")
    res = client.post(
        "/api/trading/kill-switch",
        json={"enabled": True, "note": ""},
        headers={"Authorization": "Bearer wrong-secret"},
    )
    assert res.status_code == 401
    detail = res.json()["detail"]
    assert "deployed-secret" not in detail
    assert "wrong-secret" not in detail


def test_non_bearer_scheme_is_refused(client, monkeypatch):
    monkeypatch.setenv("TRADING_ENGINE_TOKEN", "deployed-secret")
    res = client.post(
        "/api/trading/kill-switch",
        json={"enabled": True, "note": ""},
        headers={"Authorization": "Token deployed-secret"},
    )
    assert res.status_code == 401


def test_right_token_reaches_the_endpoint(client, monkeypatch):
    """Authentication precedes validation and the endpoint's own logic:
    the correct bearer passes the lock, and what answers next is the
    endpoint's own refusal or success — here the kill-switch writes its
    row, which only the endpoint itself can do."""
    monkeypatch.setenv("TRADING_ENGINE_TOKEN", "deployed-secret")
    res = client.post(
        "/api/trading/kill-switch",
        json={"enabled": True},
        headers={"Authorization": "Bearer deployed-secret"},
    )
    assert res.status_code == 200
    assert res.json()["tripped"] is True


def test_auth_precedes_body_validation(client, monkeypatch):
    """An unauthenticated caller must not learn the payload's correct shape:
    a body that would fail validation still earns 401, never 422."""
    monkeypatch.setenv("TRADING_ENGINE_TOKEN", "deployed-secret")
    res = client.post("/api/trading/mandates", json={})
    assert res.status_code == 401


def test_reads_never_ask_for_the_token(client):
    """The read surface is the owner's own data about the owner's own money —
    open by design, with and without the deployment carrying a token."""
    for path in ["/api/trading/status", "/api/trading/registry", "/api/trading/mandates"]:
        assert client.get(path).status_code == 200, path
