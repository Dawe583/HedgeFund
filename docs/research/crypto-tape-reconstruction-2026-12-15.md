# Main-dex crypto tape reconstruction — proof of concept, 2026-12-15

The Hydromancer archive carries the main-dex perp fills too
(`fills_perp/hyperliquid/`, ~450MB/day, all coins). The same taker/maker
reconstruction that certified on HIP-3 (PR #93) therefore extends to
BTC/ETH/SOL — the crypto engines' markets.

## What changed

`stage_xyz_fills_archive.py` is now dex-generic: `--dex hyperliquid` selects
the main-dex archive layout (`fills_perp/<dex>/fills_perp_<dex>_<date>.parquet`)
and `--symbols` drives the filter (previously the filter was hardcoded to the
three TradFlow markets even though the flag existed). Filtered cache files are
named `filt_<dex>_<date>.parquet` to keep dexes from colliding in one workdir.

## Proof-of-concept certification (single day, 2026-08-20)

One staged day, certified against official venue candles with
`certify_orderflow_event_tape` — the same certification the validation harness
uses before allowing exact tick execution:

| market | prints staged | certified | liquidation-exempt bars / prints |
|---|---|---|---|
| BTC | ~500k | yes, 24/24 bars | 3 / 229 |
| ETH | 299,079 | yes, 24/24 bars | 1 / 66 |
| SOL | 99,074 | yes, 24/24 bars | 0 / 0 |

The reconstruction reconciles exactly on trade count, volume and price range
for every hour of the day on all three markets. Liquidation semantics match
the HIP-3 observation (liquidation prints escape candle high/low while counting
in count/volume); exemptions are scoped per-print by the fill row's own
`is_liquidation` evidence, and main-dex files carry even richer liquidation
columns (`liquidation_method`, `liquidation_mark_px`) should a future
hypothesis need them.

## Why this matters

The crypto validation grid has been failing closed: 15m execution candles
cannot order fills exactly, so exact-tie cases collapse to the conservative
path. A certified tick tape removes that limitation entirely — validation can
execute on the venue's real prints in real order. The full 90-day window
(2026-08-20..2026-11-17, the mirror's coverage) is the next step; at ~0.9M
prints/day across the three markets it is a large but tractable staging job.

## Scope note

Staging scale changes nothing about scientific honesty: the crypto engines'
signals were not designed on this tape, but the tape IS the same history the
engines' earlier validation consumed at candle scale. Verdicts rerun on
certified ticks are re-measurements of known hypotheses on partially seen
history — sharper evidence about execution realism, not fresh out-of-sample
confirmation.
