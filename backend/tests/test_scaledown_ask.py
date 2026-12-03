"""`POST /api/scaledown/ask`: one question, one read-only tool, one answer.

The route is the gateway's `toolcall` choosing from the registry, `execute`
running that one tool, and `summarize` writing the answer — and nothing else.
Every test here fakes those two calls and points the process gateway at a
scratch file, so no request leaves and no row moves. The last group is the
key: the desk used to read `SCALEDOWN_API_KEY` once, at build, so a key
exported on a running desk needed a restart before the first question worked.
"""

from __future__ import annotations

import dataclasses

import httpx
import pytest
from fastapi.testclient import TestClient

import scaledown_client
from app.main import app
from app.routers import scaledown as scaledown_router
from scaledown import gateway as gateway_mod
from scaledown import ratelimit
from scaledown import tools as scaledown_tools
from scaledown.cache import Cache
from scaledown.metrics import Metrics

KEY = "test-key-not-real"


@pytest.fixture(autouse=True)
def _no_real_gateway(tmp_path, monkeypatch):
    """No test may reach ScaleDown by accident, and none may touch
    `backend/data/scaledown_gateway.db`."""
    db = tmp_path / "gateway.db"
    monkeypatch.setattr(
        gateway_mod,
        "_DEFAULT",
        gateway_mod.Gateway(
            api_key=None, cache=Cache(db), metrics=Metrics(db), follows_env=True
        ),
    )
    monkeypatch.delenv("SCALEDOWN_API_KEY", raising=False)
    monkeypatch.setattr(ratelimit, "BACKOFF_S", 0.0)


@pytest.fixture()
def client(empty_database):
    with TestClient(app) as test_client:
        yield test_client


def _with_key(monkeypatch) -> None:
    monkeypatch.setenv("SCALEDOWN_API_KEY", KEY)


def _choosing(monkeypatch, name: str, arguments: str = "{}") -> dict:
    """`toolcall` answering with one call, and the record of what it was asked."""
    asked: dict = {}

    def toolcall(messages, tools, *, system=None):
        asked["names"] = [tool["function"]["name"] for tool in tools]
        asked["question"] = messages[-1]["content"]
        asked["system"] = system
        return {
            "id": "call_1",
            "type": "function",
            "function": {"name": name, "arguments": arguments},
        }

    monkeypatch.setattr(gateway_mod, "toolcall", toolcall)
    return asked


def _answering(monkeypatch, handler, *, answer: str | None = "An answer.") -> dict:
    """The named tool answering from `handler`, and the record of the summary."""
    monkeypatch.setitem(
        scaledown_tools.REGISTRY,
        "watchlist",
        dataclasses.replace(scaledown_tools.REGISTRY["watchlist"], handler=handler),
    )
    seen: dict = {}

    def summarize(text, *, max_tokens=1000):
        seen["text"] = text
        return answer

    monkeypatch.setattr(gateway_mod, "summarize", summarize)
    return seen


def _refuse(what: str):
    def refuse(*args, **kwargs):
        raise AssertionError(f"{what} was called and should not have been")

    return refuse


# --- No key, no call ---------------------------------------------------------


def test_without_a_key_the_answer_is_nothing_and_nothing_is_asked(client, monkeypatch):
    """The path the desk had before ScaleDown: an unconfigured desk answers
    nulls, not an error page, and no model is asked anything."""
    monkeypatch.setattr(gateway_mod, "toolcall", _refuse("toolcall"))
    monkeypatch.setattr(gateway_mod, "summarize", _refuse("summarize"))

    response = client.post("/api/scaledown/ask", json={"question": "how is the desk?"})

    assert response.status_code == 200
    assert response.json() == {
        "answer": None,
        "tool": None,
        "evidence": None,
        "latency_ms": 0.0,
    }


# --- One question, one tool, one answer --------------------------------------


def test_the_question_picks_one_tool_which_is_run_then_summarised(client, monkeypatch):
    _with_key(monkeypatch)
    asked = _choosing(monkeypatch, "watchlist")
    seen = _answering(monkeypatch, lambda args: "watchlist: AAPL | Apple | cheap")

    body = client.post(
        "/api/scaledown/ask", json={"question": "what is on my watchlist?"}
    ).json()

    assert body["answer"] == "An answer."
    assert body["tool"] == "watchlist"
    assert body["evidence"] == "watchlist: AAPL | Apple | cheap"
    assert isinstance(body["latency_ms"], float) and body["latency_ms"] >= 0.0
    assert asked["question"] == "what is on my watchlist?"
    assert sorted(asked["names"]) == sorted(scaledown_tools.REGISTRY)
    assert asked["system"], "the chooser is told the tools are read-only"
    assert "watchlist: AAPL | Apple | cheap" in seen["text"]
    assert scaledown_router.ASK_PROMPT in seen["text"]


def test_a_toolcall_that_returns_nothing_is_no_answer(client, monkeypatch):
    _with_key(monkeypatch)
    monkeypatch.setattr(gateway_mod, "toolcall", lambda *args, **kwargs: None)
    monkeypatch.setattr(gateway_mod, "summarize", _refuse("summarize"))

    body = client.post("/api/scaledown/ask", json={"question": "how is the desk?"}).json()

    assert body["answer"] is None
    assert body["tool"] is None
    assert body["evidence"] is None


def test_a_tool_that_is_not_in_the_registry_is_no_answer(client, monkeypatch):
    """A model naming an order path is refused by name, before anything runs
    and before the summarizer is paid for."""
    _with_key(monkeypatch)
    _choosing(monkeypatch, "place_order")
    monkeypatch.setattr(gateway_mod, "summarize", _refuse("summarize"))

    body = client.post("/api/scaledown/ask", json={"question": "buy 1 BTC"}).json()

    assert body["answer"] is None
    assert body["tool"] is None
    assert body["evidence"] is None


def test_arguments_the_schema_refuses_are_no_answer(client, monkeypatch):
    _with_key(monkeypatch)
    _choosing(monkeypatch, "watchlist", '{"nope": 1}')
    monkeypatch.setattr(gateway_mod, "summarize", _refuse("summarize"))

    body = client.post("/api/scaledown/ask", json={"question": "how is the desk?"}).json()

    assert body["tool"] is None and body["evidence"] is None


def test_a_summary_that_fails_answers_with_the_evidence_itself(client, monkeypatch):
    """A failed summary is not a failed question: the tool's own words are a
    reading, and a reading is what the answer falls back to."""
    _with_key(monkeypatch)
    _choosing(monkeypatch, "watchlist")
    _answering(monkeypatch, lambda args: "watchlist: AAPL | Apple", answer=None)

    body = client.post("/api/scaledown/ask", json={"question": "watchlist?"}).json()

    assert body["answer"] == "watchlist: AAPL | Apple"
    assert body["evidence"] == "watchlist: AAPL | Apple"


# --- The bound ---------------------------------------------------------------


def test_the_evidence_is_bounded_by_the_limit_the_question_asks(client, monkeypatch):
    _with_key(monkeypatch)
    _choosing(monkeypatch, "watchlist")
    _answering(monkeypatch, lambda args: "x" * 900, answer=None)

    body = client.post(
        "/api/scaledown/ask", json={"question": "watchlist?", "limit": 200}
    ).json()

    assert len(body["evidence"]) == 200
    assert len(body["answer"]) == 200


@pytest.mark.parametrize("limit", [0, 99, 4001])
def test_a_limit_outside_the_bound_is_refused_before_any_call(client, limit, monkeypatch):
    monkeypatch.setattr(gateway_mod, "toolcall", _refuse("toolcall"))
    response = client.post(
        "/api/scaledown/ask", json={"question": "watchlist?", "limit": limit}
    )
    assert response.status_code == 422


@pytest.mark.parametrize("question", ["", "   "])
def test_a_blank_question_is_refused(client, question):
    response = client.post("/api/scaledown/ask", json={"question": question})
    assert response.status_code == 422


# --- Nothing leaves but the answer -------------------------------------------


def test_the_answer_carries_no_key_and_no_prompt(client, monkeypatch):
    _with_key(monkeypatch)
    _choosing(monkeypatch, "watchlist")
    _answering(monkeypatch, lambda args: "watchlist: AAPL | Apple")

    text = client.post("/api/scaledown/ask", json={"question": "watchlist?"}).text

    assert KEY not in text
    assert scaledown_router.ASK_PROMPT not in text
    assert "watchlist: AAPL | Apple" in text, "the evidence is the point of the reply"


def test_the_ask_route_is_served_once(client):
    paths = [
        route.path
        for route in app.routes
        if getattr(route, "path", "").startswith("/api/scaledown/")
    ]
    assert paths.count("/api/scaledown/ask") == 1


# --- The key, read per call --------------------------------------------------


def test_a_key_exported_after_the_gateway_was_built_is_used_without_a_restart(monkeypatch):
    assert gateway_mod.enabled() is False
    _with_key(monkeypatch)
    assert gateway_mod.enabled() is True
    assert gateway_mod.default().api_key == KEY


def test_a_key_removed_turns_the_desk_off_on_the_next_question(monkeypatch):
    _with_key(monkeypatch)
    assert gateway_mod.enabled() is True
    monkeypatch.delenv("SCALEDOWN_API_KEY")
    assert gateway_mod.enabled() is False
    assert gateway_mod.default().api_key is None


def test_the_new_key_is_the_one_the_call_carries(tmp_path, monkeypatch):
    """`enabled()` saying yes is not enough: the request itself must carry the
    key that was exported, not the one the process started with."""
    db = tmp_path / "gateway.db"
    live = gateway_mod.Gateway(cache=Cache(db), metrics=Metrics(db), follows_env=True)
    monkeypatch.setattr(gateway_mod, "_DEFAULT", live)
    _with_key(monkeypatch)
    seen: list[str] = []

    def post(path, payload, api_key, timeout_s):
        seen.append(api_key)
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    monkeypatch.setattr(gateway_mod, "_post", post)

    assert gateway_mod.summarize("hello") == "ok"
    assert seen == [KEY]


def test_the_client_and_the_gateway_read_the_same_key(monkeypatch):
    assert scaledown_client.enabled() is False
    _with_key(monkeypatch)
    assert scaledown_client.enabled() is True
    assert gateway_mod.enabled() is True


def test_a_gateway_a_caller_built_keeps_its_own_key(tmp_path, monkeypatch):
    """Only the process's gateway follows the environment. A scratch gateway
    built with no key stays off whatever the reader has exported — which is
    what keeps `/status` saying "off" in a suite run on a configured desk."""
    db = tmp_path / "gateway.db"
    pinned = gateway_mod.Gateway(api_key=None, cache=Cache(db), metrics=Metrics(db))
    _with_key(monkeypatch)

    assert pinned.enabled is False
    pinned.sync_key()
    assert pinned.enabled is False
