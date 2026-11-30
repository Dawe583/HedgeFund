# Hyperliquid S&P 500 panel: prospective holdout

The separate `--history` mode applies the same fixed rules to the 34 weeks
from April 6 to November 30, 2026 (end exclusive), using the same execution
and benchmarks. This period overlaps earlier research. Its corrected
bootstrap bounds are descriptive and cannot establish independent evidence
or clear the prospective gate.

**No result yet.** The pre-April venue tape starts March 18, 2026 and leaves
only 14 days before earlier work began. April–November data were used for
previous studies or panel validation and are not an independent holdout.
The new test is paper-only and exclusive to `xyz:SP500`.

- **Holdout:** December 7, 2026 00:00 UTC – June 7, 2027 00:00 UTC, end
  exclusive, 26 complete seven-day weeks. The CLI cannot score a partial
  window. Venue warm-up starts November 29 and the cash reference dates
  start November 27; neither counts as a return sample.
  Run no variants, previews or retuning against the holdout before it closes.
- **Baseline:** target 1× long each day, no added features. Start all books
  flat with identical equity and resize at 04:00 UTC; signals use only data
  made available strictly before then by the panel rules. Exit at the final
  4-hour close. Three separate comparisons use the same baseline except:
  **Funding** halves exposure if trailing signed 24-hour funding exceeds
  3 basis points; **Volatility** halves exposure if trailing 24-hour realized
  volatility exceeds 1%; **Cross-market** halves exposure if five-session
  S&P 500 price momentum is negative and VIX is at least 20. Compare funding
  and volatility rounded to 12 decimals in their stated units to remove
  floating-point noise at equality. These thresholds are not historically fit.
  Volume is a data-quality
  input, not a fourth trial. Missing required inputs or untradeable simulated
  fills make the test unevaluable, not a signal.
- **Costs:** the existing [venue replay](hyperliquid-leverage-protocol.md)
  charges 14/47 bps per side for base/stress fills plus signed hourly funding
  and maintains the same margin, entry/exit-volume and adverse-mark rules.
  Bar volume does not prove a fill at the modeled price. Only stress is
  used for the decision. Cash earns zero in the venue model.
- **Benchmark:** Yahoo `^SP500TR`, dividend-reinvested S&P 500 total return.
  At each Monday UTC endpoint use the last published US session close
  (usually Friday), never the coming Monday. The venue uses UTC marks and
  trades on weekends; close times are not identical. Require the frozen
  [XNYS](https://pypi.org/project/exchange-calendars/4.11.3/) session set
  for both Yahoo series. Restrict Cboe VIX to those same sessions so its
  extra holiday observations are not treated as matching cash-market closes.
- **Decision:** annualize venue and benchmark from 26 weekly compounded
  simple returns using 365.2425 days/year. For each candidate, bootstrap
  paired weekly vectors with 20,000 seeded circular-block samples of 2 and
  4 weeks separately. Report the two one-sided percentile lower bounds
  at `0.05 / 3` per block size (Bonferroni over the frozen candidates).
  Passage requires **both** stress lower bounds to exceed +3 percentage
  points versus the total-return index, stress return to exceed the unfiltered
  venue baseline, no wipe and stress adverse drawdown below 25%. Include
  absolute returns, marked/adverse drawdown and simulated one-year frequency
  of 50% peak drawdown using 7-/14-day blocks. Low power or wide intervals
  mean insufficient evidence, not proof of no edge; even passage only merits
  independent replication and does not change the paper or live desk.

After the end, download and archive once from `backend/`, then verify an
identical offline result. Keep normalized inputs private where required.

```sh
(
  set -e
  uv run --locked python -m scripts.sp500_panel_holdout --save-input holdout-inputs.json > holdout.json
  uv run --locked python -m scripts.sp500_panel_holdout --read-input holdout-inputs.json > holdout-replayed.json
  test -s holdout.json
  cmp holdout.json holdout-replayed.json
)
```
