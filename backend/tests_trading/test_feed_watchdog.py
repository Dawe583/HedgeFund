"""Feed watchdog verdict tests — the restart decision's truth table.

The watchdog exists because the 2026-11-26 soak measured a desk blind for
hours behind healthy-looking websocket reconnects: quotes flowing, klines
never closing, nothing acting. These tests pin the distinction the verdict
must hold: quotes alive + bars silent = restart (subscription death, local
and remediable); quotes silent + bars silent = no restart (partition,
unremediable); boot grace and timeout multipliers keep the honest windows
honest. Pure logic, no kernel — the kernel-side integration is the
QuoteBridge beat write, exercised wherever the live wiring boots.
"""

from types import SimpleNamespace

import pytest

from trading.desk import runner
from trading.desk.runner import QUOTE_ALIVE_S, feed_watchdog_verdict
from trading.desk.worker import FeedHealth


@pytest.mark.parametrize("starts", [False, True])
def test_runner_waits_for_trader_before_advertising_running(monkeypatch, starts):
    now = 0.0
    heartbeats = []
    handlers = {}
    trader = SimpleNamespace(is_running=False)
    worker = SimpleNamespace(alive=True)

    def join(timeout):
        nonlocal now
        if not worker.alive:
            return
        now += timeout
        if starts:
            if trader.is_running:
                handlers[runner.signal.SIGTERM](None, None)
            trader.is_running = True

    node = SimpleNamespace(
        run=lambda: None, trader=trader,
        stop=lambda: setattr(worker, "alive", False),
    )
    desk = SimpleNamespace(
        node=node, specs=[SimpleNamespace(bot="tradflow", symbol="xyz:GOLD", timeframe="1h")],
        frames={"tradflow": []}, rearm_open_positions=lambda: None,
    )
    worker.join = join
    worker.start = lambda: None
    worker.is_alive = lambda: worker.alive
    monkeypatch.setattr("trading.desk.worker.acquire_worker_lock", lambda _: object())
    monkeypatch.setattr(runner, "build_desk", lambda _: desk)
    monkeypatch.setattr(runner.signal, "signal", handlers.__setitem__)
    monkeypatch.setattr(runner.threading, "Thread", lambda **_: worker)
    monkeypatch.setattr(runner.time, "monotonic", lambda: now)
    monkeypatch.setattr(runner, "write_heartbeats", lambda _, running: heartbeats.append(running))
    monkeypatch.setattr(runner, "write_rail_snapshots", lambda _: None)
    monkeypatch.setattr(runner, "status_line", lambda *_: "STATUS {}")

    assert runner.main([]) == (0 if starts else 1)
    assert heartbeats == ([False, True, False] if starts else [False, False])
    assert not worker.alive


def _spec(bot="scalp"):
    return SimpleNamespace(bot=bot)


def _desk(
    *,
    stale_after=180.0,
    feed_health=None,
    quote_beats=None,
    instrument_ids=None,
):
    specs = [_spec()]
    return SimpleNamespace(
        specs=specs,
        feed_health=feed_health or {"scalp": FeedHealth(timeout_s=stale_after)},
        instrument_ids=instrument_ids or {"scalp": "BTCUSDT-PERP.BINANCE"},
        quote_beats=quote_beats,
    )


def test_no_quote_beats_no_verdict():
    """Replay/test wiring has no quotes at all — the watchdog must stay out
    of the way rather than read absence as death."""
    desk = _desk(quote_beats=None)
    assert feed_watchdog_verdict(desk, started_monotonic=0.0) is None
    desk2 = _desk(quote_beats={})
    assert feed_watchdog_verdict(desk2, started_monotonic=0.0) is None


def test_boot_grace_suppresses_verdict():
    """A fresh feed is legitimately stale until the first close; within one
    staleness timeout of boot the watchdog never fires, whatever it sees."""
    import time

    now = time.monotonic()
    desk = _desk(
        stale_after=180.0,
        quote_beats={"BTCUSDT-PERP.BINANCE": now},
    )
    # booted 60s ago — inside the 180s grace
    assert feed_watchdog_verdict(desk, started_monotonic=now - 60) is None


def test_partition_never_restarts():
    """Quotes silent with everything else: the wire is dead, restarting
    re-seeds into the same partition. The verdict must stay None even when
    bars have been silent far past the restart threshold."""
    import time

    now = time.monotonic()
    health = FeedHealth(timeout_s=180.0)
    health.beat()  # one bar long ago, then silence
    health._last_beat = now - 7200  # two hours of bar silence
    desk = _desk(
        feed_health={"scalp": health},
        quote_beats={"BTCUSDT-PERP.BINANCE": now - 600},  # quotes dead too
    )
    assert feed_watchdog_verdict(desk, started_monotonic=now - 7300) is None


def test_subscription_death_shape_restarts():
    """The soak's failure: bars silent for hours, quotes flowing seconds ago.
    The verdict names the bot and carries the evidence."""
    import time

    now = time.monotonic()
    health = FeedHealth(timeout_s=180.0)
    health.beat()
    health._last_beat = now - 7200
    desk = _desk(
        feed_health={"scalp": health},
        quote_beats={"BTCUSDT-PERP.BINANCE": now - 2},
    )
    verdict = feed_watchdog_verdict(desk, started_monotonic=now - 7300)
    assert verdict is not None
    assert verdict["bot"] == "scalp"
    assert verdict["bars_silent_s"] > 7000
    assert verdict["last_quote_s"] < 5


def test_threshold_not_tripped_inside_double_timeout():
    """Silence shorter than 2x the staleness timeout is the honest recovery
    window — reconnects and backfills legitimately cost minutes on fast
    tapes, hours on slow ones."""
    import time

    now = time.monotonic()
    health = FeedHealth(timeout_s=180.0)
    health.beat()
    health._last_beat = now - 300  # 300s < 2x180s
    desk = _desk(
        feed_health={"scalp": health},
        quote_beats={"BTCUSDT-PERP.BINANCE": now - 1},
    )
    assert feed_watchdog_verdict(desk, started_monotonic=now - 400) is None


def test_never_delivered_feed_measured_from_boot():
    """A feed that never closed a bar reads silence from boot, not infinity —
    infinity would fire the instant the boot grace ends."""
    import time

    now = time.monotonic()
    health = FeedHealth(timeout_s=180.0)  # never beaten
    desk = _desk(
        feed_health={"scalp": health},
        quote_beats={"BTCUSDT-PERP.BINANCE": now - 1},
    )
    # 200s after boot: past grace, but silence measured from boot is
    # 200s < 360s (2x timeout) — no verdict
    assert feed_watchdog_verdict(desk, started_monotonic=now - 200) is None
    # 400s after boot: silence 400s > 360s — the never-delivered kline
    # subscription IS the vendor failure shape; verdict fires
    verdict = feed_watchdog_verdict(desk, started_monotonic=now - 400)
    assert verdict is not None


def test_quote_liveness_window_boundary():
    """A quote beat older than QUOTE_ALIVE_S reads as a dead wire — the
    liveness evidence must be fresh, stale evidence is no evidence."""
    import time

    now = time.monotonic()
    health = FeedHealth(timeout_s=180.0)
    health.beat()
    health._last_beat = now - 7200
    desk = _desk(
        feed_health={"scalp": health},
        quote_beats={"BTCUSDT-PERP.BINANCE": now - QUOTE_ALIVE_S - 1},
    )
    assert feed_watchdog_verdict(desk, started_monotonic=now - 7300) is None


def test_mixed_timeframes_do_not_restart_a_healthy_slower_stream(monkeypatch):
    now = 20_000.0
    monkeypatch.setattr("trading.desk.runner.time.monotonic", lambda: now)
    fast = FeedHealth(timeout_s=120.0, clock=lambda: now)
    slow = FeedHealth(timeout_s=5_400.0, clock=lambda: now)
    fast.beat()
    instrument = "BTCUSDT-PERP.BINANCE"
    desk = _desk(
        feed_health={"fast": fast, "slow": slow},
        instrument_ids={"fast": instrument, "slow": instrument}, quote_beats={instrument: now},
    )
    desk.specs = [_spec("fast"), _spec("slow")]
    assert feed_watchdog_verdict(desk, started_monotonic=now - 900) is None
    assert feed_watchdog_verdict(desk, started_monotonic=now - 8_000) is None

    verdict = feed_watchdog_verdict(desk, started_monotonic=now - 11_000)
    assert verdict and verdict["bot"] == "slow"
    assert verdict["stale_after_s"] == 5_400.0

    fast._last_beat = now - 300
    verdict = feed_watchdog_verdict(desk, started_monotonic=now - 900)
    assert verdict and verdict["bot"] == "fast"
    assert verdict["stale_after_s"] == 120.0


def test_stale_for_semantics():
    """The duration primitive the verdict consumes: never-beaten is inf,
    beaten is elapsed wall time."""
    health = FeedHealth(timeout_s=10.0)
    assert health.stale_for() == float("inf")
    assert health.stale() is True
    health.beat()
    assert health.stale_for() < 1.0
    assert health.stale() is False
