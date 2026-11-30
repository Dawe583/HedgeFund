import pytest

from trading.risk import killswitch_state, set_killswitch


@pytest.fixture
def session_factory():
    from trading.models import init_schema, make_engine, make_session_factory

    engine = make_engine("sqlite://")
    init_schema(engine)
    return make_session_factory(engine)


def test_killswitch_persists_and_toggles(session_factory):
    set_killswitch(session_factory, True, note="test on")
    assert killswitch_state(session_factory)["tripped"] is True

    set_killswitch(session_factory, False)
    st = killswitch_state(session_factory)
    assert st["tripped"] is False
    assert "OFF" in st["note"]

def test_reset_kill_state_clears_every_trip_latch(session_factory):
    """The operator un-kill must cover BOTH latch families: the legacy
    paper engine's global `kill_tripped` row and the desk kernel's per-bot
    `kill_tripped/<bot>` rows — clearing only the manual switch would leave
    a restart to silently re-kill the desk. The trip META survives: the
    reset clears the latch, never the evidence."""
    from trading.models import get_state, set_state
    from trading.risk import reset_kill_state

    session = session_factory()
    try:
        set_state(session, "kill_tripped", True)
        set_state(session, "kill_tripped/randomctl-v1", True)
        set_state(session, "kill_tripped/scalp-v2", True)
        set_state(session, "kill_trip_meta/randomctl-v1", {"peak_equity": 1057.26, "drawdown_pct": 0.1238})
        # an unrelated kv row must be untouched — the sweep is scoped to latches
        set_state(session, "rails/randomctl-v1", {"equity": 926.34})
    finally:
        session.close()

    out = reset_kill_state(session_factory, note="operator reset test")
    assert out["tripped"] is False

    session = session_factory()
    try:
        assert get_state(session, "kill_tripped") is False
        assert get_state(session, "kill_tripped/randomctl-v1") is False
        assert get_state(session, "kill_tripped/scalp-v2") is False
        assert get_state(session, "kill_trip_meta/randomctl-v1") is not None, "the evidence is kept, the latch is cleared"
        assert get_state(session, "rails/randomctl-v1") == {"equity": 926.34}
    finally:
        session.close()


def test_manual_halt_check_reads_the_control_book(session_factory):
    """A venue with a separate book (Hyperliquid) must still answer the
    dashboard's kill-switch: the desk's halt check reads its own book AND
    the control db the API writes, so a row tripped only in the control
    db halts entries."""
    from trading.desk.node import DeskNode, DeskSpec
    from trading.bots.random_control_bot import RandomControl
    from trading.models import init_schema, make_engine, make_session_factory

    control_factory = session_factory
    book_engine = make_engine("sqlite://")
    init_schema(book_engine)
    book_factory = make_session_factory(book_engine)

    spec = DeskSpec(bot="randomctl-v1", symbol="XYZ", timeframe="1h", strategy_cls=RandomControl)
    desk = DeskNode(specs=[spec], session_factory=book_factory,
                    seed_history=lambda s, t: [], control_session_factory=control_factory)

    assert desk._manual_halt_check() is False
    set_killswitch(control_factory, True, note="test")
    assert desk._manual_halt_check() is True


def test_reset_watermarks_only_actually_tripped_latches(session_factory):
    """A re-arm must not re-floor an already-clear bot's peak: a fresh
    kill_reset watermark makes the boot reconstruction discard the peak
    and grants a deeper loss budget. A latch that is False but never got
    its watermark (a reset interrupted mid-sweep) still gets one, or the
    boot would restore the pre-reset peak and re-trip."""
    from trading.models import get_state, set_state
    from trading.risk import reset_kill_state

    session = session_factory()
    try:
        set_state(session, "kill_tripped/tripped-bot", True)
        set_state(session, "kill_tripped/already-clear", False)
        set_state(session, "kill_reset/already-clear", {"reset_wall_iso": "2026-01-01"})
        set_state(session, "kill_tripped/interrupted", False)  # cleared, watermark lost
    finally:
        session.close()

    reset_kill_state(session_factory, note="second un-kill")

    session = session_factory()
    try:
        assert get_state(session, "kill_reset/tripped-bot") is not None
        assert get_state(session, "kill_reset/already-clear") == {"reset_wall_iso": "2026-01-01"}
        assert get_state(session, "kill_reset/interrupted") is not None
    finally:
        session.close()


def test_failed_hl_sweep_leaves_the_shared_halt_on(tmp_path, monkeypatch):
    """The Hyperliquid sweep runs before the shared-halt reset, so its
    failure stops the endpoint before any clearance commits — the halt
    stays on rather than a cleared halt with no audit row."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.routers.trading import get_trading_db, router
    from trading.models import init_schema, make_engine, make_session_factory
    from trading.risk import killswitch_state, set_killswitch

    monkeypatch.setenv("TRADING_ENGINE_TOKEN", "test-write-token")
    # file-backed: an in-memory engine gives the client thread a different
    # database, so the schema check would 503 before the sweep runs
    engine = make_engine(f"sqlite:///{tmp_path}/trading.db")
    init_schema(engine)
    sf = make_session_factory(engine)

    def override():
        db = sf()
        try:
            yield db
        finally:
            db.close()

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_trading_db] = override
    c = TestClient(app, raise_server_exceptions=False)
    c.headers["Authorization"] = "Bearer test-write-token"

    set_killswitch(sf, True, note="halted")
    hl_dir = tmp_path / "hl"
    hl_dir.mkdir()
    (hl_dir / "desk.db").write_text("not sqlite")  # exists → sweep runs → fails
    monkeypatch.setattr("trading.desk.runner.hyperliquid_paper_dir", lambda: hl_dir)

    r = c.post("/api/trading/kill-switch", json={"enabled": False, "note": "re-arm"})
    # exactly 500: a schema-check failure is a 503 and would pass a looser
    # check without exercising the sweep
    assert r.status_code == 500
    assert killswitch_state(sf)["tripped"] is True


def test_reset_kill_state_without_any_trip_is_a_noop(session_factory):
    """A reset against a clean store must not invent latch rows — the latch
    keys exist only where a trip wrote them (the legacy engine reads its
    global key with a False default, so absence and cleared are the same
    answer there; the desk's tri-state consult depends on absence meaning
    'never persisted')."""
    from trading.models import get_state
    from trading.risk import reset_kill_state

    reset_kill_state(session_factory, note="nothing to clear")
    session = session_factory()
    try:
        assert get_state(session, "kill_tripped") is None
        assert get_state(session, "kill_tripped/never-tripped-bot") is None
    finally:
        session.close()
