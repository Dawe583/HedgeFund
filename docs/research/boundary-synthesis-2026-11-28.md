# Boundary synthesis — where the search for the first edge actually stands

Date: 2026-11-28, after the L-family verdict. Successor to
`boundary-synthesis-2026-11-27.md`, written before the instrument revision
re-measured H/J/K and before G's relocation clause produced L. Companions:
`program-2026-11-26.md` (governance and all amendments),
`quantitative-audit-2026-11-28.md` (the instrument audit),
`jk-revised-instrument-verdict-2026-11-28.md`,
`h-verdict-revised-instrument-2026-11-28.md`, `g-verdict-2026-11-28.md`,
`l-verdict-2026-11-28.md`. Every number below is a ledger row or a verdict
document; nothing is a paraphrase of hope.

## 1. State of the program after the families

### The ledger, exactly

716 rows in `search_ledger` (ids 1–716), 659 phase A and 57 phase B.

| phase | rejected | untestable | validated | error |
|---|---:|---:|---:|---:|
| A | 581 | 36 | 26 | 16 |
| B | 49 | — | 8 | — |

The 26 phase-A validations decompose honestly: 6 are F7 rows in the voided
`dev_z` era (ids 242–261 — evidence of nothing, documented), 2 are K baskets
that failed the predeclared final-window criterion and were never eligible
for phase B (rows 606, 608), 1 is J's row 604 — a legacy-instrument pass,
never confirmed, re-measured dead on the corrected instrument — and 17 are
L-carry in-sample rows, of which 15 are the canonical grid (rows 687–701)
and 2 are duplicate instrument-repair artifacts of one BTC cell (rows 684,
686; rows 683/685 are the repair errors, recorded and not counted).

Before L, the program ran **42 phase-B confirmation rows with zero passes**
— the audit's count at row 608, unchanged since: every pre-L phase-B row
in the ledger is a rejection. All 8 validated phase-B rows that exist are
L-carry (rows 704, 705, 706, 708, 709, 711, 714, 715).

### What the L positive is

**BTCUSDT delta-neutral funding carry validates out-of-sample in every
configuration measured** (2025-11-01 → 2026-11-26, the premium-compression
era the family was designed to be tested against). Rows 702–716:

| row | cell | sharpe | CI lower | wf | clears own power line |
|---|---|---|---|---|---|
| 714 | always-on BTC | 4.25 | 2.46 | 5/5 | yes, decisively (MDS 1.89) |
| 711 | r42-b50bp BTC | 3.67 | 1.81 | 3/5 | yes (MDS 2.25) |
| 708 | r42-b30bp BTC | 3.38 | 1.39 | 3/5 | yes (MDS 2.42) |
| 704 | r21-b30bp BTC | 2.44 | 0.57 | 3/5 | no — power-limited positive (MDS 2.64) |
| 705 | r21-b50bp BTC | 2.36 | 0.55 | 3/5 | no — power-limited positive (MDS 2.64) |
| 715 | always-on ETH | 2.99 | 1.59 | 4/5 | yes (MDS 2.01) |
| 709 | r42-b30bp ETH | 1.71 | 0.14 | 3/5 | no (MDS 2.48) |
| 706 | r21-b50bp ETH | 1.61 | 0.07 | 3/5 | no (MDS 2.54) |
| 712 | r42-b50bp ETH | rejected (CI −0.08) | | | |
| 702 | r21-b30bp ETH | rejected (CI −0.95) | | | |
| 703/707/710/713/716 | SOL, all five cells | rejected — capture flat-to-negative | | | |

Mechanism comparison, measured: the always-on control beats the hysteresis
filter wherever the premium exists (BTC 4.25 vs best-filtered 3.67; ETH
2.99 vs 1.71). The causal regime logic the family was built to test is a
cost center, not an edge, at this resolution — the premium's sign flips
are slow enough that the filter pays more in transitions than it saves.
Capture in the compressed era ran +2.3–3.8% total against in-sample mining
of +8.6–9.7%/yr: the premium compressed and the capture survived it at
reduced size.

### What the L positive is NOT

Per the verdict's own section, restated because everything downstream
depends on it:

- **Not a license to trade, paper or live.** The program's rule stands: a
  validated cell is research evidence. The pipeline to production passes
  through the paper desk and the mandate machinery, and neither has a
  carry-book shape today. The kernel is single-instrument by design; the
  two-legged composite L trades does not exist in it. Operationalizing L
  is engineering work the declaration explicitly did not budget.
- **Not five independent wins.** The five BTC rows share one funding tape
  and differ only in filter parameters — evidence of robustness to filter
  choice, not replication. See §3.
- **Not a structural-premium measurement.** One market era cannot
  distinguish "longs pay shorts as a structural transfer" from "one long
  bull-ish funding regime". BTC was positive in all 13 in-sample quarters
  with means compressing from 16–22%/yr to 1–6%/yr through 2025-26; SOL
  was negative through most of 2025. That is the strongest persistence
  evidence the window can carry, and it is still one era.
- **Not a capital-efficiency claim.** All numbers are per unit of notional
  per side at 1x. At leverage 1 the BTC book earns ~3%/yr on ~2x capital
  tied up — under the risk-free rate. The edge exists per notional;
  whether it clears the desk's hurdle is a portfolio decision, not an
  edge verdict.

## 2. The boundary — what is closed, what is open

"Closed" here means: closed as measured, on the best instrument the
program has built, at the resolutions the mechanism can be honestly
measured at. Resurrection of any closed direction requires a new
declaration with a genuinely different mechanism and its own budget —
never a retune of dead cells.

### Closed

- **Directional funding carry (G).** 16/16 dead (rows 667–682: 14
  untestable, 2 rejected). The mining decomposition is the verdict's
  core: funding_pnl +13.1, price pnl −130.3 per hundred units on the
  best cell — the transfer is real and pays exactly as designed, but the
  uncrowded side of funding is systematically short the trend, and the
  direction costs ten times what the carry pays. Dead as timing; relocated
  to pure carry capture, which is what L measured.
- **The hourly families (F5, F7, F8, F9, F12).** Fading 1h extensions
  loses gross (F5: 48/48 negative, mean Sharpe −2.00). Continuation —
  F5's mirror — validated 6 cells in-sample in the voided `dev_z` era and
  died out-of-sample (Sharpe −0.31 across the board). The ML forecaster
  measured genuine in-sample entry skill (random-entries null p = 0.0)
  that retained ~1/25 of its strength out-of-sample; the rolling-retrain
  variant (F12) is the strongest death the program has measured: mean
  in-sample Sharpe −4.55, and the zero-cost counterfactual settled the
  cause (−12.19% vs −12.21% net — the signal is anti-predictive, costs
  exonerated). The persistence measurement explains the shape: segment-1/2
  correlations of +0.06…+0.14 on crypto tapes decay to zero by segment 5.
  At the hourly scale the cost break-even is 0.37% per round trip and the
  information decays faster than the horizon that could pay for it.
- **Multi-week trend (H).** Dead in 14 years of GLD (all six cells
  rejected, Sharpe −0.43 to −1.48, rows 555/558/561/564/567/570 — the
  GLD legs of the interleaved original grid) and dead in two certifiable
  years of crypto (all twelve cells rejected on the revised instrument,
  rows 655–666). The literature's most replicated anomaly does
  not reproduce in the universes the data plane carries, at the horizon
  the family declared it.
- **Fast daily trend and its basket composites (J, K).** Measured
  rejection on the revised instrument: 0/18 J cells, 0/4 K baskets
  (rows 633–654). Nearest misses and why they stay dead: j-trend-L5-e1.0
  SOLUSDT sharpe +0.34, perm p 0.000, but 24 trades < 30 minimum;
  k-basket-L5-e1.0 sharpe +0.73 with bootstrap CI lower −1.11. The
  ensemble-mean signal that justified the family (+0.35 on synthetic
  paths) was what the pre-registration feared: an artifact of the shallow
  tape's noise floor.
- **The alpha zoo's directional claims (F10, F11).** Real cross-sectional
  structure in-sample (28/292 alphas significant, mean |IC| ~0.08 at
  t-stat ~15) that does not project into time-series entries (phase A mean
  Sharpe −0.23, 0/20) and does not survive basket execution out-of-sample
  (0/2 confirmations).
- **F2's original funding-carry rows** — voided as evidence, not merely
  dead: perp funding joined onto a spot frame, an instrument that exists
  nowhere. The rows stand; they measure nothing.
- **The production catalog as-is.** 16/16 production-parameter cells
  rejected over 365 days, verdicts invariant across two engines. No
  strategy has been promoted; the lifecycle is untouched.

### Open — and what shape each openness has

- **Persistence of the funding premium.** Not a research-cell shape: the
  question "is the premium still positive" is a monitoring question, not
  a signal. The compression trend is measured (BTC quarterly means
  16–22%/yr → 1–6%/yr); whether compression continues to zero, or the
  premium is structural at a reduced level, is what quarterly measurement
  answers and no sweep can.
- **Capital efficiency of L.** Open as a portfolio question: leverage 3
  on the perp margin yields ~6–9%/yr on deployed capital against
  liquidation management in violent rallies. Nothing about this is an
  edge question; it is the question that decides whether the edge is
  worth its capital.
- **Execution idealization.** Entry-at-settlement assumes fills at the
  settlement instant, measured zero times against live fills. Predicted
  funding is published ahead and majors are deep, so the assumption is
  operationally plausible — and unmeasured. Paper-trading capacity
  estimation is the honest next instrument if the direction is ever
  operationalized.
- **Venue concentration.** The entire measurement is Binance USD-M. The
  edge IS the venue's mechanism; exchange failure, funding-mechanism
  changes, or delisting kill the book regardless of what the tape says.
  Cross-venue replication would be new data-plane work and a new
  declaration.
- **F13's idle machinery.** Declared, built, never run: its premise was
  conditional on F12, and F12 is dead at the strongest measured strength.
  The alpha-augmented ML direction is substantively closed with the ML
  program; the 12-cell budget sits unspent behind a premise that no
  longer exists. Resurrecting it requires a new premise, not a key-turn.
- **Structural vs slow regime.** Irreducible with current data — recorded
  as a prior in the declaration, never upgraded to a measurement. Only
  time (persistence monitoring) or replication speaks to it.

## 3. Multiplicity accounting — rows are not hypotheses

The ledger counts 716 rows because counting is the discipline. The
independent statistical content is much smaller, and the honesty of the
program depends on not confusing the two:

- **716 rows ≈ 16 mechanism-level experiments.** The mapping, one
  experiment per bullet item: multi-week trend across resolutions (F1 ∪ H
  — one mechanism cluster; the H verdict records that H and J share one
  bot, one timeframe and one window, the five overlapping configurations
  producing numerically identical verdicts, and the union reads as 30
  distinct cells, not 36); fast daily trend (J); the portfolio-level
  re-ask of J (K); funding-carry directional (G); funding-carry
  delta-neutral (L); mean reversion at regime scale (F5); continuation
  (F7); regime-gated continuation (F8); volatility breakout (F4);
  cross-sectional trailing-return basket (F3); the ML forecaster frozen
  (F9); the ML forecaster rolling (F12); the alpha zoo per-symbol (F10);
  the alpha zoo as basket (F11); the catalog control (F6); F2's rows are
  voided and count as zero. Depending on how aggressively correlated
  mechanisms merge, the count is 14–16 — dead except for L, not 716
  trials.
- **Within L, the independent experiments are three — BTC, ETH, SOL — not
  fifteen.** The five per-symbol cells share one funding tape per symbol
  and differ only in filter parameters. The multiplicity-corrected reading
  of the verdict is: BTC positive at high confidence, ETH marginal
  (power-limited positives plus two rejections), SOL dead. The ledger
  counts all 30 rows; the verdict reads them as three.
- **The correction that matters operates at phase B.** Selection pressure
  lives in phase A, where hundreds of correlated cells are screened; the
  gate's joint false-positive rate per cell is far below any single
  test's 0.05, but over the program's full screen the expected number of
  lucky phase-A passes is large — which is exactly why phase B exists and
  why each candidate gets one shot. Luck does not repeat on demand; the
  L positive repeated across the compression era it was designed against,
  on a virgin window no selection step ever touched.
- **What the accounting does not show.** Several historical phase-B rows
  were exploratory or inherited from earlier methodology; the audit's 42
  pre-L confirmations do not mean 42 adequately powered tests failed —
  13 of 29 phase-A→B pairs were underpowered deaths, indeterminate as
  written (power-reread, 2026-11-27). Nor does one positive in ~16
  mechanism tests reach any family-wise significance floor by itself:
  the strength of the L result is not its multiplicity-adjusted p-value
  across the program — it is that the hypothesis was derived from a
  measured decomposition (G's +13.1/−130.3) before the family was
  declared, the grid was frozen before measurement, the in-sample pass
  was predicted trivially and the out-of-sample test was the only
  measurement that mattered, and the result clears its own power line
  decisively on BTC. That is what a pre-registered positive looks like;
  it is also exactly one positive, at reduced size, in one era, on one
  venue.

## 4. What the program says about direction — honest recommendations, no promises

1. **Do not retune, re-grid, or resurrect anything closed.** Every closed
   family died on the best instrument the program has built, at budgets
   declared before measurement. A genuinely different mechanism is a new
   declaration with a new budget — that door is open and cheap; the
   retune door is closed and expensive in exactly the currency the
   program exists to protect.
2. **L's next instruments are not research cells.** If the direction is
   ever operationalized, the honest sequence is: paper-capacity
   measurement of settlement-time execution (the zero-times-measured
   assumption), capital-efficiency and liquidation analysis (the
   portfolio question), and a persistence-monitoring cadence for the
   premium (the monitoring question). None of these fits the search
   ledger's shape; all of them are engineering the declaration
   deliberately did not budget. Treating any of them as a sweep cell
   would be a category error.
3. **Do not spend F13.** The machinery is built and idle behind a dead
   premise. Leaving it unspent is the correct accounting, not waste.
4. **The ledger is the product, now with one positive in it.** The
   program's honest-expectations section predicted the most likely
   outcome was a budget spent with nothing validated. What happened is
   one mechanism-level positive in ~16 independent experiments, at
   reduced size in the compressed era, hedged with four irreducible
   caveats — and 716 rows of evidence that cannot flatter us. The
   boundary question is narrower than at the program's writing and the
   answer is no longer zero. It is also not yet a number anyone can
   trade on, and this document does not pretend otherwise.

What this synthesis deliberately does not say: that the search is over,
that L will persist, that the premium is structural, or that the desk
should build the carry book. Those are four separate questions, three of
them unmeasurable by any instrument the program currently owns, and the
fourth a capital-allocation decision that starts where research ends.
