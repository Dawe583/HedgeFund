"""Cost curve v1 — slippage as a function of the bar, not a flat rate.

Flat 2bps silently decides life and death for intraday families (90-day
plan, weeks 7-8): a mean-reversion entry earning 15bps of edge pays a
fixed 4bps round trip regardless of whether it filled in a dead-quiet
or a panic bar. Reality has a shape, and the shape is knowable from the
bar itself:

    slip_bps(bar) = slippage_bps  +  COST_RANGE_COEF * (high - low) / close * 10_000
                    ────────────     ──────────────────────────────────────────────
                    spread+taker     volatility-scaled impact proxy, capped

- The flat term stays: Binance taker is ~4-5bps round trip of fees already
  modeled separately — the flat slippage floor is the half-spread and the
  minimum marketable-order cost, present in every bar however quiet.
- The range term: a bar's (high - low) / close is the only honest liquidity
  stress signal a candle carries. At the desk's sizes (hundreds of dollars
  of notional against Binance depth) participation is negligible and true
  impact is a rounding error — the term therefore proxies SPREAD STRESS,
  not impact: in quiet bars the effective half-spread is a bp or two, in
  a 1% range bar it is several, in a panic it is whatever the panic costs.
  The coefficient is an ASSUMPTION, declared here — no fill data exists
  anywhere in the program to fit it, and none can: paper fills are model
  fills by construction. The value is pessimistic by design because the
  gate's job is killing false edges; an edge that survives pessimistic
  costs is worth believing, and the pessimism is documented rather than
  hidden in a flat rate nobody could see.
- Cap: slippage never exceeds 25bps one way. A cost model that can charge
  more than the edge ever was becomes the strategy, and the measurement
  stops meaning anything.
- Participation vs volume is deliberately ABSENT in v1: sizing is a
  fraction of equity regardless of volume, so a participation term would
  be a constant in disguise pretending to be a measurement. The v2 hook
  is volume-aware sizing, not volume-aware costs on volume-blind sizing.

Every consumer applies the curve per-fill on the bar that filled — entry
cost on the entry bar, exit cost on the exit bar: a panic exit costs what
a panic costs, which is the entire point. Rows measured before this
module carry the flat model; the reconstruction's provenance (engine
version / config hash) already separates the eras, and the sweep ledger's
reasons name the cost model from the first row that uses it.

Measured, beside modeled. Everything above is an ASSUMPTION — no fill data
exists to fit it. A real BBO is an OBSERVATION, so the two are never mixed:
`measured_half_spread_bps` reads a quote and `fill_cost_breakdown` reports
fee, modeled slippage and measured half-spread side by side with a signed
gap. Where no honest quote exists the measured fields are None, never 0:
"execution was free" is a claim, a missing or crossed book is an absence,
and a report that confuses them lies in the direction that flatters the
strategy.
"""

from __future__ import annotations

import math

# declared assumption, not a fit — see the module docstring
COST_RANGE_COEF = 0.2
SLIPPAGE_CAP_BPS = 25.0


def bar_slippage_bps(high: float, low: float, close: float, flat_bps: float) -> float:
    """One-way slippage in basis points for a fill inside the given bar.

    Degenerate bars (zero close, inverted range, missing values) fall back
    to the flat floor: a cost model never invents data, it degrades to the
    assumption it replaces."""
    try:
        hi, lo, cl = float(high), float(low), float(close)
        flat = float(flat_bps)
    except (TypeError, ValueError):
        return float(flat_bps)
    import math
    if cl <= 0 or math.isnan(hi) or math.isnan(lo) or math.isnan(cl):
        return flat
    rng = max(hi - lo, 0.0) / cl
    return min(flat + COST_RANGE_COEF * rng * 10_000, SLIPPAGE_CAP_BPS)


def apply_slippage(price: float, side: str, is_entry: bool, slip_bps: float) -> float:
    """The directional application — buyer pays up, seller receives down.
    side is the POSITION side; entry pays against it, exit with it."""
    s = slip_bps / 10_000
    adverse = (side == "long") == is_entry
    return price * (1 + s) if adverse else price * (1 - s)


def measured_half_spread_bps(bid: float | None, ask: float | None) -> float | None:
    """Half the quoted spread of a real BBO, in bps — the measured twin of
    the flat floor in `bar_slippage_bps`, read off the book instead of
    assumed.

    Half the spread is what a marketable order pays to cross, expressed
    against the mid it actually faces:

        ((ask - bid) / 2) / mid * 10_000  ==  (ask - bid) / mid * 5_000

    None — NEVER 0 — for a missing, non-finite, non-positive or crossed
    book. Zero means "this fill crossed for free", which is a measurement
    no broken quote is entitled to make; None says unmeasured and stays
    visible in every consumer. A locked book (bid == ask) is a genuine
    zero and returns 0.0.
    """
    try:
        b, a = float(bid), float(ask)  # type: ignore[arg-type]
    except (TypeError, ValueError):  # None or unconvertible — no quote at all
        return None
    if not (math.isfinite(b) and math.isfinite(a)) or b <= 0 or a <= 0 or b > a:
        return None
    return (a - b) / ((b + a) / 2) * 5_000


def fill_cost_breakdown(
    fee_bps: float,
    modeled_slip_bps: float,
    bid: float | None = None,
    ask: float | None = None,
) -> dict:
    """One fill's cost, split into what was assumed and what was measured.

    All values are per-fill and one-way, matching the two terms the engine
    already charges (`fee_pct` per side, `bar_slippage_bps` per bar) — no
    doubling, no unit conversion, so the comparison is like with like.

    - `total_modeled_bps` = fee + modeled slippage: the cost the gate
      actually charges today, assumption and all.
    - `total_measured_bps` = fee + measured half-spread, or None when no
      honest quote exists. The modeled slip term is REPLACED by the
      measured one, not added to it — charging both would double-count the
      same spread.
    - `spread_gap_bps` = measured - modeled, signed on purpose: negative
      means the model over-charged (the safe direction for a gate that
      kills false edges), positive means the model under-charged and the
      real book is worse than the backtest believed.

    A non-finite fee or slip raises: a NaN fee would poison every total
    downstream, and a breakdown that can silently go NaN is worse than no
    breakdown.
    """
    fee, slip = float(fee_bps), float(modeled_slip_bps)
    if not (math.isfinite(fee) and math.isfinite(slip)):
        raise ValueError("fee_bps and modeled_slip_bps must be finite")
    measured = measured_half_spread_bps(bid, ask)
    return {
        "fee_bps": fee,
        "modeled_slip_bps": slip,
        "measured_half_spread_bps": measured,
        "spread_gap_bps": None if measured is None else measured - slip,
        "total_modeled_bps": fee + slip,
        "total_measured_bps": None if measured is None else fee + measured,
    }
