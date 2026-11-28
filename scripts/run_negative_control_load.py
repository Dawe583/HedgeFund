"""The negative control's first load run — the operational plane under load,
measured against expectations known by construction.

Why this exists: the desk's operational plane (veto tape, divergence
measurement, reconciliation, lifecycle transitions) never ran under its
intended load because the roster was empty until the control registered.
A 1h control on a live websocket tape yields ~1 candidate decision per day
of wall clock — no time-boxed run can exercise anything. This script
therefore compresses the tape, NOT the engine: REAL Binance 1h klines with
their TRUE timestamps feed the SAME unmodified kernel machinery the
production desk runs (trading/desk/node.py — the live DataEngine path, the
sandbox matching engine, the harness, every provenance write) through
trading/desk/replay.py, the seam the M3 integration tests already use. Bars
travel `DataEngine.process`, exactly as in production; what differs from
production is only WHERE bars come from (fetched history instead of the
websocket) and WHEN they arrive (milliseconds apart instead of an hour).
Everything the measurement reads — signals, trades, vetoes, divergence
numbers, risk_events — is written by the same code paths production writes
them with.

What is therefore NOT measured here, stated plainly: websocket reconnection
and subscription death, REST backfill of connect-window gaps, wall-clock
feed staleness, the feed watchdog. Those are live-feed properties; the soak
(docs/research/soak-2026-11-26.md) owns them. This run owns the decision
plane: entry sizing, the rails, the veto tape, divergence accounting, the
signal/trade/equity ledgers — under a flow whose truth is known in advance.

What the script does, exactly:

1. Resolves the roster from the registry (runner.resolve_roster_specs — the
   boot contract production uses; the run fails loudly if the control is
   not registered).
2. Fetches real BTCUSDT 1h klines (binance USDT-M public REST), seeds the
   frame with the first --seed-bars (production warm-up shape), streams the
   rest through the replay feeder, quiescence-gated so the tape never
   outruns the async command chain (time compression must not reorder
   executions — replay.py documents why).
3. Mid-run, performs the kill-switch DRILL through the operator write path
   (BotStatus row + risk_events audit row, same discipline as
   app/routers/trading.py): ON for a window of bars deliberately PLACED to
   cover the largest number of kernel-flat entry attempts the control's
   deterministic schedule produces, then OFF with the mandatory operator
   note. The placement is computed from the control's published draws — a
   measurement design choice, recorded in the output, not hidden state.
4. Stops the node, writes final heartbeats/rail snapshots, and prints one
   JSON line with the run facts; the verdict document reads the DB.

Usage:
    python3 scripts/run_negative_control_load.py \
        [--db sqlite:////path/to/data.db] [--data-dir path] \
        [--stream-bars 2400] [--seed-bars 150] [--wall-cap-s 900]

Default db is the configured app database — NOTE the config default
resolves relative to the CHECKOUT the code runs from; pass --db with the
canonical absolute path when running from a worktree.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

log = logging.getLogger("run_negative_control_load")


def _flat_hit_positions(timeframe: str, open_times, seed_bars: int, p_entry: float, hold_bars: int, seed: int) -> list[int]:
    """The control's kernel-flat entry-attempt positions within the STREAM,
    computed from the bot's own published draws (RandomControl._uniforms) —
    the schedule is deterministic in (seed, bar-open timestamps), so the
    drill placement is arithmetic, never a peek at outcomes. 'kernel-flat'
    mirrors the renewal reconstruction the bot itself runs: a hit while the
    schedule holds a position is an in_position non-event, not an entry
    attempt. Positions are STREAM-relative (bar i of the stream = frame
    position seed_bars + i)."""
    import pandas as pd

    from trading.bots.random_control_bot import RandomControl

    idx = pd.DatetimeIndex([pd.Timestamp(t) for t in open_times], tz="UTC")

    class _DF:
        pass

    df = _DF()
    df.index = idx
    bot = RandomControl(seed=seed)
    # one vectorized pass over the whole frame: the draws are pure functions
    # of (seed, bar-open timestamp), so u1[j] is position-independent
    u1, _ = bot._uniforms(df, len(idx) - 1)
    hits: list[int] = []
    in_pos = False
    expiry = -1
    # scan over GLOBAL frame positions — the bot sees seed+stream as one frame
    for j in range(len(idx)):
        if in_pos and j >= expiry:
            in_pos = False
            continue
        if in_pos:
            continue
        if u1[j] < p_entry:
            in_pos = True
            expiry = j + hold_bars
            if j >= seed_bars:
                hits.append(j - seed_bars)  # stream-relative position
    return hits


def _best_window(hits: list[int], width: int, stream_len: int) -> int:
    """Stream-relative start of the width-window covering the most hits —
    the measurement maximizes veto evidence, honestly declared."""
    if not hits:
        return min(stream_len // 3, max(stream_len - width, 0))
    best_start, best_count = 0, -1
    for start in range(0, max(stream_len - width, 0) + 1):
        count = sum(1 for h in hits if start <= h < start + width)
        if count > best_count:
            best_start, best_count = start, count
    return best_start


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="run_negative_control_load")
    p.add_argument("--db", default=None, help="SQLAlchemy url (default: configured database_url)")
    p.add_argument("--data-dir", default=None, help="worker-lock/halt-sentinel dir (default: configured data_dir)")
    p.add_argument("--seed-bars", type=int, default=150, help="warm-up bars seeded before streaming (production shape)")
    p.add_argument("--stream-bars", type=int, default=2400, help="max bars streamed through the replay feeder")
    p.add_argument("--wall-cap-s", type=float, default=900.0, help="hard wall-clock cap; emission stops there regardless")
    p.add_argument("--interval-ms", type=int, default=5, help="replay emission interval")
    p.add_argument("--drill-window", type=int, default=180, help="kill-switch ON window in bars")
    args = p.parse_args(argv)

    logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(levelname)s %(name)s %(message)s")

    import datetime as dt

    import pandas as pd

    from trading.config import get_settings
    from trading.desk.binance_history import fetch_klines_range
    from trading.desk.node import DeskNode
    from trading.desk.replay import ReplayFeeder
    from trading.desk.runner import resolve_roster_specs, write_heartbeats, write_rail_snapshots
    from trading.desk.worker import acquire_worker_lock
    from trading.kernel import build_bars
    from trading.models import BotStatus, RiskEvent, init_schema, make_engine, make_session_factory

    settings = get_settings()
    db_url = args.db or settings.database_url
    data_dir = Path(args.data_dir) if args.data_dir else Path(settings.data_dir)

    # the single-worker guard is the production discipline: this process IS
    # a desk against the target database, and two desks trading one book is
    # double sizing. Same lock the live runner takes.
    lock = acquire_worker_lock(data_dir)
    if lock is None:
        print(json.dumps({"error": f"another desk worker holds the flock in {data_dir} — refusing to run a second book"}))
        return 2

    engine = make_engine(db_url)
    init_schema(engine)
    session_factory = make_session_factory(engine)

    # ---- roster: the boot contract, production's own resolution path ----
    specs = resolve_roster_specs(session_factory)
    if not specs:
        print(json.dumps({"error": "roster empty — register the control first (scripts/register_negative_control.py)"}))
        return 1
    control_specs = [s for s in specs if s.bot.startswith("randomctl")]
    if not control_specs:
        print(json.dumps({"error": f"roster resolves but holds no control: {[s.bot for s in specs]} — refusing to measure an uncontrolled book"}))
        return 1
    roster_facts = [
        {"bot": s.bot, "symbol": s.symbol, "timeframe": s.timeframe, "params": s.strategy_params}
        for s in specs
    ]

    # ---- tape: real binance 1h klines, true timestamps, forming bar dropped ----
    need = args.seed_bars + args.stream_bars
    end = dt.datetime.now(dt.UTC) - dt.timedelta(hours=2)  # strictly before the forming bar
    start = end - dt.timedelta(hours=need + 48)  # slack: gaps cost coverage, not correctness
    rows = fetch_klines_range("BTCUSDT", "1h", start, end)
    # drop any still-forming tail: strictly-closed bars only, the seed contract
    interval = dt.timedelta(hours=1)
    now = dt.datetime.now(dt.UTC)
    rows = [r for r in rows if now - r["open_time"] >= interval]
    if len(rows) < need:
        print(json.dumps({"error": f"tape too short: {len(rows)} closed bars < {need} needed"}))
        return 1
    tape = rows[:need]
    seed_rows, stream_rows = tape[: args.seed_bars], tape[args.seed_bars :]

    # ---- drill placement: cover the most kernel-flat entry attempts ----
    control_params = control_specs[0].strategy_params
    seed = int(control_params.get("seed", 42))
    hits = _flat_hit_positions("1h", [r["open_time"] for r in tape], args.seed_bars, 1.0 / 24.0, 24, seed)
    drill_start = _best_window(hits, args.drill_window, len(stream_rows))
    drill_end = drill_start + args.drill_window
    covered = [h for h in hits if drill_start <= h < drill_end]

    # ---- desk: the production node, sandbox-only wiring (tests' shape) ----
    desk = DeskNode(
        specs=specs,
        session_factory=session_factory,
        seed_history=lambda s, t: seed_rows,
        feed_stale_after_s=args.wall_cap_s + 3600,  # replay compresses wall time; staleness is a live-feed property, see module docstring
    )
    desk.build()

    stream_df = pd.DataFrame(
        {
            "open": [r["open"] for r in stream_rows],
            "high": [r["high"] for r in stream_rows],
            "low": [r["low"] for r in stream_rows],
            "close": [r["close"] for r in stream_rows],
            "volume": [r["volume"] for r in stream_rows],
        },
        index=pd.DatetimeIndex([pd.Timestamp(r["open_time"]) for r in stream_rows], tz="UTC"),
    )
    instrument = desk.instruments[specs[0].bot]
    bars = build_bars(stream_df, instrument, specs[0].timeframe)

    bot0 = specs[0].bot
    feeder = ReplayFeeder(
        bars=bars,
        instrument=instrument,
        interval_ms=args.interval_ms,
        quiescence=lambda: (
            desk._strategy_for(bot0)._k + 1 >= feeder.emitted and desk.states[bot0].order_chain_drained()
        ),
    )
    desk.node.trader.add_actor(feeder)

    # ---- the drill write path: the operator surface's exact discipline ----
    def write_kill_switch(enabled: bool, note: str, actor: str) -> None:
        session = session_factory()
        try:
            ks_row = session.get(BotStatus, "__killswitch")
            if ks_row is None:
                ks_row = BotStatus(name="__killswitch", running=True, mode="risk", note="")
                session.add(ks_row)
            ks_row.running = not enabled
            ks_row.note = note
            session.add(
                RiskEvent(
                    bot="__control__",
                    symbol="",
                    rail="manual_killswitch",
                    decision="tripped" if enabled else "cleared",
                    inputs_json=json.dumps({"actor": actor, "note": note, "direction": "on" if enabled else "off"}),
                )
            )
            session.commit()
        finally:
            session.close()

    t = threading.Thread(target=desk.node.run, daemon=True, name="desk-node")
    t.start()
    write_heartbeats(desk, running=True)
    write_rail_snapshots(desk)

    started = time.monotonic()
    drill_on_at = drill_off_at = None
    last_snap = time.monotonic()
    stop_reason = "bars_exhausted"
    emitted_at_drill_end = None
    while True:
        time.sleep(0.25)
        elapsed = time.monotonic() - started
        emitted = feeder.emitted
        if drill_on_at is None and emitted >= drill_start and drill_start < len(stream_rows):
            drill_on_at = time.monotonic()
            write_kill_switch(True, "load-run drill — measuring veto tape against the control's known-flat entries", "negative-control-load-run")
            log.warning("kill-switch ON (drill) at emitted=%d", emitted)
        if drill_on_at is not None and drill_off_at is None and emitted >= drill_end:
            drill_off_at = time.monotonic()
            emitted_at_drill_end = emitted
            write_kill_switch(False, "drill complete — veto tape evidence collected, re-arming", "negative-control-load-run")
            log.warning("kill-switch OFF (drill) at emitted=%d", emitted)
        if time.monotonic() - last_snap >= 60:
            last_snap = time.monotonic()
            write_heartbeats(desk, running=True)
            write_rail_snapshots(desk)
        done = (
            emitted >= len(bars)
            and desk._strategy_for(bot0)._k + 1 >= len(bars)
            and desk.states[bot0].order_chain_drained()
        )
        if done:
            break
        if elapsed >= args.wall_cap_s:
            stop_reason = "wall_cap"
            break
        if not t.is_alive():
            stop_reason = "node_died"
            break

    # the drill never leaves the switch thrown: an aborted run still re-arms
    if drill_on_at is not None and drill_off_at is None:
        write_kill_switch(False, "run ended mid-drill — re-arming, the switch never outlives its measurement", "negative-control-load-run")

    try:
        desk.node.stop()
    except Exception:
        log.exception("node stop raised")
    t.join(timeout=30)
    write_heartbeats(desk, running=False)
    write_rail_snapshots(desk)

    strat = desk._strategy_for(bot0)
    frame = desk.frames[bot0]
    out = {
        "run": {
            "db": db_url,
            "tape": {
                "source": "binance USDT-M futures REST klines (real, true timestamps)",
                "symbol": "BTCUSDT",
                "timeframe": "1h",
                "first_bar": str(tape[0]["open_time"]),
                "last_bar": str(tape[-1]["open_time"]),
                "seed_bars": args.seed_bars,
                "stream_bars_available": len(stream_rows),
            },
            "roster": roster_facts,
            "drill": {
                "on_at_stream_bar": drill_start,
                "off_at_stream_bar": drill_end,
                "flat_hit_positions_covered": covered,
                "all_flat_hit_positions": hits,
                "drill_on_wall": drill_on_at is not None,
                "drill_off_wall": drill_off_at is not None,
            },
            "emitted": feeder.emitted,
            "bars_processed": strat._k + 1,
            "frame_rows": len(frame),
            "missed_bars": frame.missed_bars,
            "backfilled_bars": frame.backfilled_bars,
            "wall_s": round(time.monotonic() - started, 1),
            "stop_reason": stop_reason,
        }
    }
    print("LOADRUN " + json.dumps(out, default=str))
    engine.dispose()
    return 0 if stop_reason != "node_died" else 1


if __name__ == "__main__":
    sys.exit(main())
