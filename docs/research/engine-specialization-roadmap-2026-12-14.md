# Engine specialization and roadmap validation — 2026-12-14

Paper research only. No live trading, promotion, Pi deployment, or sealed
portfolio-holdout read.

## Engine scope and “training”

The repository has a naming collision that matters:

- `RustQuantEnsemble` calls itself “the third engine” in
  `backend/trading/bots/rust_quant_bot.py`. It is a pure market-data crypto
  engine for BTC/ETH/SOL: multi-lookback time-series momentum fused with a
  continuation-deviation measure, computed causally in Rust from closes and
  ATR. It is **not a trained ML model** and is not a gold/index engine.
- `TradAssetOrderFlow` (`tradflow`) is the traditional-asset engine David
  described: exactly `xyz:GOLD`, `xyz:SILVER`, and `xyz:XYZ100` on
  Hyperliquid HIP-3. It is also **not trained**. It is a fixed-rule signed
  order-flow absorption/continuation engine whose macro, derivatives, COT,
  news-attention and book features can only veto or adjust a measured flow
  trigger. Signed trade flow is mandatory and cannot be reconstructed from
  candles.

TradFlow is therefore already narrow — three mandated markets, not ten.
Reducing it to two markets before measuring signed-flow data would be an
arbitrary universe cut, not evidence-based specialization.

## Two-market lead-lag specialization

The distinct fourth engine remains cross-asset lead-lag. A fixed BTC/SOL
specialization was implemented in `fit_leadlag_pair` and
`backend/scripts/validate_leadlag_pair.py`. BTC/SOL was fixed because those
were the two highest phase-A target forecast correlations in the already
declared three-asset model (BTC 0.0564, SOL 0.0440, ETH 0.0427). ETH is
neither a target nor a predictor in the pair fit. The tiny one-time ridge
solve is Python; the shared-cash replay hot loop remains the existing Rust
kernel through the 3×5 coefficient layout, with ETH weight exactly zero.

This measurement is **nonconfirmatory**: the same calendar holdout had
already been inspected for the three-asset candidate. The run extends the
tape by only one additional 4h bar, which is far too little fresh evidence.

Primary holdout, 2026-10-01 through 2026-12-14 16:00 UTC, stress cost
24.5 bps one-way:

| measurement | net | cash | excess vs cash | max DD | Sharpe CI low | walk-forward |
|---|---:|---:|---:|---:|---:|---:|
| BTC/SOL pair | -3.791% | +0.874% | -4.665% | -3.896% | -9.983 | 0/5 |
| three-asset context | -8.755% | +0.874% | -9.630% | -9.159% | -12.895 | 0/5 |

The pair therefore reduced the loss substantially, but did not create a
positive edge. Base-cost holdout was -2.031%; the zero-cost diagnostic was
still -0.900%, so costs are not the whole problem. Stress costs consumed
2.898% of initial equity over the holdout because the model changed position
on every active bar (427 changes, turnover 11.83× equity).

Weekly stress holdout returns: 2026-10-04 -0.015%, 10-11 -0.602%, 10-18
-0.369%, 10-25 -0.340%, 11-01 -0.363%, 11-08 -0.241%, 11-15 -0.732%, 11-22
-0.436%, 11-29 -0.124%, 12-06 -0.546%, 12-13 -0.051%, 12-20 partial -0.034%.
Monthly: Oct -1.645%, Nov -1.711%, Dec partial -0.479%. There is no measured
annual return; the annualized stress projection is -17.226% over only 0.203
years and must not be read as an observed annual result. Verdict: **rejected**;
the pair remains disabled.

## Cloud validation evidence refreshed in this session

A throwaway cloud research store was populated directly from Hyperliquid
because Binance futures is geo-blocked (HTTP 451). The new fallback ingested
funding successfully with the documented hour-open mark approximation. A
90-day crypto grid was then rerun after adding 15m execution tapes. The fine
tape covered only the later part of the 90-day signal tape, so validation
used the fixed execution/data intersection (`execution_window_clipped`) rather
than silently measuring the prefix at coarse closes.

No crypto cell validated. Most position strategies produced only 5–14 trades
over the certifiable clipped window, far below the 30-trade statistical floor;
several still had exact funding/protective-exit timestamp ties that require
certified tick data. `fundingcarry` produced zero trades in the generic bot
grid. `rustquant` produced at most one trade and also emitted invalid negative
protective prices in the harness, so it is not evidence of a functioning edge.
These are evidence-quality results, not encouragement to loosen gates.

TradFlow macro, COT, news, venue context, candles, funding and 15m execution
candles all collected successfully. Historical signed aggressor flow remains
unavailable: all 720 staged 1h order-flow rows per traditional market had
`signed_volume IS NULL`. Validation now reports this explicitly as
**untestable** (`mandatory measured input signed_volume has 0% coverage`)
rather than merely “zero trades rejected”. The only valid cure is forward
collection of websocket trade prints plus independent tape certification.

## Roadmap work implemented here

- Nightly validation grid is now wired as systemd service/timer and included
  in release installation, legacy installation, bootstrap and ops checks.
  Thin/new research stores trigger one deeper backfill; established stores pay
  only the trailing-window refresh.
- The grid now ingests 15m execution candles as well as 1h/4h signal candles.
- `ingest-funding` falls back from geo-blocked Binance to Hyperliquid and
  records whether marks are venue truth or hour-open approximations. Funding
  rows are venue-scoped in storage, joins and the carry/pairs sweep evaluators,
  so Binance USD-M settlements can never be booked into a Hyperliquid backtest
  or vice versa. Stores that predate funding provenance stop with an explicit
  `trading.research migrate` instruction instead of silently losing coverage.
- Validation selects the finest stored strictly-finer execution tape that
  covers the window; when every tape is partial it uses the tape with the
  largest covered intersection, clips only when that intersection is large
  enough, and writes execution provenance into the verdict payload.
- Mandatory measured inputs are explicit: TradFlow's absent signed flow now
  makes a run untestable with the reason visible.
- Runner feed health is persisted into kv state and exposed through
  `/api/trading/status` per bot, including the strategy's last evaluated bar
  and abstention/signal reason when the strategy publishes one. The feed
  watchdog can now observe stale or never-delivered feeds without confusing
  kv rows for runners.
- Feed watchdog service/timer are wired into installation/bootstrap/ops.
  The shell watchdog uses the same 2x-timeout silence budget as the in-process
  watchdog and measures service uptime before treating a never-delivered feed
  as dead, so a healthy hourly boot is not killed before its first close. Its
  counters and incident log live in a user-owned state directory rather than
  predictable shared temporary files. Repeated restarts are WARN evidence
  because remediation worked only after a stall.
- The traditional-asset collector now stores 15m execution candles alongside
  1h signal candles, capped at 45 days because Hyperliquid exposes only about
  5k fine rows through REST.

## Still open

- Signed-flow history cannot be backfilled. TradFlow needs continuous forward
  collection and independent certification before any two-market specialization
  can be measured honestly.
- Exact tick evidence is needed to resolve funding/protective-exit ordering;
  even 15m candles still fail closed on exact timestamp ties.
- The live Pi equity curves are not cloud-visible, so no claim here represents
  live Pi performance.
- The sealed prospective BTC/SP500 portfolio holdout remains untouched until
  2027-06-07.
- Large-codebase splits (`tools.py`, `Trading.tsx`) and the off-Pi backup
  destination decision remain open; the backup destination requires owner
  infrastructure rather than more cloud code.
