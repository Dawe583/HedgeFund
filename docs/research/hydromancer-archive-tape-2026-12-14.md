# Hydromancer archive tape — certified historical signed flow, 2026-12-14

Paper research only. No live trading, promotion, Pi deployment, or sealed
portfolio-holdout read.

## What this is

David asked for 96 hours of real historical signed order flow instead of
waiting for 96 hours of live collection. Hyperliquid does not publish
historical trade prints (the `recentTrades` REST endpoint returns only the
last handful), but the Hydromancer reservoir (CC BY 4.0) archives every
Hyperliquid and HIP-3 fill as daily parquet on Hugging Face. Each execution
appears exactly twice — one fill per counterparty — and exactly one fill per
trade carries `crossed=true` (the taker). That structural invariant was
verified on every staged day: the taker fill's side is the aggressor side,
so the venue's signed trade tape is reconstructible exactly.

`backend/scripts/stage_xyz_fills_archive.py` performs the reconstruction:
download, filter to the three TradFlow markets, reconstruct one
aggressor-signed print per trade with liquidation evidence attached, fetch
the official candles, and stage both beside each other in a research
database. Any missing fill breaks the exact count/volume reconciliation, so
the certification validates the archive reconstruction itself.

## Venue candle semantics discovered

Hyperliquid candles **exclude forced-liquidation prints from the high/low
range while counting them in trade count and volume**. Discovered because
the first archival certification failed four hours on "trade prices escape
the official candle range" while count and volume matched exactly. Every
escaping print in every failing hour was liquidation-linked (24/24, 34/34,
1/1, 2/2 — zero unexplained), typically a single-millisecond liquidation
sweep through multiple price levels. `certify_orderflow_event_tape` now
exempts escaping prints only when they carry venue liquidation evidence
(`is_liquidation` on the event, archived fills only); prints without that
evidence — which includes every live-websocket print — remain
disqualifying. Live certification is therefore unchanged and still strict.

## 96-hour certification result

Window 2026-11-14 00:00 through 2026-11-18 00:00 UTC — the most recent 96
fully closed hours the archive covers (the Hugging Face mirror lags the
present by about four weeks; David's requested window 2026-12-10..14 does
not exist in any free archive yet). Every market certified every one of the
four consecutive 24-hour windows — the structure roadmap 2A requires — with
the production `certify-tradflow-tape` path:

| market | windows | bars | events | liquidation-exempt prints |
|---|---|---|---:|---:|
| xyz:GOLD | 4/4 consecutive | 96/96 | 81,051 | 24 (one bar) |
| xyz:SILVER | 4/4 consecutive | 96/96 | 184,120 | 37 (three bars) |
| xyz:XYZ100 | 4/4 consecutive | 96/96 | 340,061 | 0 |

695,232 signed prints total, every hourly bar reconciled exactly on trade
count and volume against the official venue candles.

## What this proves and what it does not

This is evidence-grade historical signed flow: real venue executions,
aggressor-signed, certified complete. It is **not** proof of live collector
continuity — the two are separate roadmap concerns and the live shadow
capture remains the only evidence for the collector path. It also does not
by itself validate the TradFlow engine; it makes the validation possible.

## Extended backfill

The same pipeline backfilled 2026-08-20 through 2026-11-17 (90 days, the
maximum useful free window) for the three TradFlow markets. That is the input for the first real-data TradFlow
validation; results follow separately.
