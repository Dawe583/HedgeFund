"""Suite-wide event-loop discipline for the kernel desk tests.

The failure this fixes, measured in the full-suite combination runs of
2026-11-26: nautilus's live TradingNode calls `asyncio.get_event_loop()` at
construction, pytest-asyncio (auto mode, backend/pyproject.toml) closes the
main thread's loop as its own lifecycle manages loops per async test, and
every sync test that builds a node after that point dies with 'No event
loop available in test environment' — a pytest-asyncio error about ITS
loop management, not about anything the test did. The failure was
ordering-dependent and load-scaled: which test died depended on where in
the alphabet the loop was consumed, never on the test's own content.

The fixture is autouse and function-scoped: every test starts with a fresh
loop as the main thread's current loop, the state plain asyncio guarantees
outside pytest-asyncio's management. Loops are deliberately NOT closed at
teardown: desk nodes run the kernel on daemon threads whose asyncio
internals may still reference the loop after the test body returns, and a
premature close trades the ordering flake for a 'Event loop is closed'
one. CPython warns about unclosed loops at interpreter exit; the
alternative is a flaky suite, and the warning carries no information the
suite doesn't already know.
"""

import asyncio

import pytest

from scaledown import gateway as scaledown_gateway


@pytest.fixture(autouse=True)
def _fresh_main_thread_loop():
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    yield
    asyncio.set_event_loop(None)


@pytest.fixture(autouse=True)
def _scaledown_is_off(monkeypatch, tmp_path):
    """No trading test may reach ScaleDown's paid API, whatever is exported.

    `tests/conftest.py` keeps this for the wealth tree; a conftest only reaches
    its own directory, so the trading tree needs its own. The gap was real: a
    `SCALEDOWN_API_KEY` exported in the shell reached `forecaster.py`'s
    fallback classify, the answer came back "flat", and two heuristic tests
    failed against a forecast no deterministic code had produced.

    The gateway is forgotten as well as the key deleted, because it reads its
    key once when it is built; and its file is pointed at the test's scratch
    directory, so no call log is written into the checkout."""
    monkeypatch.delenv("SCALEDOWN_API_KEY", raising=False)
    monkeypatch.setattr(scaledown_gateway, "_DEFAULT", None)
    monkeypatch.setenv("SCALEDOWN_GATEWAY_DB", str(tmp_path / "scaledown_gateway.db"))
