# TradFlow first real-data validation — 2026-12-15

Paper research only. No live trading, promotion, Pi deployment, or sealed
portfolio-holdout read.

## Data

First validation of the TradFlow engine on real signed order flow: 90 days
(2026-08-20 through 2026-11-17) of certified archival HIP-3 tape for
`xyz:GOLD`, `xyz:SILVER`, `xyz:XYZ100`, staged with
`scripts/stage_xyz_fills_archive.py` (PR #93). Signed coverage is a measured
1.00 on every non-empty hourly bar — the engine's mandatory input is fully
satisfied for the first time. Execution in the harness used the certified
tick tape itself (`execution_stream.mode = certified_ticks`; e.g. 3,579,261
trade ticks for SILVER), so protective exits and entries were priced on real
prints, not candle closes. Venue funding was ingested for the full window
(`funding_events` 2160 per market).

## Validation verdicts (fixed rules, never fitted to this data)

| market | trades | verdict | observed Sharpe | bootstrap CI low | prob. positive | holdout trades |
|---|---:|---|---:|---:|---:|---:|
| xyz:GOLD | 6 | rejected | 0.372 | -3.413 | 0.594 | 0 |
| xyz:SILVER | 3 | rejected | 1.719 | -2.733 | 0.811 | 1 |
| xyz:XYZ100 | 3 | rejected | -3.408 | -4.886 | 0.047 | 1 |

All three fail first on the 30-trade statistical floor — the engine fired
only 3-6 times in 2,160 hourly bars, and the untouched holdout tail
(2026-10-31..11-17) contains 0-1 trades per market. Minimum detectable
Sharpe at these sample sizes is 4.1-4.7 — far above any realistic
microstructure edge — so even the sign of the few-trade results is noise,
not evidence.

The full-window tape certification underneath these runs passed on every
market: 2,160/2,160 bars certified, 1,909,415 (GOLD) / 3,579,261 (SILVER) /
4,471,253 (XYZ100) signed events reconciled exactly, liquidation exemptions
exactly accounted (20/44/11 bars respectively). The validation therefore
measured the engine on complete real signed flow with exact tick execution —
its failure is the engine's, not the data's.

## Why the engine barely fires

Skip-reason scan over all 2,160 bars per market, both modes:

- `signed_coverage` is 1.00 everywhere — not the bottleneck.
- ~500/2160 bars lack `trade_intensity_z` (dead/zero-volume hours in the
  young xyz markets plus the 96-bar z-score warmup — structural, not a bug).
- `low_intensity` removes ~1,400 more: the `intensity_z_min` 1.5 gate is the
  top few percent of bars by design.
- When intensity is high, directional agreement (`no_absorption` /
  `no_continuation`) is usually present — so the frequency bottleneck is the
  intensity gate combined with 1h bars, not the directional logic.

The fixed rules as written are structurally untestable at hourly frequency:
a few trades per quarter can never reach statistical significance within
the age of these markets.

## Decisive measurement: is there flow edge at all? (exploratory)

`scripts/flow_edge_probe.py` measures forward returns conditional on flow
bursts across 72 market/threshold/direction/horizon combinations — a
hypothesis-generating measurement, not a validation. Findings:

- **Continuation finds no support at 1h.** Buy bursts show no positive forward
  drift at 1h (0 to +3 bps, t < 2, sometimes negative: XYZ100 buy bursts
  -2.1 bps t=-2.1) and negative at 4h/24h — even against the unconditional
  means of a bearish window (GOLD 24h unconditional -16.5 bps, buy-burst
  conditional -25.8 bps: bursts did *worse* than baseline).
- **Absorption finds no support at 1h.** Flat-body bursts show no systematic
  reversal; the few larger numbers (e.g. GOLD buy-absorbed 24h -24.4 bps)
  are single cells in a 72-comparison grid, consistent with multiple-testing
  noise against the bearish unconditional mean.
- Effect sizes that do appear are a few bps — below the ~10 bps roundtrip
  cost barrier — and unstable across markets and thresholds.

Verdict of the measurement, scoped precisely: **in this 90-day sample
there is no convincing evidence of harvestable hourly edge** — no
combination of market, threshold, direction and horizon shows conditional
forward returns that exceed the cost barrier with stability. That is
evidence of absence within this sample, not proof of absence: the window
is one bearish regime, the probe is exploratory across 72 comparisons, and
a small real effect would hide inside the noise band either way. What the
measurement does rule out is a *large* hourly edge — if signed bursts
carried anything like the tens of bps the design would need, it would be
visible here. Note also the distinction between signals and trades: the
probe measures conditional forward returns after flow *signals*; the
validated engine fired only 3-6 *executed trades* per market — neither
informs the other's sample, and both are too thin to carry statistical
weight on their own.

## What remains open

- Microstructure alpha, if any exists, lives at minute scale: signed flow
  effects typically decay within minutes, and this probe says nothing about
  1m-15m horizons. The archive carries the prints needed to test that, and
  the Hugging Face mirror also has `candles_1m` — a legitimate follow-up
  measurement, clearly a new hypothesis test rather than a rescue of the 1h
  design.
- Forward-collected live tape (the running shadow capture) remains the
  evidence for collector continuity and eventual prospective validation.
- The engine stays disabled; nothing in this work promotes it.

## Reproduction

```bash
python backend/scripts/stage_xyz_fills_archive.py --db <db> \
    --start 2026-08-20 --end 2026-11-17 --work-dir <cache>
python -m trading.research ingest-funding --symbol xyz:GOLD --days 125 --db <db>
python -m trading.research validate --bot tradflow --symbol xyz:GOLD \
    --timeframe 1h --db <db> --app-db <scratch.db>
python backend/scripts/flow_edge_probe.py <db-path-or-url>
```
