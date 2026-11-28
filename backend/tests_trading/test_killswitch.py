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
