import sys
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from trading.api import app as gateway


@pytest.mark.parametrize("path, body", [
    ("/api/agents/tick", None),
    ("/api/live/order", {}),
    ("/api/live/close/BTC", None),
])
@pytest.mark.parametrize("token, header, status", [
    (None, None, 503),
    ("configured", None, 401),
    ("configured", "Bearer wrong", 401),
])
def test_gateway_writes_require_configured_bearer(monkeypatch, path, body, token, header, status):
    def do_not_execute():
        pytest.fail("a denied gateway request must not reach the database or venue")

    monkeypatch.setattr(gateway, "get_settings", lambda: SimpleNamespace(engine_token=token))
    monkeypatch.setattr(gateway, "session_factory", do_not_execute)
    monkeypatch.setitem(sys.modules, "trading.venues.hyperliquid_live", SimpleNamespace(get_live=do_not_execute))
    headers = {"Authorization": header} if header else {}
    response = TestClient(gateway.app).post(path, json=body, headers=headers)
    assert response.status_code == status


def test_gateway_accepts_configured_bearer_without_invoking_any_action(monkeypatch):
    monkeypatch.setattr(gateway, "get_settings", lambda: SimpleNamespace(engine_token="configured"))
    gateway._require_engine_token("Bearer configured")
