# External quant repository evaluation — OpenBB, qlib, daily_stock_analysis

**Date:** 2026-12-06. **Decision: no runtime or research dependency is adopted.**
The useful parts are already covered by narrower HedgeFund machinery, or they do not
match the platform's execution and validation contract. This is a rejection of
wholesale integration, not a claim that the upstream projects are poor.

## Scope and method

The evaluation covers the three repositories requested by the owner:

| Repository | Inspected revision | License today | Verdict |
|---|---:|---|---|
| [`openbq-org/OpenBB`](https://github.com/openbq-org/OpenBB) | `97d575e` (`develop`, 2026-11-29) | Apache-2.0 since the v5 line | **Reject adoption**; keep as a future macro/fundamentals candidate only |
| [`microsoft/qlib`](https://github.com/microsoft/qlib) | `5435523` (`main`, 2026-10-08) and PyPI `pyqlib 0.9.7` | MIT | **Reject framework adoption**; use as design reference only |
| [`ZhuLinsen/daily_stock_analysis`](https://github.com/ZhuLinsen/daily_stock_analysis) | `d1cd25c` (2026-12-06) | MIT | **Reject adoption**; no quant-engine fit |

HedgeFund's adoption bar is not "is the project popular". A dependency has to add
measured coverage or correctness without weakening the existing contract:

- strictly causal features and fills;
- validation through the existing permutation / confidence-interval / walk-forward gate;
- SQLite provenance and append-only research records;
- Nautilus as execution authority;
- multi-venue crypto perpetuals, funding, leverage, margin and risk rails;
- operation on the owner's small host without a large always-on dependency surface.

OpenBB was already measured in the time-boxed M1 experiment in
[openbb-evaluation-2026-11-26.md](openbb-evaluation-2026-11-26.md). qlib and
`daily_stock_analysis` were inspected from fresh shallow clones; qlib was additionally
installed into a throwaway `/tmp` venv for a dependency-cost measurement. No HedgeFund
runtime dependency was installed or changed.

## OpenBB

The existing measured verdict stands: **do not adopt**.

Measured facts from the M1 experiment:

- Yahoo covered the concrete HedgeFund universe used in the experiment: 15/15 symbols
  and 3/3 exotic FX pairs.
- OpenBB's working path for those symbols was `provider="yfinance"`, meaning the same
  Yahoo backend HedgeFund already calls directly.
- Free non-Yahoo fallbacks were broken or too narrow for the needed universe: Cboe 403,
  Nasdaq missing even SPY historicals, no UCITS coverage, and ECB redundant because the
  app already reads the ECB feed directly.
- UCITS ETF composition, the one degraded area in the current system, was not covered
  by the free OpenBB ETF providers.
- OpenBB's normalized dividend payload dropped dividend currency, while HedgeFund
  explicitly depends on per-row dividend currency.
- Cost measured then: about 780 MB and 220+ packages, with a 10-28 second import/build
  penalty after extension changes.

Current-source inspection changes the license note, not the verdict. The v5 repository
has moved from the old AGPL line to Apache-2.0, and the current upstream positioning is
a data-integration platform for analysts, quants, MCP servers, REST APIs and AI agents.
That is a good shape for a data terminal, but HedgeFund does not need another terminal
or integration bus. It needs narrowly measured loaders behind the existing data store.

**Re-evaluation trigger:** if HedgeFund adds a macro/fundamentals reader, OpenBB's
IMF/OECD/Fed/Treasury/SEC-style provider surface becomes relevant again. Any such test
must use concrete failing symbols or concrete new data types, not a general assumption
that OpenBB has broader coverage.

## qlib

qlib is a serious AI-oriented quant research platform, but it is the wrong layer to
adopt here.

### What is genuinely strong

- a complete research workflow from data handler to model, strategy, backtest and report;
- Alpha158/Alpha360-style benchmark feature sets and many model implementations;
- expression-based feature construction and point-in-time data concepts;
- portfolio optimization and nested execution research;
- active work on configuration/artifact safety in current source.

These are useful ideas, but HedgeFund already implements the parts that matter most to
its correctness contract: causal feature builders, a vendored Alpha101/GTJA191 factor
zoo, factor quantiles, multiple-testing correction, walk-forward ML training,
champion/challenger promotion, validation ledgers, and Nautilus execution behind an
anti-lookahead harness.

### Why adoption does not clear the bar

1. **Dependency cost is disproportionate.** Installing PyPI `pyqlib 0.9.7` into a
   scratch venv on 2026-12-06 produced **191 installed distributions and 1096 MiB**.
   The dependency surface includes MLflow, Redis/Mongo clients, LightGBM, cvxpy,
   Jupyter/nbconvert and plotting/tooling packages. HedgeFund's target host is a small
   owner-operated machine and the project is already carrying Nautilus, sklearn,
   statsmodels and skfolio only where scoped.
2. **The data plane is not HedgeFund's data plane.** qlib expects its own converted
   binary calendar/instrument store. Public examples center on daily equity data;
   the README notes that the official dataset download is temporarily disabled and
   points users at a community source. Its crypto collector uses CoinGecko daily
   series and its own README says the crypto dataset supports retrieval but **not**
   backtesting because it lacks OHLC data. HedgeFund's trading edge depends on
   continuous intraday crypto candles, Hyperliquid instrument metadata, perpetual
   funding, leverage and venue-specific execution constraints.
3. **The execution model does not replace Nautilus.** qlib backtests are valuable for
   equity research, but they are not authority for HedgeFund's perpetual paper desks:
   no native cross-venue margin model, no funding settlement semantics, no Hyperliquid
   oracle/mark distinction, and no enforcement of the existing next-bar causal fill
   harness. Replacing or shadowing Nautilus would split evidence across two execution
   truths.
4. **The validation philosophy is weaker than the current gate for this use case.**
   qlib provides workflow/backtest infrastructure; HedgeFund's bottleneck is honest
   validation under multiple testing, embargoed walk-forward evidence and paper/live
   divergence. Importing a second large workflow would make that harder to audit, not
   easier.
5. **The marginal feature value is mostly redundant.** Alpha158 is a useful reference,
   but HedgeFund already carries broad causal alpha families and a feature zoo with
   stricter NaN/lookahead discipline. Copying another fixed feature block would add
   search breadth, not correctness, and the existing gate has already shown that more
   unvalidated factors are not evidence.

**What remains useful:** qlib is a design reference for benchmark feature sets,
point-in-time data handling and artifact-safety boundaries. If a future research ticket
needs Alpha158 specifically, implement only the small causal feature subset in HedgeFund's
own operator discipline, declare it as a factor family, and pass it through the existing
phase-A/phase-B gate. Do not add the qlib dependency to do that.

## daily_stock_analysis

`daily_stock_analysis` is a broad AI stock-analysis product: multi-market daily equity
data aggregation, LLM-generated decision reports, notification channels, web/desktop
clients, scheduling and backtesting of textual operation advice. That is a different
product from HedgeFund.

Useful engineering ideas visible in the repository:

- explicit data-quality/degradation metadata rather than silently fabricated fields;
- per-source failure isolation and stale flags;
- a typed factor contract with versioning and warnings;
- evaluation of whether historical LLM advice was directionally correct.

Those ideas are already aligned with HedgeFund's provenance-first design, and the parts
that matter are either present or belong as small local contracts rather than a vendor.

Reasons not to adopt it:

1. **Asset and timeframe mismatch.** The project is for long-only daily equity analysis
   across A/H/US/JP/KR/TW/AU markets. HedgeFund's active trading plane is intraday and
   perpetual-crypto-first, with Hyperliquid equity/index/gold instruments as a separate
   venue path. The DSA crypto/commodity context is explicitly deferred in its own
   cross-asset reader.
2. **No execution authority.** Its backtest engine evaluates long-only daily-bar outcomes
   of textual advice. It does not model shorting, leverage, funding, margin, order intents,
   exchange constraints, kill switches or risk rails.
3. **LLM-reporting overlap.** HedgeFund already has trading agents, memory, budget controls
   and insight persistence. Importing a second LLM orchestration/reporting stack would
   create parallel prompts, channels, persistence and configuration.
4. **Dependency and platform cost.** Its requirements pull in many market/provider/bot
   stacks. On this Linux/Python 3.12 evaluation environment, `uv pip compile
   requirements.txt` failed before installation because the `longbridge>=4.0.5,<5`
   marker-selected requirement has no compatible wheel for this host's glibc 2.35 /
   x86_64 Linux platform (the available manylinux wheels require glibc 2.39). That is
   not a defect to fix here, but it is evidence against making it a HedgeFund dependency.
5. **Different correctness object.** DSA evaluates whether advice text was right;
   HedgeFund evaluates whether a strategy's causal net returns survive statistical and
   execution gates. The former cannot validate the latter.

**What remains useful:** borrow the *discipline* of explicit factor/data-quality contracts
when HedgeFund adds new screeners or LLM-visible evidence payloads. There is no code or
dependency to integrate now.

## Integration decision

No upstream package is added and no upstream code is vendored.

This is the conservative quant decision: all three repositories are useful in their own
problem shapes, but none adds measured coverage or correctness inside HedgeFund's current
shape. The existing bottlenecks are validated alpha, venue-complete data, execution truth,
paper soak evidence and capital allocation — not a shortage of large frameworks.

Future adoption is allowed only through a narrower experiment with a declared acceptance
test:

- **OpenBB:** concrete macro/fundamental fields or concrete symbols that yfinance/ECB/
  issuer/justETF/trackinsight fail to cover;
- **qlib:** a named model or feature family, reimplemented or isolated without importing
  the framework, and compared through the existing validation gate;
- **daily_stock_analysis:** a named contract or evaluation pattern that fills a proven
  hole in HedgeFund's evidence payloads, implemented locally without the product stack.
