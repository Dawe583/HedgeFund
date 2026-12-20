# Pi evidence and recovery

Verify books and feeds before changing collectors. Compare the eight registered
strategies on one Pi research snapshot, with disposable verdict stores. Keep
paper processes running and never backfill today's classifications into history.
Check causal ranks, feed failures, and grid isolation before release. A passing
test is not evidence of alpha; report net holdout results separately.

## Cloud verification and paper risk

Run public CI only with synthetic fixtures. Check the deployment job independently
of tests. Keep paper ledgers and credentials on their host. Serialize admissions
across books before submission, and retain pending exposure until the entry is
durable. Test competing admissions, missing evidence and failed rearm. Evaluate
news only after first observation; no promotion from descriptive returns.

# Native Quant Core: delivery plan

Status: proposed, paper only. Baseline `d17a1ed`. The
[architecture and acceptance criteria](../docs/design/native-quant-roadmap.md)
define what to build. [Execution checklist](todo.md) records completion.
Existing recovery checks above are historical, not approval to change a running desk.

## Wave 1-3 completed (2026-12-20)

Waves 1-3 shipped to `main` and are closed as code, not as deployment: baseline
`ddd5fee`, backend gate reported 3372 passed (3379 collected here; the 7-test
gap is not re-derived), frontend re-run 518/518. Correctness fixes across tapes,
backtest fills, feed watchdog and the ScaleDown read-back; the validation gate
reconciled to invariant #14 by restoring the permutation veto (fail-closed,
`6e1501f`); stage 3B rejected with matched x86-64/aarch64 parity evidence
(`5f4ee22`); read-only cross-book marked risk exposed and rendered (`4f13ef3`,
`ddd5fee`); causal `oof_threshold` wired into the paper ML gate (`332ef6b`);
read-only `AgentPrediction` evaluator added (`fbf0dc1`).

Still open and not implied by the above: 1C physical power repair, 1D rollout
(the desk runs `db9e4db`), 2A/2B reconciliation, 3A/3C, 4A-7B. Decision rules
and residual risk: [strategy decision matrix](../docs/research/strategy-decision-matrix-2026-12-20.md).

## Critical path

`1 Data integrity -> 2 TradFlow recovery -> 3 Native core -> 4 Alternative data
-> 5 Portfolio intelligence -> 6 Cloud research -> 7 Alpha validation`

Start with a deterministic fixture, not a deployment. Hardware work and new
data accumulation can proceed in parallel with offline engineering. Do not
advance a production dependency on the strength of a synthetic test. The
existing three-book gate is a pending operational rollout in stage 1, not
the new marked-risk policy in stage 5.

| Stage | Engineering estimate | Deliverable that unblocks the next stage |
| --- | ---: | --- |
| 1 | 6-10 days | Restart-independent collector, replay manifest, power and recovery evidence |
| 2 | 3-5 days | Per-market readiness report with independently checked tape |
| 3 | 8-15 days | One measured native vertical slice shipped or rejected with evidence |
| 4 | 5-10 days | Time-correct dataset and one source ablation |
| 5 | 5-8 days | Shadow marked exposure and risk reconciliation across books |
| 6 | 4-7 days | Bounded private replay job with reproducible outputs |
| 7 | 4-7 days | Audited out-of-sample verdict, including negative outcomes |

Estimate: 35-62 engineering days for a first vertical path, not all feeds,
strategies or rewrites. Re-estimate after stages 2 and 3. Excludes hardware
repair, provider access, procurement, waiting for observations and paper soak.
96 valid hourly buckets require at least four days from a cold start, not
four days from opening a ticket. Statistical sufficiency has no deadline.

## Working agreement

Run tests, native builds, benchmarks and other heavy jobs in the dedicated
Devin Cloud sandbox or CI, not on the owner's Mac. Use shell commands
directly; no inference is needed for deterministic checks. Do not start
redundant full suites from individual agents. Transfer only reviewed source
files against the same base revision. Exclude books, snapshots and secrets.

From `backend/` in the sandbox, `.venv/bin/python ../scripts/roadmap_loop.py`
runs the allowlisted offline checks. Use repeated `--check 1A --check 1B`
for focused checks or `--resume` after interruption on the same clean
revision and environment. The checklist remains authoritative. Local
`graphify-out/roadmap/graph.json` records dependency edges, acceptance
status and separate check results; `history.jsonl` appends per-run evidence.
No check authorizes release. Preserve these ignored files before retiring a
sandbox. Stop on a missing prerequisite, fix one demonstrated cause at a
time and do not repeat unchanged passing work.

## Release-only handoff

After a successful CI run for the exact `origin/main` SHA, download its
artifacts with `gh run download RUN_ID --dir ARTIFACT_DIR`. Use the verified
`frontend` and `linux-arm64` directories with
`scripts/pi-release-promote.sh --artifact-dir ARTIFACT_DIR`. A dry run does
not run tests, build artifacts or touch Pi. Promotion stages source and
artifacts, smoke-tests the Pi and switches only web. A different dependency
lock requires a separately prepared Pi environment; it never compiles
dependencies or Rust on Pi. Leave workers unchanged until the coordinated
rollout and power/backup checks pass.

Web-only promotion refuses units that do not pin all three paper workers to
independent release directories. In particular, an active process's old
working directory is not sufficient evidence: systemd can resolve `current`
again after a crash. Check web process provenance as well as HTTP health.

For a budget-bounded sandbox replay, run from `backend/`:
`PYTHONPATH=. .venv/bin/python ../scripts/verify_cloud_replay.py --output-dir /tmp/hf-replay`.
The command replays only a seeded public synthetic fixture and refuses a
changed result for an existing immutable run ID. It is not strategy evidence.

One integrator owns contracts, implementation and release. One independent
reviewer checks failure modes and evidence; use a second only for disjoint
fixture or documentation checks. No concurrent edits to the same paths.
Keep the owner's model allowlist in the session, not in public CI. Never
silently substitute an unavailable model.

Each checklist item is a separately reviewable change. Pin revision, inputs
and expected behavior first; test the failure before the fix. Keep parity
evidence with the build and raw evidence in private storage. Push reviewed
code only, never the owner's snapshots. Close a stage only after its exit
checks; record an unresolved gate as blocked, not complete.
