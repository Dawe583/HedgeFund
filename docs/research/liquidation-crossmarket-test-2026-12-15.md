# Liquidation-sweep response and cross-market lead-lag — 2026-12-15

Two predeclared minute-scale hypotheses on the certified Hydromancer archive
(2026-08-20..2026-11-17), exploratory only: the archive has already been
inspected by earlier probes, so nothing here is confirmatory. The output
decides only whether a properly validated candidate on *future* data is worth
designing. No promotion, no tuning. Causal execution throughout: decision at
burst-minute close, entry at the first print strictly after the burst minute,
exit at the first print of the first active minute at or after the clock-time
horizon, 30-minute dedupe. Costs honestly layered: gross, then net of 8bps
roundtrip taker fee; spread is never measured (no book data) and applies as a
further 2bps roundtrip per 1bps of half-spread.

Reproduce: `cd backend && uv run --locked --group research python scripts/liquidation_and_crossmarket_test.py <archive dir>`

## H1 — liquidation-sweep response (expectation: reversion)

Minutes where liquidation-evidenced prints dominate the signed flow (liq signed
volume >= 50% of total signed magnitude, same sign, intensity z >= 1.0) are
followed by reversion, because forced flow is price-insensitive and ends when
the position closes.

Result: **not confirmed, and not tradeable either way.**

- Liquidation-dominated burst minutes are rare: buy-sweeps almost never reach
  dominance (n = 6-10 per market over 90 days), sell-sweeps n = 18-52. The
  strict-dominance sample is too small for inference at buy-sweep granularity.
- What little signal exists points the *opposite* way at short horizons:
  GOLD sell-sweeps continued down (-0.98bps at 1m, -6.35bps at 15m, t=-1.54),
  SILVER sell-sweeps -3.65bps at 1m (t=-1.93). That is continuation of the
  forced move, not reversion — though at these sample sizes it is not
  significant either.
- Nothing approaches the 8bps fee-only barrier even at the most favorable
  horizon.

## H2 — cross-market minute lead-lag (expectation: continuation)

Extreme signed-flow bursts in one market (|delta_z| >= 2.0, intensity z >= 1.0)
predict same-direction forward returns of the other two markets over 1-15
minutes (shared risk factor or cross-market information transmission).

Result: **empty.** Across all 12 directed pairs (n = 623-745 bursts each),
every gross reading sits within +/-0.9bps with |t| < 1.5 — noise around zero
against an 8bps fee-only barrier. No pair-direction-horizon cell shows
economically or statistically meaningful transmission at minute scale.

## Scoped reading

- These are negative results *in this sample* for two specific predeclared
  rule shapes. They do not prove the absence of all liquidation or
  cross-market structure; they rule out only economically large effects of
  these shapes at 1-15 minute horizons.
- Combined with the earlier bounded minute continuation test, three distinct
  minute-scale flow hypotheses (same-market continuation, liquidation-sweep
  reversion, cross-market transmission) are all empty within +/-1bps gross in
  these young xyz markets. The minute-scale simple-flow family is now well
  explored; further work in it would be mining already-inspected data.
- The legitimate next step, if any, is a structurally different mechanism
  predeclared and tested on uninspected future tape (the live capture
  accumulating now), not more probing of this archive.
