# Traditional-asset quant engine: free data plane

Date: 2026-12-06  
Scope: `xyz:GOLD`, `xyz:SILVER`, `xyz:XYZ100` on Hyperliquid HIP-3, paper only.

## The hard data constraint

There is no free deep historical tape of CME/COMEX/Nasdaq futures order flow.
The usable keyless source is Hyperliquid's public HIP-3 API:

- exact markets: `xyz:GOLD`, `xyz:SILVER`, `xyz:XYZ100` (the XYZ US-100 index,
  used here as the Nasdaq-100 proxy);
- REST candles include OHLCV and trade count;
- paginated `fundingHistory` exposes hourly funding and premium history; the
  collector also writes kernel funding-settlement events. Because the endpoint
  does not expose the historical oracle mark, the mark approximation is the
  hourly trade-candle open at the settlement hour, matching the live desk;
- public websockets expose trades with buyer/seller aggressor and L2 books;
- Nautilus live quote/trade ticks expose top-of-book execution telemetry.

Candles cannot reconstruct which side initiated a trade. The engine therefore
never backfills signed flow retrospectively and never treats candle volume as
CVD. Signed flow, coverage and book state accrue only from the moment the
collector/desk starts. This means honest Phase-A/B validation is forward-only;
the implementation must not claim validation before enough measured history
exists.

A second validation constraint is execution ordering. Hyperliquid funding
settles hourly, while kernel protective exits are stamped at the containing
candle close. On a 1h tape every protective exit shares its bar with at least
one settlement, so the existing fail-closed funding validation can mark the run
untestable even when funding coverage is complete. A finer execution tape
shrinks that ambiguity window but does not eliminate it; certifiable validation
needs sufficiently fine execution evidence or a deliberately documented
boundary-ordering model, never silent omission of funding.

## Implemented collection

`scripts/collect_trad_asset_quant.py` writes into `backend/data/research.db`:

```bash
cd backend
.venv/bin/python ../scripts/collect_trad_asset_quant.py \
  --db data/research.db --days 30 --flow-seconds 3600
```

It collects, without keys:

| Plane | Source | Implemented fields |
|---|---|---|
| HIP-3 candles | `candleSnapshot` | OHLCV, trade count, venue/instrument provenance |
| Signed trades | websocket `trades`, Nautilus trade ticks in the desk | buy volume, sell volume, signed volume, trade count, signed coverage |
| Order book | websocket L2 in collector; L1 quote ticks in live desk | spread bps, microprice skew, imbalance, bid/ask depth, sample count |
| Venue derivatives | `metaAndAssetCtxs`, `fundingHistory` | funding, premium, open interest snapshots, oracle price, day volume |
| Rates/macro | FRED CSV | 3m/2y/10y/30y, 10y TIPS, breakeven inflation, SOFR, RRP |
| Credit/liquidity | FRED CSV | HY OAS, IG OAS, NFCI |
| Dollar/growth/inflation/labour | FRED CSV | broad dollar, industrial production, CPI, PCE, unemployment, payrolls |
| Volatility | FRED + OHLCV | VIX, VXN, close-to-close, Parkinson, Garman-Klass, Rogers-Satchell |
| Futures positioning | CFTC weekly COT text files | speculative net positioning / OI and open interest for gold, silver, Nasdaq mini |
| News attention/NLP | Google News RSS | 24h headline count and transparent lexicon sentiment |

Every external point has both `ts` and `available_time`; research and the live
frame use `available_time <= bar_open`. FRED observations use series-specific
publication lags (36h for same/next-day market series, longer for credit,
weekly and monthly releases), COT is usable only after Friday-evening
publication, and venue funding is delayed past the settlement boundary, so the
engine does not use revisions or unpublished data.

## How the engine uses the requested categories

### 1. Market and bar data

Implemented in `trading/quant_features.py`:

- OHLCV, trade count, average trade size, trade-intensity z-score;
- rolling VWAP and VWAP deviation;
- relative volume, volume z-score, CVD ratio from measured signed flow only;
- SMA/EMA ratios, MACD, stochastic, ROC, CCI;
- ATR, Bollinger z, Keltner position, Donchian position;
- ADX, return autocorrelation, rolling Hurst exponent;
- close-to-close and intrabar realized-volatility estimators.

True tick/volume/dollar/imbalance/run bars need stored event sequences. The
current engine uses their economically important compression — intensity,
average trade size, signed delta and CVD — but does not pretend hourly candles
are event-driven bars. A later event-store slice can materialize those bar
types from collected prints without changing the strategy contract.

### 2. Microstructure and order flow

Implemented:

- buyer/seller-aggressor signed volume and mandatory signed coverage;
- rolling CVD and signed-delta z-scores;
- best bid/ask spread and microprice skew;
- order-book imbalance and depth from L2 collector snapshots;
- live L1 quote/trade aggregation inside the paper desk;
- abnormal-spread veto and microprice/imbalance confidence adjustments.

Not honestly available from this free venue feed: L3 market-by-order, queue
position, cancel-to-fill ratios, order-to-trade ratios, iceberg/spoofing
labels, exchange-native auction imbalance, dark-pool/TRF prints. HIP-3 is a
perpetual venue, not the consolidated US equity/futures tape; those fields are
left absent rather than imputed.

### 3. Options and volatility

Implemented: VIX and VXN, multiple realized-volatility estimators, funding and
perp premium. These are causal volatility/positioning inputs.

Not implemented because no robust keyless historical API was verified: full
option chains, Greeks, higher-order Greeks, dealer GEX/DEX positioning, gamma
flip/call wall/put wall, 0DTE share, complete IV surface. Yahoo options now
returns authorization errors and CBOE delayed quotes are Cloudflare-blocked
from cloud machines. The engine does not scrape fragile endpoints and call the
result evidence.

### 4. Fundamentals and corporate actions

Mostly not applicable to the chosen underlyings: gold, silver and a broad
Nasdaq index do not have single-company income statements, balance sheets,
insider transactions or share borrow. Index constituent fundamentals and ETF
creation/redemption data could be added later through a licensed or carefully
versioned source, but they are not free order-flow data and are not faked here.

### 5. Macro, rates and cross-asset data

Implemented and causally lagged:

- policy/money-market rates: 3m, 2y, 10y, 30y, SOFR, RRP;
- real rates and inflation: 10y TIPS, 10y breakeven, CPI, PCE;
- credit and financial conditions: HY OAS, IG OAS, NFCI;
- broad dollar index, industrial production, unemployment, payrolls;
- weekly CFTC futures positioning and open interest;
- cross-asset interpretation differs by asset class: real-yield/dollar
  headwinds hurt both groups, while credit/VIX stress is risk-off for Nasdaq
  but potentially safe-haven-supportive for precious metals.

Still missing because no keyless causal feed was verified: ETF daily creation
and redemption flows, tick-level futures term structure, EIA/USDA inventory
series relevant to other commodities, and bank/prime-broker positioning.

### 6. Crypto and on-chain data

The underlyings are traditional assets, so chain metrics, wallets, gas, DeFi
TVL and mempool state are not economically primary. The crypto-native part of
the tape that does matter — perpetual funding, premium, open interest and
venue volume — is implemented.

### 7. Alternative and unstructured data

Implemented: transparent Google News RSS attention and lexicon sentiment,
forward-accumulated and point-in-time. It adjusts confidence only slightly and
never creates a direction by itself.

Not implemented: consumer card panels, satellite/AIS/ADS-B/geolocation,
customs, patents, litigation, weather and app telemetry. They are either not
free with adequate history or not causally meaningful for gold/silver/Nasdaq
order flow.

### 8. Reference, execution and portfolio data

Implemented:

- exact case-sensitive HIP-3 symbol identity (`xyz:GOLD`, never `XYZ:GOLD`);
- venue and instrument provenance;
- signed-flow coverage, book sample counts, spread and feed gap telemetry;
- paper-only registration and the existing lifecycle/promotion guards;
- sandbox execution telemetry already present in the desk ledger.

Missing exchange-native fields such as LULD bands and equity halts do not
apply to these perpetual contracts. Trading-hour calendars matter mainly to
the underlying reference markets, while the traded HIP-3 tape is continuous.

## Strategy contract

`TradAssetOrderFlow` evaluates two named mechanisms in the R grid:

1. **absorption** — intense aggressive selling closes high in its range, or
   aggressive buying closes low, implying passive liquidity absorbed the flow;
2. **continuation** — signed delta, rolling CVD, price impact, VWAP position,
   trend persistence and microstructure align.

A signal is impossible without measured signed flow and coverage >= 0.80.
Macro, COT, funding, news attention and microstructure are confidence/veto
overlays, never independent entry triggers. The registered roster version is
paper-only; the lifecycle still refuses promotion without the ordinary
validation evidence.

## Validation status

Focused tests pass for:

- exact HIP-3 case preservation;
- candle-only restaging not erasing signed flow;
- macro availability-time causality;
- refusal without signed coverage;
- absorption signal generation;
- live frame trade/quote aggregation.

This is engineering validation, not trading-edge validation. Phase-A/B must
wait for enough forward-collected signed flow. Do not weaken the gates to
accelerate that answer.
