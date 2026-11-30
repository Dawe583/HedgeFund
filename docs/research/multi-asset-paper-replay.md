# Multi-asset historical paper replay

**Question:** Can a diversified momentum rule beat the dividend-reinvested
S&P 500 by 3 percentage points a year after trading and financing costs?
This is an ETF proxy study, not evidence about execution on Hyperliquid.

- **Universe:** SPY, QQQ and IWM (broad equities); XLF and XLU (sector
  equities); GLD (gold); TLT (Treasuries). Use liquid, longstanding fund
  exposures rather than hindsight-selected individual stocks. The fixed
  roster still does not represent a survivorship-free universe of funds.
- **Windows:** 2007–2018 development, 2019 through October 2026 test. Warm-up
  starts January 2006 and October 2017, respectively. Download no test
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
| 252-session momentum | 5.48% | 22.33% | Yes |
| 126-session momentum with macro filter | 7.20% | 24.32% | Yes |
| 1.25× 126-session momentum with macro filter | 8.03% | 30.49% | No |

Across 3,020 development sessions, the S&P 500 total return CAGR was
7.12%. The test evaluates the 126-session rule without the macro overlay;
the two filtered variants were only tested on development data.

- Code SHA-256: `eecf292cb71b1d7bceec095aba817ddbc1143f6fc4e296e7a0fc45e643af0be4`
- Development input roster SHA-256: `9f48ab76fcc1251e4b70cf2da558ad857cfe1179e29bd6364e2e7db5618ea4e6`
