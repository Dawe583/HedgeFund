"""RandomControl regression tests — the control's entire value proposition is
reproducibility: the draws must be pure functions of (seed, bar-open INSTANT),
so the schedule is identical across ingestion paths, restarts and engines.

The defect these tests pin (measured and documented in
docs/research/negative-control-first-load-2026-11-28.md, defect 1): the draw
key was `df.index.asi8` — the datetime64 STORAGE integer, whose magnitude
depends on the index's resolution unit, not on the instant. pandas 3 coerces
mixed-unit frames (seed rows as python datetimes + stream rows as ns
Timestamps — the desk's exact ingestion shape) to ns, while a REST-only frame
stays in µs, and the two domains produce entirely different uniforms for
identical bars: restart non-reproducibility, exactly what the control exists
to exclude. The fix keys the mix on epoch nanoseconds via `as_unit("ns")`.
"""

import numpy as np
import pandas as pd

from trading.bots.random_control_bot import RandomControl

#: The 2026-11-28 load run's tape instants: 2550 hourly bars, first entry
#: observed at stream position 35 — the pin below locks the ledger's keys.
TAPE_START = "2026-08-12 14:00"
TAPE_BARS = 2550


def _frame(unit: str, bars: int = TAPE_BARS, start: str = TAPE_START):
    """One tape instants, one unit domain. as_unit is the honest constructor:
    date_range's own default unit moved with pandas 3, so a test that relied
    on it would be measuring pandas, not the bot."""
    idx = pd.date_range(start, periods=bars, freq="1h", tz="UTC").as_unit(unit)
    assert idx.unit == unit
    return pd.DataFrame(index=idx)


def _mixed_desk_frame():
    """The desk's exact ingestion shape: seed rows as python datetimes (µs
    scalars) + stream rows as ns-keyed Timestamps. pandas 3 coerces the
    union to ns — the domain the first load run's ledger was keyed in."""
    base = pd.date_range(TAPE_START, periods=TAPE_BARS, freq="1h", tz="UTC")
    seed = [t.to_pydatetime() for t in base[:150]]
    stream = [pd.Timestamp(int(t.timestamp() * 1e9), unit="ns", tz="UTC") for t in base[150:]]
    idx = pd.DatetimeIndex(seed + stream)
    return pd.DataFrame(index=idx)


def _emissions(bot, df, lo, hi):
    """The signal schedule as a compact comparable: (frame row, side) for
    every non-None emission in rows [lo, hi)."""
    return [(i, sig.side) for i in range(lo, hi) if (sig := bot.signal(i, df)) is not None]


def test_draws_identical_across_datetime64_units():
    """THE regression test: the same instants in ns, µs, ms and s frames must
    produce digit-for-digit identical uniform draws. Before the fix the ns
    and µs domains differed by construction (asi8 ratio exactly 1000) and the
    schedules intersected only by accident."""
    bot = RandomControl()
    upto = TAPE_BARS - 1
    ref_u1, ref_u2 = bot._uniforms(_frame("ns"), upto)
    for unit in ("us", "ms", "s"):
        u1, u2 = bot._uniforms(_frame(unit), upto)
        assert np.array_equal(u1, ref_u1), f"hit draws diverge in {unit} domain"
        assert np.array_equal(u2, ref_u2), f"direction draws diverge in {unit} domain"


def test_signal_schedule_identical_across_units():
    """Unit invariance end to end through the renewal scan: identical
    emissions, identical rows, identical sides."""
    bot = RandomControl()
    ref = _emissions(bot, _frame("ns"), 150, 400)
    assert len(ref) > 0, "fixture tape must produce emissions — a silent schedule tests nothing"
    for unit in ("us", "ms", "s"):
        assert _emissions(bot, _frame(unit), 150, 400) == ref


def test_mixed_desk_frame_matches_pure_ns():
    """The desk's real ingestion shape (mixed scalar construction, coerced to
    ns by pandas 3) must produce the same schedule as a pure-ns frame — the
    exact property restart reproducibility stands on: post-restart the frame
    is µs-only until the first live bar, and the schedule must not move."""
    bot = RandomControl()
    mixed = _mixed_desk_frame()
    assert mixed.index.unit == "ns", "pandas 3 coercion is the fixture's premise"
    assert _emissions(bot, mixed, 150, 400) == _emissions(bot, _frame("ns"), 150, 400)


def test_draws_keyed_to_instant_not_frame_position():
    """A bar's draw must not depend on where in the frame the bar sits: the
    same instant in a longer and a shorter frame draws identically — the
    claim 'keyed to the timestamp, never to a position in any frame'."""
    bot = RandomControl()
    full = _frame("ns")
    late = _frame("ns", start="2026-09-01")  # overlapping suffix, shifted positions
    overlap = min(len(full), len(late))
    # rows len(full)-overlap .. end of the full frame are the late frame's rows
    u1_full, u2_full = bot._uniforms(full, len(full) - 1)
    u1_late, u2_late = bot._uniforms(late, len(late) - 1)
    # align by instant: the late frame's row j is instant TAPE_START + (j + shift)h
    shift = (late.index[0] - full.index[0]) // pd.Timedelta(hours=1)
    n = min(len(late), len(full) - shift)
    assert n > 100, "overlap must be substantial to pin anything"
    assert np.array_equal(u1_late[:n], u1_full[shift:shift + n])
    assert np.array_equal(u2_late[:n], u2_full[shift:shift + n])


def test_seed_tape_entry_positions_pin_the_ledger_keys():
    """The fixed key normalization is epoch-nanosecond — identical to what
    the ns-coerced desk frame produced during the 2026-11-28 load run. These
    stream positions are that run's observed entries, digit for digit from
    the verdict document; pinning them makes the regression test also a
    ledger-compatibility proof: the existing signals/trades rows do not need
    re-keying, their schedule is exactly what the repaired bot reproduces."""
    bot = RandomControl()
    entries = [(pos - 150, side) for pos, side in _emissions(bot, _frame("ns"), 150, 400) if side in ("long", "short")]
    assert entries == [(35, "long"), (106, "short"), (149, "long"), (220, "long")]


def test_two_instances_same_seed_same_signal():
    """Statelessness end to end: two fresh instances must agree bit for bit —
    the restart reproducibility claim at the object level."""
    df = _frame("ns")
    a, b = RandomControl(seed=42), RandomControl(seed=42)
    i = len(df) - 1
    sa, sb = a.signal(i, df), b.signal(i, df)
    assert (sa is None) == (sb is None)
    if sa is not None:
        assert sa.side == sb.side and sa.confidence == sb.confidence
