# Multi-asset historical paper replay

**Question:** Can a diversified momentum rule beat the dividend-reinvested
S&P 500 by 3 percentage points a year after trading and financing costs?
This is an ETF proxy study, not evidence about execution on Hyperliquid.

- **Universe:** SPY, QQQ and IWM (broad equities); XLF and XLU (sector
  equities); GLD (gold); TLT (Treasuries). Use liquid, longstanding fund
  exposures rather than hindsight-selected individual stocks. The fixed
  roster still does not represent a survivorship-free universe of funds.
- **Windows:** 2007–2018 development, 2019 through October 2026 test. Warm-up
  starts December 2005 and October 2017, respectively. Download no test
  outcomes before writing the development selection. Start each book flat;
  no carryover or test-window parameter selection. Prior S&P 500-only
  research overlaps this test; this is a split for this study, not wholly
  untouched market history.
- **Strategies:** at the first trading session close each month, allocate
  one-third of target gross to each of up to three funds with the highest
  strictly positive return over 126 or 252 sessions, using the previous
  close. Unallocated funds hold cash at zero yield. Two variants use the
  126-session ranking but halve gross when VIX is at least 25, the
  10-year yield has risen at least 50 bp over 63 sessions, or the Moody's
  Baa credit spread to Treasuries is at least 3 pp; one targets 1× in
  normal conditions, the other 1.25×. All references are lagged two NYSE
  sessions, with a source age cap of seven calendar days.
- **Execution:** Yahoo dividend-adjusted daily ETF OHLC and total-return
  benchmark (`^SP500TR`), Cboe VIX closes and Yahoo Treasury yields
  (`^TNX`, `^IRX`, in percent) plus FRED daily credit spreads
  (`BAA10Y`). Use market observations rather than revision-prone GDP/CPI;
  vendor history is not a vintage archive and corrections remain possible.
  Verify cash dates against the frozen NYSE calendar; no substitutions.
  Apply costs to absolute notional traded, including final liquidation,
  at 5/15 bp per side (base/stress). Charge borrowed cash at the lagged
  three-month bill yield, floored at zero, plus 250/450 bp annual spread;
  accrue over elapsed calendar days. Simultaneous ETF lows bound adverse
  marks conservatively and trigger a modeled wipe at 25% maintenance for
  a borrowing book. No taxes or impact beyond the stated cost assumptions.
- **Selection:** rank the four variants by development stress CAGR amongst
  those with no wipe and adverse drawdown below 30%. If none qualify, test
  the smallest adverse drawdown for diagnosis only. Freeze the winner
  before loading any test returns; compare only that candidate against the
  S&P 500 total return and passive SPY and monthly equal-weight ETF
  controls on the test set. No test-runner selection among candidates.
- **Decision:** require both one-sided 95% paired circular block-bootstrap
  lower bounds (3 and 6 months; 20,000 draws each) on annualized excess to
  exceed +3 pp, no wipe and stress adverse drawdown below 30%. The sole
  inference is for the development-selected strategy; control comparisons
  are descriptive. Report actual-period CAGR, marked/adverse drawdown and
  modeled 252-session frequency of a 50% peak drawdown using 20-/60-session
  blocks. Low power or failure to pass is not proof of zero edge. Even a
  pass would need independent replication before any paper promotion.

## Selection frozen before reading the test window

| Development rule | Stress CAGR | Stress adverse drawdown | Eligible |
| --- | ---: | ---: | --- |
| 126-session momentum | 8.56% | 24.32% | Yes — selected |
| 252-session momentum | 5.65% | 22.33% | Yes |
| 126-session momentum with macro filter | 7.20% | 24.32% | Yes |
| 1.25× 126-session momentum with macro filter | 8.03% | 30.49% | No |

Across 3,020 development sessions, the S&P 500 total return CAGR was
7.12%. The test evaluates the 126-session rule without the macro overlay;
the two filtered variants were only tested on development data.

The [original selection](https://github.com/Dawe583/HedgeFund/commit/81c1ae6)
preceded the test download. Review found the 252-session candidate skipped
January 2007 because it lacked two prior closes. Extending development
warm-up by a month corrected its CAGR from 5.48% to 5.65%; the winner and
decision were unchanged on the original archived test rows. No test data
were refreshed or used to choose the correction. The hashes below are for
the corrected run.

- Code SHA-256: `1372f3e7911aec6aadc48b716e18c6cc4ebe673ffecec7571a4e2491bc37c504`
- Development input roster SHA-256: `0d1e46af46c459488c8baf78a1147640853a0ad5119d415c5b77b4b32a66357e`

## Test verdict: no outperformance

January 2, 2019–October 30, 2026, 1,969 NYSE sessions. All return
and drawdown figures below include modeled costs where applicable.

| Book | Base CAGR | Stress CAGR | Stress net return | Stress excess | Stress marked/adverse drawdown | Modeled 50% drawdown (20/60 days) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| S&P 500 total return | 16.97% | 16.97% | +240.87% | — | 33.79% / — | 0.05% / 0% |
| Passive SPY | 16.85% | 16.82% | +237.49% | −0.15 pp | 33.72% / 35.11% | 0.05% / 0% |
| Monthly equal weight | 13.12% | 13.05% | +161.19% | −3.91 pp | 25.16% / 27.65% | 0% / 0% |
| Selected 126-session momentum | 10.29% | 9.64% | +105.47% | −7.33 pp | 24.98% / 28.50% | 0% / 0% |

The selected strategy missed +3 pp; its lower bounds were −14.05 pp and
−13.80 pp. It reduced drawdown relative to passive SPY, but lagged
the equal-weight control and had higher adverse drawdown. No test book
borrowed or wiped; the levered candidate did borrow during development
and was screened out. The bootstrap frequencies are conditional on the
observed paths and cost model, not estimates of actual ruin probability.
This study validates neither individual stocks nor Hyperliquid fills,
basis, funding, or venue liquidation. No desk settings changed.

## Reproduce

From `backend/`, capture into a fresh private directory. The test runner
checks the development selection and code fingerprint before loading
test data. Vendor corrections may affect a fresh download; the normalized
archives and per-source hashes in each JSON report pin the original inputs.

```sh
(
  set -e
  out=$(mktemp -d)
  echo "$out"
  uv run --locked python -m scripts.multi_asset_replay develop --lock "$out/selection.json" --save-input "$out/development-inputs.json" > "$out/development.json"
  uv run --locked python -m scripts.multi_asset_replay test --lock "$out/selection.json" --save-input "$out/test-inputs.json" > "$out/test.json"
  uv run --locked python -m scripts.multi_asset_replay develop --lock "$out/selection.json" --read-input "$out/development-inputs.json" > "$out/development-replayed.json"
  uv run --locked python -m scripts.multi_asset_replay test --lock "$out/selection.json" --read-input "$out/test-inputs.json" > "$out/test-replayed.json"
  cmp "$out/development.json" "$out/development-replayed.json"
  cmp "$out/test.json" "$out/test-replayed.json"
)
```

Both offline replays matched byte-for-byte in the cloud. Archive file
SHA-256 hashes:

- Development: `dfe039eeffb57ca1d752fa8cf1e91ffbd166a6ee3f7694ffd121f1421d0ba8c3`
- Test: `1b606fef7dc080169effc8270b1aad8e7018a5c83c3144c18d5f31c86134aad5`
