"""Hard risk rails — evaluated before every paper/live action."""

import datetime as dt

from sqlalchemy import select

from trading.config import Settings

# Hard cap on total open notional as a fraction of equity (cross-bot).
MAX_GROSS_EXPOSURE_PCT = 2.0


class RiskManager:
    def __init__(self, settings: Settings | None = None):
        self.s = settings or Settings()

    def size_position(self, equity: float, confidence: float, stop_dist_pct: float) -> float:
        """Risk-based sizing scaled by calibrated confidence, capped by Kelly fraction."""
        base_risk = equity * self.s.risk_per_trade_risk_pct
        conf_scalar = max(0.5, min(confidence / 0.8, 1.25)) * self.s.kelly_fraction_cap / 0.25 * 0.5
        risk_amount = base_risk * conf_scalar
        notional = risk_amount / max(stop_dist_pct, 1e-6)
        cap = equity * self.s.risk_max_exposure_pct
        return round(min(notional, cap), 6)

    def daily_loss_breached(self, day_start_equity: float, equity_now: float) -> bool:
        if day_start_equity <= 0:
            return False
        return (equity_now - day_start_equity) / day_start_equity <= -self.s.risk_max_daily_loss_pct

    def kill_switch(self, peak_equity: float, equity_now: float) -> bool:
        if peak_equity <= 0:
            return False
        return (equity_now - peak_equity) / peak_equity <= -self.s.risk_killswitch_dd_pct

    @staticmethod
    def gross_exposure_ok(
        open_notional: float, equity: float, cap: float = MAX_GROSS_EXPOSURE_PCT
    ) -> bool:
        """Total open notional (plus any new entry) must stay within cap × equity."""
        if equity <= 0:
            return False
        return open_notional <= equity * cap

    @staticmethod
    def is_news_blackout(now: dt.datetime | None = None) -> bool:
        """Placeholder blackout around top-tier macro prints (FOMC/CPI/NFP at 12:30/13:30/14:00/18:00/19:00 UTC).

        Wired to a real calendar feed in F5.
        """
        now = now or dt.datetime.now(dt.UTC)
        for hh, mm in ((12, 30), (13, 30), (14, 0), (18, 0), (19, 0)):
            t = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
            if abs((now - t).total_seconds()) <= 120:
                return True
        return False


KILLSWITCH_ROW = "__killswitch"


def killswitch_state(session_factory) -> dict:
    """Read persisted kill-switch state (shared across API/worker processes)."""
    from trading.models import BotStatus

    session = session_factory()
    try:
        row = session.get(BotStatus, KILLSWITCH_ROW)
        return {"tripped": bool(row and row.running is False), "note": row.note if row else ""}
    finally:
        session.close()


def set_killswitch(session_factory, tripped: bool, note: str = "") -> dict:
    from trading.models import BotStatus

    session = session_factory()
    try:
        row = session.get(BotStatus, KILLSWITCH_ROW)
        if row is None:
            row = BotStatus(name=KILLSWITCH_ROW, running=True, mode="risk", note="")
            session.add(row)
        row.running = not tripped
        row.note = note or ("manual kill-switch " + ("ON" if tripped else "OFF"))
        session.commit()
        return {"tripped": tripped, "note": row.note}
    finally:
        session.close()


def reset_kill_state(session_factory, note: str = "") -> dict:
    """The deliberate operator un-kill (F-4 hole 2, 2026-11-27; extended to
    the desk kernel's per-bot latches 2026-11-28, negative-control defect 2):
    clears the manual `__killswitch` row AND every persisted drawdown-trip
    latch — the legacy paper engine's global `kill_tripped` and the desk
    kernel's per-bot `kill_tripped/<bot>` rows. One helper for all of them
    because un-killing only the manual row would leave the automatic trips
    latched in the kv store — a restart would silently re-kill the desk, and
    'I turned it off' would be a lie. The trip metadata (`kill_trip_meta`,
    `kill_trip_meta/<bot>`) is intentionally KEPT: it is the evidence of what
    the market did, not a state to erase — the reset clears the latch, never
    the record.

    The running desk observes the cleared latch at entry cadence (the
    kernel's kill_latch_check consult, trading/kernel.py) and releases
    WITHOUT a restart — same discipline as the paper engine's per-tick
    re-read. What the release means on the kernel path: the rail re-baselines
    its peak to the equity marked at that moment — the operator accepts the
    loss and grants a fresh risk budget from here (rails.py release_trip
    documents why; the legacy paper shape, where the peak survives and a
    still-underwater book re-trips within a tick, is the asymmetry this
    reset deliberately does not repeat).
    """
    from sqlalchemy import select as _select

    from trading.models import BotStatus, set_state

    out = set_killswitch(session_factory, False, note or "operator reset — kill state cleared")
    session = session_factory()
    try:
        # one sweep covers both families: the legacy global `kill_tripped`
        # row is the prefix of the per-bot `kill_tripped/<bot>` rows, and the
        # kv store keys on BotStatus names — a LIKE over the stored prefix
        # finds every latch a trip ever wrote, including bots the roster no
        # longer knows. `kill_trip_meta` rows cannot match: meta ≠ tripped
        # past the shared prefix.
        rows = session.execute(
            _select(BotStatus).where(BotStatus.name.like("__state_kill_tripped%"))
        ).scalars().all()
        cleared = []
        pending_resets = []
        from trading.models import get_state

        for row in rows:
            key = row.name[len("__state_"):]
            was_tripped = get_state(session, key) is True
            set_state(session, key, False)
            cleared.append(key)
            if not key.startswith("kill_tripped/"):
                continue
            bot = key[len("kill_tripped/"):]
            # watermark a real clear — or a latch that is already False
            # but never got its watermark (an earlier reset stopped
            # mid-sweep; without one, boot reconstruction restores the
            # pre-reset peak and re-trips the bot). A bot that already has
            # a reset is skipped: a fresh one would floor the rail peak at
            # now and grant a deeper loss budget it never earned.
            if was_tripped or get_state(session, f"kill_reset/{bot}") is None:
                pending_resets.append((key, bot))
        # the reset act itself becomes boot-visible evidence (2026-11-29,
        # defect D2): the boot reconstruction floors the rail peak at the
        # realized curve SINCE THE LAST RESET, and a desk that was stopped
        # at reset time never produced the kernel-observed `cleared` risk
        # event — this record is the only watermark that path has. Written
        # per slashed latch, keyed like the latch: `kill_reset/<bot>`.
        reset_wall_iso = dt.datetime.now(dt.UTC).isoformat()
        for _, bot in pending_resets:
            set_state(session, f"kill_reset/{bot}", {
                "reset_wall_iso": reset_wall_iso,
                "note": note,
            })
    finally:
        session.close()
    return {**out, "auto_trip_cleared": True, "latches_cleared": cleared}


def portfolio_equity(session, start: float, positions: list | None = None) -> float:
    """Equity = start + realized PnL + unrealized PnL of open positions.

    `positions` items are (side, qty, entry_price, mark_price) tuples or
    objects exposing those attrs; marks are computed by the caller (last
    close) so this stays pure.
    """
    from trading.models import Trade

    realized = sum(t.pnl for t in session.execute(select(Trade)).scalars())
    unrealized = 0.0
    for p in positions or []:
        side, qty, entry, mark = (
            (p.side, p.qty, p.entry_price, p.mark_price) if hasattr(p, "mark_price") else p
        )
        sign = 1 if side == "long" else -1
        unrealized += (mark - entry) * qty * sign
    return start + realized + unrealized


# --- pure volatility-scaled sizing (stdlib only, no DB) ---

def vol_scaled_size(equity, base_notional, atr_pct, target_atr) -> float:
    """Scale base notional by target/realised volatility. Pure, never raises.

    scale = target_atr / atr_pct, clamped to [0, 2.0]; result is
    base_notional * scale clamped to [0, equity]. Any invalid or
    non-positive input returns 0.0.
    """
    try:
        eq = float(equity)
        base = float(base_notional)
        cur = float(atr_pct)
        tgt = float(target_atr)
        if not (eq > 0) or not (base > 0) or not (cur > 0) or not (tgt > 0):
            return 0.0
        for v in (eq, base, cur, tgt):
            if v != v:  # NaN guard
                return 0.0
        scale = tgt / cur
        if scale != scale:  # NaN
            return 0.0
        scale = max(0.0, min(scale, 2.0))
        size = base * scale
        return max(0.0, min(size, eq))
    except Exception:
        return 0.0

# --- confidence-to-size mapping: quality over quantity (pure, never raises) ---

def quality_size_mult(confidence) -> float:
    """Map calibrated confidence -> size multiplier (convex, pure, never raises).

    Curve (monotone, convex kinks — shallow at low confidence, steep at high):
      conf < 0.60            -> 0.50x  (low-quality setups halved)
      0.60 <= conf <= 0.75   -> 0.75x -> 1.00x linear (slope ~1.67)
      0.75 <  conf <= 0.85   -> 1.00x -> 1.25x linear (slope 2.5, steeper)
      conf > 0.85            -> 1.25x  (capped reward for top quality)

    Output clamped to [0.4, 1.3]. Invalid / NaN / inf input returns 0.5.
    """
    try:
        c = float(confidence)
        if c != c or c in (float("inf"), float("-inf")):
            return 0.5
        if c < 0.6:
            m = 0.5
        elif c <= 0.75:
            m = 0.75 + (c - 0.6) / 0.15 * 0.25
        elif c <= 0.85:
            m = 1.0 + (c - 0.75) / 0.10 * 0.25
        else:
            m = 1.25
        return max(0.4, min(m, 1.3))
    except Exception:
        return 0.5
