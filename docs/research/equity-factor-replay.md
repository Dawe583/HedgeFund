# Historical US equity factor replay

**Question:** Can an investable cross-sectional equity factor fund beat the
dividend-reinvested S&P 500 by at least 3 percentage points a year after
costs? This tests live fund implementation, not a new stock-ranking model.

- **Frozen roster:** one same-provider, US equity ETF per factor, all
  trading before 2014: [VLUE (value)][value], [MTUM (momentum)][momentum],
  [USMV (minimum volatility)][volatility], [QUAL (quality)][quality].
  Use their actual post-inception trading histories. The funds incorporate
  contemporaneous index membership and rebalances; today’s stock
  constituents are not projected backward. The funds themselves were
  selected from surviving products: failed funds are not represented,
  historical index rules can change, and holdings, sector tilts and
  implementation costs cannot be separated from the factor exposures.
- **Chronology:** development January 2014–December 2018; test January
  2019–October 2026. No test ETF prices may enter the development phase.
  Prior studies saw the benchmark in those years, so this is not a
  pristine market-wide holdout. Freeze one fund before reading any test
  prices, and keep all other test ETF returns unscored.
- **Trading:** independently start each window with $10,000, buy at its
  first NYSE session close, and liquidate at the last. The 5/15 bp base/
  stress one-way cost covers modeled ETF spread, commission and slippage
  for a small order. Actual adjusted ETF prices already reflect fund-level
  expenses, trading drag and distribution reinvestment; do not subtract
  fund expenses twice. No financing, borrow, taxes or leverage. The model
  assumes fills at close plus those costs and fractional shares.
- **Data:** use Yahoo dividend-adjusted ETF OHLC and `^SP500TR` closes.
  Require the exact frozen XNYS session grid for all inputs. Passive SPY
  at the same costs is an implementation control; the hurdle is against
  the total-return index without costs.
- **Selection and gate:** choose the highest stress CAGR among funds
  with adverse drawdown below 30%; if none qualify, choose the lowest
  adverse drawdown for diagnosis only. On test require stress adverse
  drawdown below 30%, no wipe and both 95% one-sided lower bounds of
  the paired excess CAGR above +3 pp. Use seeded circular bootstraps
  with 3- and 6-month blocks and 20,000 draws each. Resample gross market
  returns and apply one round trip of costs per path. There is one test
  comparison; the other factors and the SPY control are not alternate
  ways to pass. Report marked/adverse drawdown, wipes and modeled
  252-session frequency of a 50% peak drawdown under 7- and 14-session
  resampling blocks. This is not a calibrated real-world probability.

The result cannot validate a per-stock replication, Hyperliquid execution
or a change to the paper or live desk.

## Development selection frozen before downloading test prices

| Factor fund | Stress CAGR | Stress adverse drawdown | Eligible |
| --- | ---: | ---: | --- |
| VLUE | 6.26% | 23.42% | Yes |
| MTUM | 12.31% | 26.22% | Yes — selected |
| USMV | 10.49% | 38.05% | No |
| QUAL | 8.12% | 37.66% | No |

S&P 500 total-return CAGR was 8.70% across 1,258 development sessions.
The factor ETFs' largest adverse drawdowns included vendor-reported lows on
[August 24, 2015](https://www.sec.gov/file/equity-market-volatility-august-24-2015).
Daily lows are adverse marks, not asserted as fill prices.
MTUM is the only factor fund that will be downloaded and scored on test.

- Code fingerprint: `8df6e77aba6329edcc28ad5ec64a156720060d333d1798b785dd3553370091e8`
- Development roster fingerprint: `66ec20175b8fc8e72367e5ea2065ec1a8cd77f96d10c090dc2579da313fcf07b`

## Test verdict: momentum missed the hurdle

January 2, 2019 to October 30, 2026; 1,969 sessions. The benchmark includes
reinvested dividends. The two funds include modeled entry and exit costs.

| Book | Base CAGR | Stress CAGR | Stress net return | Stress marked/adverse drawdown | Modeled 50% drawdown (7/14 days) |
| --- | ---: | ---: | ---: | ---: | ---: |
| S&P 500 total return | 16.97% | 16.97% | +240.87% | 33.79% / — | 0.05% / 0% |
| Passive SPY | 16.85% | 16.82% | +237.49% | 33.72% / 35.11% | 0.05% / 0% |
| MTUM | 15.60% | 15.57% | +210.26% | 34.08% / 35.20% | 0% / 0.05% |

MTUM lagged the benchmark by 1.40 pp a year in stress. The one-sided
lower confidence bounds on excess CAGR were −8.25 pp and −8.11 pp;
neither exceeded +3 pp and adverse drawdown exceeded the risk limit.
No book wiped. This rejects promotion of this implementation, not the
existence of an equity momentum effect. Value, minimum volatility and
quality were not evaluated on test data. A post-review correction applied
one round trip per bootstrap path instead of resampling entry and exit
fees. It reused the original archived inputs; selection, realized metrics
and the gate decision were unchanged.

## Reproduce

Run from `backend/`, using a fresh private directory:

```sh
(
  set -e
  out=$(mktemp -d)
  echo "$out"
  for phase in develop test; do
    uv run --locked python -m scripts.equity_factor_replay "$phase" --lock "$out/selection.json" --save-input "$out/$phase-inputs.json" > "$out/$phase.json"
    uv run --locked python -m scripts.equity_factor_replay "$phase" --lock "$out/selection.json" --read-input "$out/$phase-inputs.json" > "$out/$phase-replayed.json"
    cmp "$out/$phase.json" "$out/$phase-replayed.json"
  done
)
```

Both cloud replays matched byte-for-byte from the privately retained inputs.
Fresh Yahoo downloads may differ due to vendor corrections or adjustments.
Matching offline output alone checks determinism, not identity with the
published input snapshot. From the capture directory, verify both hashes:

```sh
sha256sum -c <<'EOF'
cb2a7021030fda48dbf150b4603f5404b0c6131676bfcbd59318f3c86463c156  develop-inputs.json
73d1b541236da6166dcef5e99a23e16c8afa7ad6d0719f7f7d8089770976021b  test-inputs.json
EOF
```

A mismatch means the acquisition differs from the published snapshot,
even if its offline run matches. The price archives are not redistributed.

[value]: https://www.ishares.com/us/literature/fact-sheet/vlue-ishares-msci-usa-value-factor-etf-fund-fact-sheet-en-us.pdf
[momentum]: https://www.ishares.com/us/products/251614/ishares-msci-usa-momentum-factor-etf
[volatility]: https://www.ishares.com/us/literature/fact-sheet/usmv-ishares-msci-usa-min-vol-factor-etf-fund-fact-sheet-en-us.pdf
[quality]: https://www.ishares.com/us/products/256101/ishares-msci-usa-quality-factor-etf
