# Native core prospective research protocol

Status: proposed. No holdout opened, no dataset frozen, no paper allocation.
Do not reuse previously inspected ETH or DataMomentum periods as holdouts.

| Order | Candidate | Fixed comparison |
| --- | --- | --- |
| 1 | TradFlow absorption on GOLD, SILVER and XYZ100 separately | Same candidate without optional news context, plus matched random entries |
| 2 | Existing HFT ETH 4h | Unmodified baseline and matched random entries |
| 3 | Existing DataMomentum by instrument | Quant confirmation enabled vs disabled, no simultaneous parameter tuning |

Use a signed/source-attested TradFlow tape and independent official candle
counts and volumes. Crypto replays need funding settlements and sufficient
execution timestamps for ordering. Missing hours, unavailable vintages,
or ambiguous funding/fill ordering yield untestable, not flat returns.

Before starting anyone on candidate results, pin the exact git SHA, venue,
market/feature manifest, cost configuration, seed, and USD book-independent
research settings. Record all strategy parameters from the current version
in that manifest. Use one comparison per candidate and market; no widening
the grid after seeing holdout performance. Keep random-entry seeds and
trial counts fixed (seed 42, 200 control replays per candidate).

Choose the first full UTC day after the manifest and complete-tape coverage
have been verified. Freeze the previous 180 days as exploration, then a
purge/embargo at least as long as the maximum label horizon or holding
period, whichever is longer. Use the next 90 UTC days as the untouched
holdout. If the tape or sample is insufficient, record the original
experiment as untestable; any later window is a new identified experiment.
Do not shorten the interval or relax coverage in response to performance.

Evaluate identical fees, slippage and funding for baseline and candidate.
Report baseline, 1.5x and 2x friction sensitivity, net holdout return,
Sharpe confidence intervals, walk-forward results, ambiguity counts
and the matched null. Treat the collection of candidate/market comparisons
as one family when reporting multiplicity-adjusted significance. Do not
promote until the documented versus implemented permutation veto conflict
is explicitly resolved. Store the private manifest and evidence separately
from Git. Publish only a reviewed, redacted verdict.

The synthetic CI replay exercises execution timing and reproducibility.
It is not a trained model, a holdout, or evidence of alpha.
