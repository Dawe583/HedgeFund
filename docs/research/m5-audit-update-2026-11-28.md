# M5 audit update — 2026-11-28, before the soak

Companion to `live-readiness-audit-2026-11-26.md` (the audit), which this
document updates but does not rewrite — every original claim stands where
nothing contradicts it. Written at the point the 90-day plan's weeks 11–12
prescribe (`plan-90day-2026-11-27.md`: "divergence budget measurement and
the M5 audit update"), **before the control-plane soak re-run**: the soak
has not launched, so items 2–3 below carry what the negative-control load
run established, and will be re-scored against soak evidence when the
window closes (`paper-soak-runbook-2026-11-28.md` §9). Nothing here is
extrapolated without being labelled; every fact carries its file, commit
or measured row.

**Updated verdict up front: still NOT READY for any live pilot — but for
a shifted reason.** On 2026-11-26 the overriding reason was "no validated
edge exists". That is no longer true: the L-family measured the program's
first positive the same day (`l-verdict-2026-11-28.md`, ledger rows
686–716). The overriding reason is now the inverse of the original: **an
edge exists that the operational system cannot even run** — the kernel is
single-instrument, the desk's live data path carries no funding, and the
carry book has no rosterable shape (`paper-soak-runbook-2026-11-28.md` §1
item 1). Separately, the operational plane itself is hardened well beyond
what the audit measured — mark-to-market rails, restart-surviving
kill-switch latches, a calibrated veto/provenance plane, write-plane
authentication — but the three items that no amount of desk engineering
closes (real-venue adapter, statement reconciliation, tax) stand exactly
where they stood.

---

## 1. Status of every audit item

### §1/§2 — fill models, fee and slippage honesty — IMPROVED, partially measured

| audit claim | state 2026-11-28 | evidence |
|---|---|---|
| zero spread in replay, structurally zero fill deviation in sandbox | unchanged structurally — and now **measured calibrated, not merely asserted**: 27/27 entries at exactly 0.0 lag and 0.0 ticks deviation; 19/27 exits at 0.0, the 8 protective closes at −0.46 to +0.49 ticks, correctly classified as shared execution cost, no budget breach | `negative-control-first-load-2026-11-28.md` divergence section |
| slippage flat 2 bps, "a placeholder that no measurement yet constrains" | **model improved, honesty caveat intact**: cost curve v1 prices each fill by the filling bar's own width, in all three engines, capped at 25 bps, degenerate bars falling back to the floor. Magnitude remains a *declared pessimistic assumption* — no fill data exists anywhere to fit it — so the audit's "unconstrained by measurement" verdict still stands; the placeholder is now stress-shaped instead of flat. Participation is deliberately absent (sizing is volume-blind) | commit `f2e979e` (cost curve v1), `943a361` (intrabar fills priced off the previous closed bar — parity by construction, restarts honest) |
| API backtest vs validation fill divergence | **closed as a divergence**: the interactive backtest and walk-forward folds now run the kernel's close-of-bar truth — one fill truth, what the UI shows is what validation measured | commit `ee3c84c` (fill-model unification) |
| funding **completely absent from every backtest verdict** | **closed on the research plane**: dated settlement with signed rate and mark-price notional (`quantity × mark × rate`), settlement-before-fill ordering at equal timestamps, funding booked into trade P&L and the equity curve without double-counting; windows clipped to `CERTIFIABLE_FUNDING_START` = 2023-11-01 because earlier marks were never published; sweep and CLI paths share one join helper | `quantitative-audit-2026-11-28.md` instrument revision funding-events-v1/fine-exec-v1; commits `b300d56` (load_frame join), `afb6f79` (dated settlement), `8ca7288`/`386e622` (fine execution stream) |
| funding absent from the **live desk data path** | unchanged — zero funding references in `desk/`; klines and bookTicker only. This is now load-bearing, not incidental: it is one of the four pieces of unbudgeted engineering that keep L out of the roster | `paper-soak-runbook-2026-11-28.md` §1 item 1 |
| queue position, partial fills, venue latency, rate limits | unchanged — structurally unmeasurable without a real adapter; sandbox truth confirmed calibrated by the control load, real-venue evidence still n=2 | audit §1 stands |
| margin non-binding by construction, liquidation unknown | unchanged | audit §1 stands |

### §3 — reconciliation — UNCHANGED, honestly

`trading_institution_id` is still unset (checked in `data.db` settings
2026-11-28: no such row; the institution table still holds exactly
`id=1, BitGet`). The reconciliation surface still reads `no-mapping`.
What the control load added: the engine-side ledgers now demonstrably
reconcile *exactly* under load — entries + closes accounting to zero
open positions, 48 = 48 flat-emission accounting, equity written inside
close events — so the provenance half a statement-ingestion seam would
reconcile against is proven to close arithmetically. The seam itself
does not exist. Item 6 stands open.

### §4 — the capital question — framing stands, the venue analysis is overtaken

The four decision-points (which account, how much, funded how, venue
choice) remain the correct shape and are unanswered — deliberately: the
plan orders the written answer *after* the soak. But the audit's
venue-choice reasoning is now materially incomplete in a way the audit
could not have known: §4 weighed IBKR-vs-crypto-perps as a *convenience*
question. The validated edge settles it as a **mechanism** question: L's
edge *is* the Binance USD-M funding mechanism — "the edge IS the venue's
mechanism" (`l-verdict-2026-11-28.md` caveat 3). A pivot to IBKR would
not merely discard the evidence base; it would discard the edge itself,
which has no existence outside perp funding. The design's IBKR-leading
non-recommendation (`hedge-fund-os.md` §11) survives only as a candidate
for *future non-carry strategies*, never for L.

### §5 — tax — UNCHANGED, open

Nothing moved; nothing was permitted to move. `tax.py` remains a declared
flat estimate with no derivatives knowledge, and the prohibition on
guessed perp rules stands. Professional advice in the owner's
jurisdiction before the first live order — the close condition is a
written answer, and there is none. **The control load did add one relevant
fact**: the ledger now demonstrably records net-of-fees P&L to the cent
(pnl + fees = qty·Δprice on every checked trade) and funding settlement
rows exist venue-dated in research — the records-to-support-it half of
the audit's mitigation is measurably stronger, the advice half is not.

### §6 item 1 — a validated edge exists — **PARTIAL: yes in research, no in the pipeline**

What changed, with numbers verbatim from the ledger:

- `l-carry-alwayson` BTCUSDT, phase B out-of-sample window 2025-11-01 →
  2026-11-26: **validated, Sharpe 4.255, CI lower 2.4645, walk-forward
  5/5** (row 714); ETH 2.99 / 1.59 / 4/5 (row 715); SOL rejected
  everywhere; every hysteresis-filtered cell at-or-below always-on where
  the premium exists. First positive in the program's history
  (`l-verdict-2026-11-28.md`).
- The audit's close condition was "permutation p < 0.05, bootstrap CI
  lower > 0, walk-forward consistency, ≥30 trades — the gate enforced in
  code". Reading honestly: the CI/walk-forward legs are met decisively;
  the permutation and ≥30-trades legs are **NULL by construction** for an
  accrual book — permanent positions, no trade ordering exists to permute
  (amendment recorded in every L row's reasons: rows 686–716). The edge
  passed the relevant statistical test for its book shape, not the
  trade-strategy gate verbatim — the gate's shape predates accrual books
  and an honest update says so rather than pretending compliance.
- **The operational half fails completely**: L cannot be registered,
  validated through the CLI, or booted. The kernel is single-instrument
  by design, the desk carries no funding, settlement-aware pair execution
  and an accrual divergence budget do not exist — operationalizing is
  engineering the declaration explicitly did not budget
  (`l-verdict-2026-11-28.md` "What the verdict does NOT say";
  runbook §1 item 1). Until it exists, "validated edge" means a research
  fact with zero operational consequence, and every downstream item that
  assumed a rosterable edge is blocked by *engineering* rather than by
  evidence.

### §6 item 2 — soak verdict — **PARTIAL: repair complete, the re-run has not happened**

The first truncated soak stands as written (`soak-2026-11-26.md`). What
landed since: the runbook is rewritten against the CLI that exists and
its core loop rehearsed end-to-end on a scratch database the same day —
boot, seed, first bar, SIGTERM, final STATUS, clean exit inside 25 s
(commit `1700aa5`, `paper-soak-runbook-2026-11-28.md` §8). The negative
control is registered in the production roster (2026-11-27 22:49 UTC) and
the launch defect class of the first soak (900 s staleness against 4h
bars) is closed by construction. **What did not happen**: the 24h window
itself — no soak directory exists beyond `soak-2026-11-26`, no desk
process runs at the time of writing. The host question moved: Pi
deployment machinery landed complete in-tree (systemd units, backup
timer, bootstrap/deploy scripts — commit `d40f6d2`,
`deployment-and-access.md` §12), but there is no Pi on the network; the
supervisor topology the watchdog's exit-3 path needs exists as units,
not as a machine. Item 2 stays open pending the window itself.

### §6 item 3 — order-path evidence at scale — **PARTIAL: the plane is calibrated, scale is not reachable yet**

The audit's n=2 stands for real venues. What is new and material: the
**sandbox side of the measurement system is now calibrated under load**
(`negative-control-first-load-2026-11-28.md`, commit `ab7c3ff`): 2400
contiguous bars through the production data path, 95 signals, 27 trades,
provenance complete to the emission, divergence readings exactly the
structural zeros the venue model implies, both rail classes firing with
full inputs, kill-switch drill executed through the operator write path,
and — the calibration point — **zero gross edge measured in a control
constructed to have zero gross edge, net negative by exactly the cost
drag**. A measurement system that finds no edge in the control is the one
the desk can trust with a strategy that has some. The two defects the
load surfaced are both closed or characterized: the control's draw-key
unit dependence repaired and pinned digit-for-digit across ingestion
units (commit `6aacca6`, postscript in the load document); the desk
kill-switch restart hole repaired (commit `cc06f22`, below). What is NOT
moved: distributional comparison (30-per-side bar), entry-lag
distribution, and anything about a real venue — those still require the
soak's weeks of accumulation and ultimately item 5.

### §6 item 4 — mandate machinery — **unchanged in substance, hardened in perimeter**

`strategy_mandates`, `audit_ledger`, `audit_signoffs`: all zero rows
(measured 2026-11-28), correctly — no human-gated transition past paper
has lawfully existed. The machinery is exactly as the audit recorded it,
with one perimeter change: the write plane the mandate administration
lives on is now behind a shared bearer (`TRADING_ENGINE_TOKEN`,
constant-time, fail-closed 503 without the token, the six write endpoints
covered, frontend forget-and-re-ask on 401 — commit `2b75315`,
`tests_trading/test_write_auth.py`). This closes the deployment design's
"real auth deferred to the M5 audit" line (`deployment-and-access.md`
D18) for the write surface. The item's open half is unchanged and not
engineering: the owner's read-and-signed audit, meaningful only once
items 1–3 make consent meaningful.

### §6 item 5 — real-venue execution adapter — **OPEN, untouched**

Not one line of adapter, key management, rate-limit or reject handling
exists, exactly as the audit recorded. The one adjacent change: what the
adapter would first *trade* is now known — and it is a two-leg funding
carry, not any of the four kernel strategies. That makes the adapter
strictly harder than the audit imagined (pair execution, funding
streams, settlement semantics) and simultaneously makes it the
load-bearing item: every other open item assumes it or is idle without
it. Close condition unchanged: testnet wiring behind the DeskNode seam,
the structurally-zero fill-deviation reading becoming a real measurement
for the first time.

### §6 item 6 — reconciliation against real statements — **OPEN**, see §3 above.

### §6 item 7 — tax/legal resolution — **OPEN**, see §5 above.

## 2. What the machinery now guarantees — the positive side, extended

Everything the audit's §7 listed still stands. Measured additions since,
each with its commit or evidence document:

- **Rails measure marked equity, not realized-only.** Per-bar
  mark-to-market in both the kernel harness and paper; the kill-switch
  trips intra-position and `flatten_on_kill` force-closes at the
  tripping bar's close (commits `3bb3ad9`, `4c6d867`). The audit-era
  hole — an open position deep underwater moving no rail — is closed;
  the gap-through-stop week that blew past 12% with every rail green
  (`whole-system-analysis-2026-11-27.md` F-4) now moves the rails while
  it happens.
- **The kill-switch trip survives restart, on both engines.** Paper:
  `b1a9660`. Desk kernel (defect 2 of the control load): `cc06f22` —
  per-bot persisted latch written at trip time, boot re-arm fail-closed,
  `reset_kill_state` as the single un-kill path, operator release
  re-baselining the peak so the reset can actually reset, regression-proven
  across two real desk processes over one database. The audit-era claim
  "restarting the process must not be a risk reset" is now true of the
  desk it most matters for.
- **The operational plane ran under load and calibrated.** First time
  ever: veto tape, divergence measurement, signal/trade/equity ledgers,
  heartbeats, worker flock — 2400 bars against expectations known by
  construction, everything firing with inputs attached, absence honest
  where absence is correct (`negative-control-first-load-2026-11-28.md`).
  The audit's "operational plane has never run under load" is no longer
  true.
- **Write-plane authentication exists** where the design deferred it to
  this audit (`2b75315`; the read surface stays open by design).
- **The research instrument is venue-honest**: candle rows carry venue
  labels assigned by re-fetch verification, never assumption (commit
  `98ca246`); funding windows certify or refuse; fine execution shrinks
  the settlement/exit ambiguity from a day to an hour; power is estimated
  in the verdict's own units (`quantitative-audit-2026-11-28.md`).
- **The deployment topology exists as running-config-ready units**,
  backup machinery verified against the live database, restore automated
  but undrilled (`d40f6d2`, `deployment-and-access.md` §12) — the audit's
  host concerns are answered in-tree, awaiting hardware.

## 3. What this update does NOT change

Stated plainly so no reader over-reads the positive half:

1. The verdict is unchanged: **not ready, no pilot, no venue, any size.**
2. Items 5–7 (adapter, statement reconciliation, tax) are byte-for-byte
   as open as on 2026-11-26. No engineering since the audit touches them,
   and none of the hardening above substitutes for any of them.
3. Item 1's movement is real but narrow: a validated edge the pipeline
   cannot hold is evidence, not a candidate. Nothing in the roster is
   closer to `candidate_live` than it was; `candidate_live → live`
   remains impossible without mandate and signoff, as it must.
4. The capital question stays unanswered **by deliberate ordering** —
   the plan requires the soak first. This update changes nothing about
   that ordering; it records that the venue-choice leg of the question
   now has a mechanism answer the audit did not have.
5. The soak will move items 2–3 or it won't; this document is the
   pre-soak baseline, and the post-soak pass belongs in the soak's own
   evidence log, not retrofitted here.

## 4. Ordered path forward — the audit's item ordering, re-stated with the new shape

The audit closed with "items 1–7, in order". The ordering survives; the
content of the first move changed:

1. **The L-operationalization decision** — build the carry book into the
   pipeline (two-instrument book abstraction, live funding ingestion,
   settlement-aware pair execution, accrual divergence budget) or
   explicitly decline it. This is a budgeted-engineering decision the
   declaration deferred, and it now gates everything: without it the
   validated edge is permanently unmeasurable by the system that
   validated it.
2. The control-plane soak on a supervised host — continuity, restart
   drill, veto/signal tapes, watchdog behavior — feeding the divergence
   budget within the n it can honestly have.
3. The capital question in writing (after the soak, never before),
   venue leg now constrained by the mechanism fact.
4. The venue adapter against testnet — the item that turns every
   structurally-zero sandbox measurement into a real one.
5. Statement ingestion and per-fill reconciliation.
6. Tax/legal resolution before the first live order.
7. The owner's signoff — this audit, its update, and the evidence
   beneath them, read and consented to.
