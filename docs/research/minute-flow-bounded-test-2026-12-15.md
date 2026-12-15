# Bounded minute-scale flow test — 2026-12-15

Paper research only. Exploratory measurement on already-inspected data:
nothing here is confirmatory, promotes nothing, and tunes nothing.

## The one predeclared hypothesis

Minutes with extreme signed-flow imbalance (|delta_z| >= 2.0 over a trailing
24h window of 1m signed volumes, trade intensity z >= 1.0, bursts
deduplicated within 30 minutes) are followed by continuation in the burst
direction over the next 1/5/15 minutes. One hypothesis, one threshold set,
three horizons — no sweep.

## Causal execution and cost honesty

- Decision uses only information up to the close of the burst minute.
- Entry is the first print strictly after the burst minute; exit is the
  first print of the first active minute at or after the clock-time horizon
  (quiet minutes shift fills later, never earlier — no lookahead anywhere).
- Costs are layered honestly: gross first, then net of the 8 bps roundtrip
  taker fee (4 bps/side worst-tier assumption). The archive has no book
  data, so the spread is never measured and never estimated from print
  dispersion: each 1 bps of half-spread per side would subtract a further
  2 bps roundtrip, stated as a scenario only.

## Results (90 days, 2026-08-20..11-17, certified tape)

Samples are large — 641-774 deduplicated bursts per market-direction.

| market | direction | 1m gross | 5m gross | 15m gross |
|---|---|---:|---:|---:|
| xyz:GOLD | buy | -0.06 (t=-0.3) | +0.04 (t=+0.1) | +0.91 (t=+1.4) |
| xyz:GOLD | sell | +0.11 (t=+0.6) | +0.17 (t=+0.4) | -0.04 (t=-0.1) |
| xyz:SILVER | buy | -0.08 (t=-0.2) | -0.67 (t=-0.9) | -0.73 (t=-0.6) |
| xyz:SILVER | sell | +0.38 (t=+1.3) | +0.06 (t=+0.1) | -0.39 (t=-0.4) |
| xyz:XYZ100 | buy | -0.15 (t=-0.9) | +0.01 (t=+0.0) | -0.47 (t=-0.7) |
| xyz:XYZ100 | sell | +0.04 (t=+0.2) | +0.01 (t=+0.0) | -0.17 (t=-0.3) |

All values in bps, direction-adjusted (positive = continuation). Every net
of fees figure is roughly -7 to -8.7 bps before any spread.

## Reading

Gross continuation is statistically and economically zero at every horizon
in every market: the largest single cell (+0.91 bps, t=1.4) is one of 18
comparisons and still sits 7 bps below the fee barrier alone. There is also
no systematic reversal — sell-burst minutes do not continue or revert. In
this sample, aggressive signed flow is priced in faster than any causal
minute-scale execution can capture, which is what an efficiently
market-made venue should look like.

Scoped precisely: this rules out a *large* minute-scale directional edge in
this sample for this signal shape. It says nothing about sub-minute
structure (untestable without book data and dominated by spread), cross-
market lead-lag at minute scale, or nonlinear/regime-conditional shapes —
each of those is a new hypothesis that would need its own predeclaration
and, for anything promising, validation on data that has not been inspected.

## Where this leaves the signed-flow program

Hourly scale: no convincing evidence of edge (PR #94). Minute scale: no
convincing evidence of edge (this measurement). The infrastructure both
measurements ran on — certified archival tape reconstruction, exact tick
execution, production certification — is hypothesis-independent and remains
the durable asset. The running live capture continues accumulating
forward evidence; any future candidate should be predeclared against it
rather than tuned on this archive.

Reproduction: `python backend/scripts/bounded_minute_flow_test.py <fills-cache-dir>`
over a cache written by `stage_xyz_fills_archive.py`'s `filt_<date>.parquet` files.
