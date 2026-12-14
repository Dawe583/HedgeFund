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
sweep through multiple price levels.

Scope discipline: this is an observed association in 96 hours of three
markets, not proof of a general venue rule. The exemption is therefore
scoped exactly — a print escapes containment only when its own event row
carries liquidation evidence for that exact timestamp, trade id and market
(the fill archive flags the precise executions), never by hour, never by
market-wide assumption. `certify_orderflow_event_tape` exempts escaping
prints only when every one of them carries that evidence (`is_liquidation`
on the event, archived fills only); prints without it — which includes
every live-websocket print — remain disqualifying. Live certification is
therefore unchanged and still strict. The strict reading stays visible in
the result below: without the exemption, 4 of the 288 certified bars fail
containment solely on these liquidation sweeps; with it they pass, with
the exact exempt print count recorded per bar.

## 96-hour certification result

Window 2026-11-14 00:00 through 2026-11-18 00:00 UTC — the most recent 96
fully closed hours the **Hugging Face mirror** covers. The mirror is a
copy: its files stop at 2026-11-17 (last modified 2026-11-19). That is the
mirror's cutoff, not the archive's: the upstream Hydromancer reservoir
(`s3://hydromancer-reservoir`, documented as updated daily) and the
official Hyperliquid stream (`s3://hl-mainnet-node-data`) are both
requester-pays S3 buckets, so David's requested 2026-12-10..14 window very
likely exists upstream but requires an AWS account and per-GB transfer
cost — outside the free-data constraint this work operates under. No
zero-cost source is known to carry the December window today. Every market certified every one of the
four consecutive 24-hour windows — the structure roadmap 2A requires — with
the production `certify-tradflow-tape` path:

| market | windows | bars | events | liquidation-exempt prints |
|---|---|---|---:|---:|
| xyz:GOLD | 4/4 consecutive | 96/96 | 81,051 | 24 in 1 bar |
| xyz:SILVER | 4/4 consecutive | 96/96 | 184,120 | 37 in 3 bars |
| xyz:XYZ100 | 4/4 consecutive | 96/96 | 340,061 | 0 |

605,232 signed prints total (reconciled against the raw certification
outputs above), every hourly bar exact on trade count and volume against
the official venue candles. Under the strict pre-exemption rule the tape
fails exactly the 4 bars containing those 61 liquidation prints and
certifies the other 284 — both readings are reproducible with the commands
below.

## Reproduction

```bash
# stage the archive (fills download once into --work-dir as filt_<date>.parquet)
python backend/scripts/stage_xyz_fills_archive.py \
    --db /path/research-archive.db --start 2026-11-14 --end 2026-11-17 \
    --work-dir /path/work

# certify one 24h window per market per day (repeat for each day 14..17)
python -m trading.research certify-tradflow-tape --symbol xyz:GOLD \
    --db /path/research-archive.db \
    --start 2026-11-14T00:00:00Z --end 2026-11-15T00:00:00Z
```

The certification output prints the exact event count, exempt bar/print
counts and per-bar failure reasons; the strict reading is obtained by
certifying the same database with the containment exemption removed (the
four failing bars are 2026-11-14 15:00 GOLD, 2026-11-15 01:00 SILVER,
2026-11-16 02:00 and 15:00 SILVER).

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
