# The capital question — decision structure draft, Arc A weeks 11–12

Date: 2026-11-28. Status: **evidence-inventory draft — not a decision**.
The decision is the owner's, and the 90-day plan sequences it explicitly:
"the capital question answered in writing — after the soak, never before
it" (`plan-90day-2026-11-27.md`, weeks 11–12). This document exists so that
when the soak closes, the decision can be made against complete evidence
rather than assembled ad hoc. It recommends nothing. Every number cited is
a ledger row, a verdict document, or arithmetic labeled as arithmetic.

Companions: `l-verdict-2026-11-28.md` (the positive this document exists
because of), `boundary-synthesis-2026-11-28.md` (program state),
`paper-soak-runbook-2026-11-28.md` (what the soak can and cannot measure),
`live-readiness-audit-2026-11-26.md` (the M5 gap list) and its update
`m5-audit-update-2026-11-28.md` (the pre-soak re-score — consistent with
every citation in this draft and sharper on two points folded in below:
the venue question is a mechanism question, and the validation gate's
shape predates accrual books),
`negative-control-first-load-2026-11-28.md` (the operational plane's
calibration), `docs/design/hedge-fund-os.md` (the constitution),
`docs/design/plan-90day-2026-11-27.md` (the arcs).

## 1. The decision's shape

One validated edge exists (L, BTC carry). The question is not whether the
edge exists — the verdict answers that. The question is whether the edge
is **worth capital**, which decomposes into questions the verdict
deliberately did not answer:

1. **Is there an edge deployable on capital?** — a capital-efficiency
   question (per-notional capture vs deployed-capital yield, leverage,
   liquidation management), not an edge question.
2. **What is missing before any capital deployment?** — an engineering
   and evidence question with a known, ordered list.
3. **What are the honest options?** — three, enumerated in §5, none of
   them "deploy now": (i) paper-only continuation, (ii) the engineered
   path toward a micro-capital pilot, (iii) Arc C closure despite the
   positive.

The design's precondition language is binding throughout: "a strategy
cannot reach capital without evidence" and "a good paper run is a
candidate, not a license" (`hedge-fund-os.md` §11). Nothing in this
document or in the L verdict is a license to trade, live or paper
(`l-verdict-2026-11-28.md`, "What the verdict does NOT say").

## 2. Evidence inventory — what is measured

### 2.1 The positive itself

BTCUSDT delta-neutral funding carry validates out-of-sample in every
configuration measured (`l-verdict-2026-11-28.md`; OOS window
2025-11-01 → 2026-11-26, the premium-compression era the family was
designed against):

| cell | sharpe | CI lower | wf | total return |
|---|---|---|---|---|
| always-on BTC | 4.25 | 2.46 | 5/5 | +3.8% |
| r42-b50bp BTC | 3.67 | 1.81 | 3/5 | +3.2% |
| r42-b30bp BTC | 3.38 | 1.39 | 3/5 | +3.2% |
| r21-b30bp BTC | 2.44 | 0.57 | 3/5 | +2.5% |
| r21-b50bp BTC | 2.36 | 0.55 | 3/5 | +2.3% |

- OOS capture +2.3–3.8% per unit of notional per side at 1x, in the
  compressed era, against in-sample mining of +8.6–9.7%/yr — capture
  survived compression at reduced size (`boundary-synthesis-2026-11-28.md`
  §1).
- Multiplicity-corrected: the five BTC cells share one funding tape —
  robustness to filter choice, not replication. The independent
  experiments are three: **BTC positive at high confidence, ETH marginal
  (best OOS sharpe 2.99 always-on, power-limited or rejected elsewhere),
  SOL dead everywhere** (verdict, multiplicity section).
- The always-on control beats the hysteresis filter wherever the premium
  exists; the causal regime logic the family was built to test is a cost
  center, not an edge. If the family ever trades, it trades always-on,
  and "is the premium still positive" is a monitoring question, not a
  signal (verdict, mechanism comparison).
- This is one positive in ~16 mechanism-level experiments across 716
  ledger rows — and it is what a pre-registered positive looks like:
  derived from G's measured decomposition before declaration, frozen grid,
  virgin OOS window, clearing its own power line decisively
  (`boundary-synthesis-2026-11-28.md` §3).

### 2.2 The capital-efficiency facts — the verdict's caveat 2, verbatim

"All numbers are per unit of notional per side at 1x. At leverage 1 the
BTC book earns ~3%/yr on ~2x capital tied up — under the risk-free rate.
At leverage 3 on the perp margin it earns ~6-9%/yr on deployed capital
against liquidation management in violent rallies. Whether that clears
the desk's hurdle is a portfolio decision, not an edge verdict; the edge
exists per notional regardless." (`l-verdict-2026-11-28.md`)

What this means, as arithmetic and nothing more:

- The carry transfer accrues per unit of notional. At leverage 1 the
  delta-neutral book ties up capital on both legs (~2x per unit of
  notional per side), so deployed-capital yield is roughly half the
  per-notional capture — and lands under the risk-free rate. Leverage 1
  is a capital-negative deployment of this edge at current compression.
- Leverage scales the transfer and the tail risk together. The ~6–9%/yr
  leverage-3 figure is the verdict's own arithmetic; the cost side of
  that figure — liquidation management in violent rallies — is named in
  the verdict and **measured zero times**. No liquidation event occurs in
  any backtest; the margin check in the harness is deliberately
  non-binding (`live-readiness-audit-2026-11-26.md` §1: sandbox leverage
  50 exists to keep margin non-binding). The violent-rally path is the
  one path where the delta-neutral book is not neutral operationally:
  the short leg's margin must be serviced while the position is most
  profitable, and failure to service it is liquidation of the profitable
  leg.
- The compression trend interacts directly: BTC quarterly premium means
  fell from 16–22%/yr to 1–6%/yr through 2025–26. Because leverage-1
  capital yield is roughly half the per-notional capture, compression
  toward zero halves the capital yield per unit of compression — the
  capital-efficiency question is the compression question in disguise.

### 2.3 What the operational plane is worth today

Measured, not extrapolated:

- The decision/provenance plane is calibrated
  (`negative-control-first-load-2026-11-28.md`): under 2400 bars of
  continuous load against a control whose expectations are known by
  construction, provenance reconciles exactly, divergence measurement
  reports structural zeros where the venue model says zero, the veto
  tape fires on both rail classes with full inputs, and the edge
  measurement reports zero gross / negative net — the control's
  construction, nothing more.
- Both defects the load surfaced are repaired since: the control's draw
  keys are unit-invariant (postscript in the same document, commit
  `6aacca6`); the desk kill-switch trip now survives restart, persisted
  per-bot with operator reset (commit `cc06f22`).
- Mandate machinery is built and unarmed: mandate rows (caps include
  `max_order_notional`, `max_exposure`, `instruments`,
  `max_trades_per_day`, `consent_days`, `funding_min`, `funding_max`),
  guard chain, halt sentinel, hash-chained audit ledger; the
  `candidate_live → live` transition refuses without both an active
  mandate and the human audit signoff (`live-readiness-audit-2026-11-26.md`
  §6 item 4). The sentinel blocks a violating order even with every
  software layer bypassed — tested.
- The soak host problem is narrowed but not closed: Pi 4 confirmed as
  the permanent host, systemd units + backup/ops-check machinery written
  and smoke-tested on the Mac (commit `d40f6d2`,
  `deployment-and-access.md` §12) — and the replacement Pi is **not on
  the network**. Nothing has run on real hardware; the restore drill is
  unexecuted.
- The control-plane soak has not yet re-run. Per the plan it precedes
  this decision. Its honest ceiling is written down
  (`paper-soak-runbook-2026-11-28.md` §7): it can prove continuity,
  restart-safety, tape honesty, watchdog behavior; it cannot prove
  production topology on macOS, fill quality at scale (n too small by
  design), or anything about L.

### 2.4 What is structurally unresolved regardless of engineering

Stated once because they bound every option equally:

1. **Structural premium vs slow regime.** One market era cannot
   distinguish "longs pay shorts as a structural transfer" from one long
   bullish funding regime. Recorded as a prior, never upgraded to a
   measurement. Only time (quarterly monitoring) or replication speaks
   to it (verdict caveat 1; boundary synthesis §2).
2. **Venue concentration.** The entire measurement is Binance USD-M. The
   edge IS the venue's mechanism; exchange failure, funding-mechanism
   changes, or delisting kill the book regardless of what the tape says.
   Cross-venue replication is new data-plane work and a new declaration
   (verdict caveat 3).
3. **Execution idealization.** Entry-at-settlement assumes fills at the
   settlement instant, measured zero times against live fills. Predicted
   funding is published ahead and majors are deep — operationally
   plausible, and unmeasured (verdict caveat 4).

## 3. Question 1 — is there an edge deployable on capital?

What the evidence supports stating, no further:

- Per notional, on BTC, in the measured era: yes — capture exists,
  regime-robust across the one compression era measured, at high
  statistical confidence, robust to filter choice.
- Per deployed capital: unresolved, and the resolution is not a number
  the program currently owns.
  - At leverage 1 the answer is measured-ish and negative: ~3%/yr per
    notional on ~2x capital is under the risk-free rate, before any
    operational cost.
  - At leverage 3 the answer is arithmetic (6–9%/yr) against an
    unmeasured cost (liquidation management in violent rallies) that is
    precisely the tail risk leverage introduces. Whether the net clears
    any hurdle cannot be computed from anything the repository contains.
- The deployable universe is one symbol at high confidence. ETH is
  marginal, SOL is dead. There is no diversification inside the family;
  concentration is both a venue fact and a symbol fact.
- The compression trend is the dominant uncertainty in both directions:
  if the premium is structural at a reduced level, leverage-3 capital
  arithmetic may hold; if compression continues toward zero, even the
  leveraged figure halves and then fails — and leverage-1 was never
  viable. No sweep answers this; quarterly monitoring does, on a clock
  no decision can accelerate.

**State of the question: the edge is real per notional; whether it is
deployable on capital is an open portfolio question whose two load-bearing
inputs (liquidation-management cost under leverage, compression
trajectory) are both unmeasured — the first measurable by engineering,
the second only by time.**

## 4. Question 2 — what is missing before any capital deployment

The ordered prerequisite list, merging the audit's seven items
(`live-readiness-audit-2026-11-26.md` §6) with the L-specific blocks the
verdict and runbook name. Items the audit listed generically are re-read
here against the carry book specifically.

1. **A validated edge in the roster — the edge exists; the roster shape
   does not.** The kernel is single-instrument by design; the carry book
   is a two-instrument pair (short perp / long spot or the mirror); the
   live desk data path carries no funding at all (zero funding references
   in `desk/`; kernel funding support exists only in the backtest path,
   single-instrument cash on one leg, not the two-leg composite);
   settlement-aware execution semantics for the pair do not exist; the
   divergence budget has no definition for accrual books (its declared
   vocabulary is directional entry/exit books). Minimum scope per
   `paper-soak-runbook-2026-11-28.md` §1: a two-instrument book
   abstraction in or beside the kernel, a live funding ingestion seam
   (stream plus seed/backfill), settlement-aware pair execution, an
   accrual-book divergence budget. **None of this is budgeted work — the
   declaration explicitly did not budget it. Until it exists, no L soak
   is possible on any host, and no measurement of settlement-time
   execution or capacity is possible either: the instrument that would
   measure the execution-idealization caveat is a subset of the same
   engineering.** One further honest note from the audit update: the
   validation gate's own shape predates accrual books — the permutation
   and ≥30-trades legs of the audit's close condition are NULL by
   construction for permanent positions (no trade ordering exists to
   permute). The edge passed the relevant statistical test for its book
   shape; the gate schema itself needs an accrual-book amendment as part
   of the same engineering (`m5-audit-update-2026-11-28.md` §6 item 1).
2. **The mandate/guard vocabulary does not describe accrual books.** The
   mandate schema structurally contains the fields leverage expression
   would need (`max_exposure`, funding bounds) but the guard chain's
   evaluation semantics — order notional, exposure, instrument allowlist,
   daily count — are shaped for directional entry/exit flow. What a
   mandate means for a passive two-leg accrual book (rebalance cadence,
   margin-transfer bounds, liquidation-defense rules) is undesigned. This
   is design work preceding any armed pilot, not a veto on it.
3. **Order-path evidence at scale — the audit's item 3, re-read.** The
   divergence budget refuses statistics below 30 trades per side for the
   correct reason; a control soak accumulates that sample in weeks, and
   for the carry book the distributional comparison additionally has no
   defined meaning until item 1's accrual-budget definition exists. The
   audit's structural-zero caveat applies double: in the sandbox, per-fill
   deviation from the settlement print is structurally zero — "measured
   zero times against live fills" is the verdict's caveat 4, closable only
   after item 1 plus a real or testnet venue adapter.
4. **A production-grade host.** Pi replacement not on the network;
   deployment machinery written and smoke-tested but never executed on
   hardware; the restore drill unexecuted. On macOS a watchdog exit ends
   the soak rather than remediating — smoke-grade, not production
   topology. What closes this: hardware, then the M6 drill sequence.
5. **Soak evidence.** The control-plane soak has not re-run; the plan
   sequences it before this decision. It calibrates the operational
   plane and the divergence budget against known expectations — it says
   nothing about L by construction, and nothing about production topology
   until item 4.
6. **A real-venue execution adapter** (audit item 5): no keys, no
   authenticated surface, no reject/rate-limit handling — unmeasured by
   construction. Design acceptance: wired to testnet/paper only until
   signoff.
7. **Reconciliation against real statements** (audit item 6): the
   institution mapping is unset (`no-mapping` today); per-fill
   reconciliation and the statement ingestion seam do not exist. For the
   carry book additionally: funding and fee line-items as first-class
   ledger events, since they are the majority of real account movement
   on a perp account.
8. **Tax/legal resolution** (audit item 7): professional advice in the
   owner's jurisdiction on crypto-perpetual derivatives treatment before
   the first live order. Unchanged by anything in this document.
9. **The owner's signed-off audit** (audit item 4): machinery waits on
   consent, not the reverse.

## 5. Question 3 — the honest options

Three. Each stated with evidence for, evidence against, and — explicitly —
the evidence that is missing for it, because the missing evidence is
what the owner is actually deciding to buy or decline. Costs are named
in kind (engineering, evidence-time, capital-at-risk), never estimated in
hours: budgeting is a consequence of the decision, not an input to it.

### Option (i) — paper-only continuation, indefinitely

**Shape:** treat the desk as a permanent measurement instrument. Run the
control soak, keep persistence monitoring of the premium quarterly,
optionally do the L-operationalization engineering *as measurement
infrastructure* (paper-capacity estimation of settlement execution — the
verdict's named "honest next instrument") — but never arm capital.

Evidence for:
- The control plane is calibrated and cheap to keep calibrated; the
  monitoring cadence costs no capital and answers the dominant
  uncertainty (compression trajectory) at the only speed it can be
  answered.
- Nothing in the evidence requires capital to resolve the open
  scientific questions; the two irreducible caveats (structural-vs-regime,
  venue concentration) are capital-independent.
- The design's own sequencing — evidence before capital, gates enforced
  in code — is maximally preserved. No gate is ever tested by real money.
- Paper-capacity measurement of settlement execution (post-item-1) closes
  caveat 4 without a single live order; the execution idealization is a
  paper-measurable quantity once the carry book exists in paper.

Evidence against:
- The audit's item 3 is structurally unclosable in paper at the deep end:
  queue position, partial fills, latency, authenticated-API behavior are
  named in the audit as what paper cannot measure
  (`live-readiness-audit-2026-11-26.md` §1.3). Paper capacity estimation
  bounds execution cost; it cannot certify it.
- If the answer to the capital question is ever yes, every month of
  paper-only operation is capture foregone at the compressed rate —
  arithmetic on the verdict's own numbers, small in absolute terms, real.
- The Pi/host investment and the mandate machinery become pure overhead
  in this world; the deletion test (`plan-90day-2026-11-27.md`) applies
  to machinery with zero users.

Missing evidence for this option — i.e., what choosing it leaves
permanently unknown:
- Whether real execution at settlement matches the idealization closely
  enough for the capture to survive contact with a venue (bounded, never
  certified).
- Whether liquidation management under leverage is operationally feasible
  for one operator in violent rallies (never exercised at all).
- Whether the book's real capacity and the venue's real behavior at pilot
  size match every model assumption (structurally unmeasurable in paper).

### Option (ii) — the engineered path toward a micro-capital pilot

**Shape:** execute the missing list in §4 as a program: L operationalization
(items 1–2) → paper-capacity measurement → host + soak (items 4–5) →
testnet adapter (item 6) → mandate-shape design for accrual books → owner
audit signoff, tax resolution, venue/account decisions (items 7–9) — the
audit already names the capital shape: small enough that the 12%
kill-switch's worst day is a tuition payment, because the pilot's product
is evidence, not return (audit §4). The mandate system's funding bounds
are the designed expression of the cap.

Evidence for:
- The edge is the program's only positive, pre-registered, and cleared
  its power line decisively — the strongest candidate the pipeline has
  ever produced, by construction the only one it will ever produce
  first.
- Every prerequisite on the list is engineering or evidence-gathering,
  not research risk: the list is finite, ordered, and each item names
  what closes it.
- The pilot is itself the measurement that closes what paper cannot:
  the audit's items 3/5/6 are closable only on a real adapter with real
  fills. At tuition scale, the pilot's cost is bounded by design and its
  product is exactly the evidence options (i) and (iii) can never produce.
- The leverage question is separable: a pilot at leverage 1 measures
  execution reality without the liquidation tail; leverage is a mandate
  property approved per strategy (`hedge-fund-os.md` §2), not a property
  of the pilot's existence.

Evidence against:
- The engineering is unbudgeted and large relative to the capture it
  would serve: at leverage 1 the capital yield is under the risk-free
  rate *before* operational cost — the honest leverage-1 pilot is a
  measurement expense with no expected carry profit, which is fine for
  evidence but must not be confused with deployment.
- The leverage-3 path that makes the capital arithmetic interesting is
  the path whose cost side (liquidation management in violent rallies)
  is unmeasured and partially unmeasurable except live. The pilot
  sequence reaches the interesting question last, and may answer it
  negatively after all the engineering is spent.
- Compression is working against the calendar: BTC quarterly means
  16–22%/yr → 1–6%/yr, OOS capture +2.3–3.8% vs in-sample +8.6–9.7%/yr.
  Every quarter of engineering is a quarter in which the premium the
  book exists to capture may compress further. The evidence the path
  produces is about an edge whose size is a moving target.
- Venue and symbol concentration mean the entire investment serves one
  mechanism on one symbol on one venue — no portfolio effect diversifies
  any failure.
- The design's venue non-recommendation conflicts with the evidence base:
  IBKR is the design's preferred first live venue; all execution evidence
  in the repository is Binance perps; a pivot to IBKR discards the soak
  evidence base, and IBKR has no funding-carry mechanism at all — the
  L path is crypto-perp-native, so the design's judgment that crypto
  perps are "the worse first live venue in every dimension except
  convenience" (`hedge-fund-os.md` §11, restated in audit §4) is
  inherited by the only venue where the edge exists. The audit update
  settles the direction of this conflict: a pivot to IBKR "would not
  merely discard the evidence base; it would discard the edge itself" —
  the design's IBKR-leading non-recommendation survives only as a
  candidate for future non-carry strategies, never for L
  (`m5-audit-update-2026-11-28.md` §4).

Missing evidence for this option — what must exist before the pilot
decision itself is real (distinct from the pilot's own findings):
- The operationalization acceptance: two-leg book correctness in paper,
  funding ingestion continuity, settlement execution semantics — none
  started.
- Paper-capacity measurement of settlement execution: deviation of
  achievable fills from the settlement print, at realistic size.
- The liquidation-management analysis: margin-transfer cadence, defense
  rules, cost in violent rallies — design plus measurement, neither
  exists.
- The mandate shape for accrual books (§4 item 2) and the gate schema's
  accrual amendment (§4 item 1).
- The host on the network with the restore drill executed.
- The soak's acceptance table scored (plan sequencing: before the
  decision, and therefore before anything the decision launches).
- Tax/legal written answer; venue/account owner decisions; audit signoff.

### Option (iii) — Arc C closure despite the positive

**Shape:** the closure document the plan pre-drafted for the negative
outcome — executed in the positive one: the corpus as the deliverable,
the toolkit extracted standalone, the researcher agent powered and
measured on the same ledger (`plan-90day-2026-11-27.md`, weeks 11–12
contingency; `whole-system-analysis-2026-11-27.md` §4 Arc C). The trading
pipeline's live ambitions close; the research program's output becomes
the product.

Evidence for:
- The honest economic reading: the one validated edge, at the only
  leverage where it is operationally simple, yields under the risk-free
  rate on deployed capital; the leverage that could fix that introduces
  a tail risk requiring engineering whose cost has no measured bound and
  whose benefit scales with a compressing premium. A rational capital
  allocator can read the evidence as "real, and below the level of
  capital usefulness for this operator" — the closure question this
  decision structure itself names.
- Arc C's output is guaranteed valuable regardless of the tape:
  reputational, not technical moat — one positive in sixteen mechanisms
  with full negative-results provenance is a stronger corpus than zero
  positives, not a weaker one.
- Compression trajectory means the option's cost falls over time: if the
  premium continues toward zero, closure was correct; if it stabilizes,
  the monitoring evidence (cheap, quarterly) can reopen the question —
  closure is reversible in a way deployment is not.
- The single-operator reality is structural, not temporary: liquidation
  management in violent rallies is a 24/7 operational commitment on a
  venue that never closes, and the program's own measurements say
  information at intraday resolutions decays faster than the horizon
  that could pay for it — the operational shape of the only positive is
  the heaviest one the family could have had.

Evidence against:
- It abandons the program's first positive at exactly the point where
  the pipeline worked as designed: evidence gated, verdict honest, the
  positive produced by the mechanism the program predicted (G's
  decomposition → L). Closing on a positive is a different epistemic act
  than closing on exhaustion — it converts "the edge exists" into "we
  decline to find out what it is worth," and the decline is then a
  capital-allocation judgment made with less evidence than option (ii)'s
  first phase would have produced.
- Some missing evidence is cheap relative to closure's finality:
  persistence monitoring costs nothing and is the highest-value-per-cost
  measurement in the entire open list; a closure that keeps monitoring
  is option (i) in honest dress, and a closure that drops it forfeits
  the one input that could change the answer.
- The corpus's credibility as a product partially rests on the pipeline
  being real end-to-end; a pipeline that never once reached a capital
  decision is a weaker artifact than one whose capital decision was made
  with complete evidence — whichever way it went.

Missing evidence for this option — what must exist before closure is
informed rather than premature:
- The compression trajectory across at least the coming quarterly
  monitoring cycles — or an explicit owner decision that the trajectory
  does not change the answer either way.
- A written cost side for option (ii)'s first phase (the
  operationalization scope) — closure without knowing what was declined
  is a decision against a guess.
- The soak's evidence, per the plan's sequencing — the operational
  plane's load calibration is part of the corpus either way, and closing
  before it is measured weakens the artifact the closure exists to ship.

## 6. Cross-cutting facts the decision must hold simultaneously

1. **No option skips a gate.** Under (ii), `candidate_live → live` still
   requires mandate + signoff; under (i) and (iii), no live path exists
   at all. The machinery is indifferent to the choice; the choice is not
   a gate decision.
2. **The soak precedes the decision** — the plan's sequencing, unchanged
   by this draft. This document is therefore evidence-incomplete by
   construction: the soak row in every option's missing-evidence list is
   the plan working as written.
3. **Time-sensitivity is asymmetric across options.** Option (i) buys
   information at the cost of foregone compressed capture. Option (ii)
   spends engineering against a compressing premium. Option (iii) is
   reversible upward if monitoring says stability, irreversible downward
   in evidence-continuity if monitoring lapses.
4. **Nothing here is a number anyone can trade on** — the boundary
   synthesis's closing sentence, restated because it is the precise
   reason this document structures a decision instead of making one.

## 7. What this document deliberately does not contain

- No recommendation, no lean, no weighted scoring. The decision is the
  owner's; the draft exists so the decision is evidence-complete.
- No capital amounts, no hurdle rates, no engineering estimates, no
  deadlines. All four are consequences of the decision.
- No new measurements. Every number is a citation; every inference is
  labeled arithmetic.
- No license, in any direction. The program's rule stands for all three
  options: evidence first, gates enforced, the human decides.
