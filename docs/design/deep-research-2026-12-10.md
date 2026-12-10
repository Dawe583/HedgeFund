# Deep research — platform state and forward priorities (2026-12-10)

Scope: whole-repo review after the three-book Pi release (`e990377`): wealth
plane, trading plane (main/crypto/tradflow), quant data plane, ScaleDown AI
planes, research validation, evidence portal, deployment. Sources: live Pi
state, the full-file inventory (.ua scan: 999 code files, backend 770,
frontend 208), the binding architecture docs, and this cycle's incidents.

## 1. Where the platform actually is

The infrastructure is ahead of the research. The platform now has:

- Three isolated paper books under systemd, one supervisor per runner, with
  centralized state, backup/restore drills, and an ops check — the operations
  plane is close to the standard of a small real fund.
- A quant data plane (124k bars, 839k funding rows, 647k features,
  derivatives, orderbook, options, on-chain) ingesting continuously.
- A validation gate enforced in code, an append-only search ledger (716
  rows), and a public evidence room rendering it.
- Zero validated strategies. The control (`randomctl`) and the candidates
  both trade; nothing has yet cleared the gate after costs.

That last line is the point of everything else. The binding constraint of
the next development cycle is not engineering capacity — it is the absence
of a validated edge. Work that does not either (a) increase the quality or
quantity of validation evidence, or (b) protect the owner's data and the
paper books, is secondary by the project's own doctrine.

## 2. Incidents this cycle and what they teach

1. **Kill-switch migration artifact (fixed live).** Splitting one book into
   three rebased equity to the paper start while rail peaks survived from
   the combined book: a structural 33–52% phantom drawdown that latched
   every kill-switch. Lesson, now a candidate invariant: *any operation
   that rebases book equity must rebase or reset rail peaks in the same
   transaction.* A migration script should call `reset_kill_state` as part
   of the split, not as a discovered repair.
2. **Feed staleness after degraded network.** Engines booted during an
   internet outage never recovered fresh websockets although the network
   healed: the tape replayed overlapping history and `feed_stale` stayed
   true for hours. There is no watchdog that restarts a runner whose feed
   is stale beyond N bar intervals. This is the cheapest reliability win
   available (see P1).
3. **Root-run installer hazard.** The first installer run as root wrote
   `User=root` units with `/root` paths; nothing failed loudly. The
   installer now refuses wrong invocation less silently, but a guard that
   hard-exits when `$USER` is root would have prevented the whole
   misconfigured window.
4. **Cron/systemd duplication.** Three generations of launchers (cron
   scripts, loose nohup copies, systemd units) coexisted. The installer now
   retires the cron lines itself; the lesson is that any new runner must
   enter the world as exactly one supervisor entry, never as a script plus
   a migration promise.

## 3. Codebase health — mechanical findings

From the deterministic inventory (no LLM batch pass — see §7):

- ** oversized modules worth splitting:**
  - `backend/app/tools.py` — 5 792 lines. The chat tool surface in one file;
    the highest-churn file in the wealth plane. Split by tool domain
    (ledger/prices/analytics/trading-read).
  - `backend/app/schemas.py` — 3 556 lines of Pydantic in one module.
  - `frontend/src/components/Trading.tsx` — 2 783 lines; the trading tab is
    several panels compressed into one component (rails, positions, ledger,
    chart). Split per panel; the API layer already supports it.
  - `backend/app/advisor.py` 2 483, `crud.py` 2 231, `routers/trading.py`
    1 941, `kernel.py` 1 659 — watch, do not split yet.
- **Test mass is real** (2 962 backend tests green this cycle) but the
  trading plane's integration coverage is thin exactly where the incidents
  were: boot-time rearm, feed recovery, migration-time rail rebasing. Those
  are harness-level tests, cheaper than the incidents they prevent.
- **`backend/data.db` discipline held** throughout — no test touched the
  real database; the validation runs used the central store by design and
  the research candles in research.db, per doctrine.

## 4. The research plane — honest assessment

- The validation CLI works end-to-end on the Pi (the batch harness validates
  scalp/hft/meanrev/breakout/tradflow/rustquant/modeldecision × BTC/ETH/SOL
  4h into the app db). But it is run *by hand*. There is no scheduled
  validation cadence, so evidence accumulates only when somebody remembers —
  exactly the failure mode the ingest-refresh job already solved for
  candles. **The validation plane needs the same cron/grid treatment.**
- The quant store is rich and almost entirely unread by the live
  strategies. The desks trade on bars + agent signals; derivatives,
  funding, order-flow and macro enrichment exist in `quant_data.db` but no
  validated strategy consumes them. Either the enrichment is wired into a
  candidate and measured, or it is storage cost without evidence.
- The ledger's own doctrine (resolution, power labels, void rows) is ahead
  of practice: most families are thin. The highest-value research
  engineering is *measurement throughput*: more candidates through the gate
  per unit time, with identical execution assumptions in replay and shadow,
  on held-out data — not more features.

## 5. Deployment and parity

- Pi is the production data plane; Vercel serves the static evidence room.
  The parity path built this cycle: Pi exports `search_ledger` →
  `ledger_snapshot.json` every 20 min (cron); the Mac pulls it
  (`mac-portal-sync.sh`, launchd, 30 min), rebuilds and deploys. No secret
  leaves the Mac; the Pi never sees a Vercel token.
- Vercel free tier is capped at 100 deploys/day and the cap was hit this
  cycle. Two consequences: (a) the deploy cadence must batch, not fire per
  commit — the sync job already batches; (b) the legacy
  `com.hedgefund.portal-deploy` job deploying on every git commit should be
  reviewed or retired in favor of the batched path, or the cap will keep
  being consumed by noise.
- The Pi portal mirror on `raspi:5831` rebuilds every 30 min from central
  docs+ledger and is the low-latency local view of the same evidence.

## 6. Prioritized program

**P0 — evidence throughput (the only thing that moves the fund).**
1. Nightly validation grid on the Pi (systemd timer): the 21-combination
   batch, writing verdicts into the app db and ledger rows into
   research.db; results surface in the dashboard and the portal on the next
   sync. Guardrail: throwaway-profiled runs in tests stay throwaway; the Pi
   grid writes production verdicts by design.
2. Held-out discipline automation: every grid validation must name its
   untouched Phase-B window in the verdict row, so leakage is visible in
   the portal rather than a matter of memory.
3. Wire one quant enrichment (funding-rate carry is the natural first:
   data already flowing, literature-wide prior) into a candidate and
   measure it through the same gate. One enrichment at a time, never a
   basket.

**P1 — reliability that protects the evidence.**
4. Feed-staleness watchdog: supervisor-level check per runner — if
   `feed_stale` persists beyond two bar intervals, restart the unit and
   count the restart in the ops report. Removes the silent-dead-engine
   failure mode observed this cycle.
5. Migration/rail invariant test: harness test that a book rebasing resets
   or accepts rail peaks; plus the installer's root guard.
6. Off-Pi backup destination decision (`HEDGEFUND_BACKUP_DEST`) — currently
   backups are on the same spindle as the data they protect.

**P2 — codebase leverage.**
7. Split `tools.py` by domain; split `Trading.tsx` per panel. Both are
   merge-conflict magnets and the two highest-churn surfaces.
8. Rebuild the knowledge graph with the trading plane included once the
   subagent pipeline is unblocked (see §7); the scan/batches are already
   computed (52 batches over 1 158 files) and cached in `.ua/intermediate/`.

**Explicitly not yet:** a fourth engine, live-trading anything, optional
cloud sync of paper snapshots, new data feeds. The doctrine stands: no new
machinery until the existing machinery produces reproducible after-cost
evidence.

## 7. Methodology note and deviations

The intended full understand-anything LLM batch analysis (52 batches,
1 158 files) could not be dispatched in this session: the environment's
subagent hook rejects all delegation profiles including the ones its own
message names. Deterministic phases ran completely — scan (1 158 files,
import map), incremental reconciliation (FULL_UPDATE, 338 changed files),
batch computation (52 batches) — and are cached in `.ua/intermediate/`.
This document therefore combines the deterministic inventory with direct
architectural review rather than the per-file LLM semantic pass. The cached
preparation means the LLM pass can resume at Phase 2 the moment delegation
works, at zero repeated cost.
