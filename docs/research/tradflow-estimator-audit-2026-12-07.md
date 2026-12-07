# TradFlow estimator audit

Date: 2026-12-07
Scope: `TradAssetOrderFlow` (`tradflow`) on `xyz:GOLD`, `xyz:SILVER`, `xyz:XYZ100`.

**Verdict: UNPROVEN.** The audit corrects three estimators and measures the bar the
strategy has to clear. It does not measure edge: signed order flow exists only on the
paper host, collected forward, and was not available here.

## Evidence used

- 5,000 real hourly candles per market from the public Hyperliquid `candleSnapshot`
  endpoint, 2026-05-12 to 2026-12-06, including the official trade count.
- Real FRED daily series from 2026-03-01: `DFII10`, `DTWEXBGS`, `BAMLH0A0HYM2`,
  `VIXCLS`, `VXNCLS`, attached with the collector's 36-hour availability lag.
- Simulated numbers appear in one place only: the null distribution and power of the
  Hurst estimator, which is a property of the statistic and not of any market.
  Nothing simulated enters a strategy, a book or a verdict.

No strategy parameter was chosen from profit and loss. Every change below corrects
what a feature measures.

## Corrected

### 1. The intensity gate was a clock

`trade_intensity_z` was a z-score of the raw trade count over 96 hours. The count is
right-skewed (skewness 3.0 to 4.5) and seasonal: the busiest hour carries 2.4 to 3.6
times the quietest, and weekend hours about a third of weekday hours.

| Market | Share of `z >= 1.5` bars in the top three UTC hours, before | After |
|---|---:|---:|
| `xyz:GOLD` | 36.6% (13:00 to 15:00) | 18.1% |
| `xyz:SILVER` | 34.7% | 21.2% |
| `xyz:XYZ100` | 60.1% (13:00 to 15:00) | 18.9% |

A uniform spread would be 12.5%. The feature is now the log count measured against
the same hour of the week over the previous four weeks, then standardised over 96
hours. Between 24% and 40% of the bars that passed before still pass. The first
usable value needs 599 bars; the desk seeds 1,500.

Remaining limit: weekend bars pass more often than weekday bars (11% to 14% against
5% to 7%), because thin weekend counts are noisier.

### 2. The macro z-score had four observations

The macro overlay standardised the 24-hour change of a daily series over 96 hourly
rows. Each window held a median of four distinct daily changes, so the result had a
standard deviation of 1.3 to 1.4 instead of 1 and exceeded 1.25 in about 31% of
hours. Daily and weekly series are now standardised over the last 20 releases, at
least 10, and lapse to "no opinion" 192 hours after the last release.

### 3. The macro veto was more stringent for metals

The metals weights were +1 and -0.5 (absolute sum 1.5); the index weights were
+0.5 and +0.5. The metals weights now sum to one in magnitude.

| Veto rate on the real macro tape | Before | After |
|---|---:|---:|
| Precious metals | 12.3% | 2.0% to 2.5% |
| Equity index | 5.0% to 6.4% | 2.9% to 3.9% |

## Checked, unchanged

- **Hurst filter.** The single-window rescaled-range estimate on 96 returns is centred
  at 0.523 under independence (standard deviation 0.050), not 0.5. The thresholds
  0.62 and 0.42 are therefore about two standard deviations either side, and each
  fires on 1% to 2% of independent data. Real `hurst_96` matches the shuffled-return
  null for gold and silver; `xyz:XYZ100` exceeds 0.62 in 4.0% of bars against 1.0%.
  Power is low: lag-one autocorrelation of +0.2 trips the 0.62 threshold only 10.7%
  of the time. The filter is nearly inert and costs little. It is not evidence of a
  regime.
- **Self-inclusive z-scores.** Including the current bar in its own 96-bar window
  turns a threshold of 1.5 into an effective 1.53. Immaterial.
- **Causality.** Every rolling statistic uses rows up to the current bar; the
  seasonal baseline uses prior weeks only.

## The bar the strategy has to clear

Stop 2.2 ATR and target 1.8R, entered at every real bar with the stop assumed first
when both levels fall in one bar:

| Market | Target first, long | Target first, short | Median stop | Break-even after 13 bps round trip |
|---|---:|---:|---:|---:|
| `xyz:GOLD` | 33.2% | 40.5% | 69 bps | 42.4% |
| `xyz:SILVER` | 32.8% | 38.0% | 136 bps | 39.1% |
| `xyz:XYZ100` | 36.1% | 32.9% | 64 bps | 43.0% |

The gross break-even is 35.7%, which is what a driftless walk delivers. Costs are the
configured taker fee of 0.045% and 2 bps slippage per side. On gold and the index the
signal has to lift the hit rate by six to ten points before it earns anything.

Positions last a median of 13 to 14 bars and a mean of 22 to 24. A one-bar flow
event is held for about a day. Whether the signal carries information that long is
untested.

Trades needed to distinguish a true hit rate from 35.7% at 5% one-sided, 80% power:

| True hit rate | Trades |
|---:|---:|
| 42% | 367 |
| 45% | 169 |
| 50% | 72 |

Under this independent Bernoulli planning approximation, 30 trades give about
80% power only for a true hit rate near 58% or higher. Overlapping positions,
costs, and corrections for multiple trials make this an optimistic bound.

## Open

1. Measure forward returns after each signal at 1, 2, 4, 8 and 24 bars once signed
   flow accumulates, and set the exit horizon from that decay.
2. `confidence` is a heuristic score between 0.70 and 0.88, not a calibrated
   probability. It scales size by 0.875x to 1.1x. Hold size constant per unit of
   risk until the score is calibrated against outcomes.
3. The eight-cell R grid over three markets is 24 tests. Any single passing cell
   needs the family budget and a second, untouched sample.
4. `AGENTS.local.md` invariant 14 still lists the permutation p-value as a gate. The
   code removed that veto on 2026-11-27 with a recorded reason. One of the two has to
   change.
5. Changing `_macro_alignment` changes the strategy class hash. Verify the
   registry and existing trades before replacing the paper version at deployment.

Reproduction scripts were run from a scratch directory against the public endpoints
above and are not part of the repository.

## Follow-up: tape integrity

A public `recentTrades` check returned ten distinct trade identities per
market, but only eight transaction hashes for `xyz:GOLD` and seven each for
`xyz:SILVER` and `xyz:XYZ100`. Multiple prints can belong to one transaction.
Both ingest paths now key trade events by market (the database
symbol), event time and Hyperliquid `tid`; the same print no longer changes
the volume twice after replay. Legacy event keys stay intact. A window that
mixes duplicate legacy and new keys may fail certification; use a clean
post-cutover interval for research rather than rewriting the stored tape.

The signed-flow baseline needs continuous hourly observations with at least
80% signed volume coverage. Missing hours and out-of-range coverage invalidate
the affected 24-hour CVD and 96-hour delta windows rather than acting as zero
flow or changing their effective span. The absolute sign of measured flow
must also agree with the entry hypothesis: a positive but unusually low buy
imbalance is not sell pressure. Late raw prints remain available for tape
reconciliation but cannot change a closed live decision row.

The live intensity feature now uses the official candle trade count, just like
research, rather than the subset received by the live socket. When the venue
count is unavailable, live intensity is unavailable. The desk also persists
that official candle so replay can verify actual volume and price range even
when the separate backfill collector is not running.

On the Pi, run a read-only spot check against the actual research store after
the cutover. Use explicit closed UTC hours, test each market, and repeat across
normal and high-activity sessions. A passing result certifies tape counts and
volume for that window, not strategy performance.

```bash
uv run --locked python -m trading.research certify-tradflow-tape \
  --db /path/to/research.db --symbol xyz:GOLD \
  --start 2026-12-08T12:00:00Z --end 2026-12-08T16:00:00Z
```
