- [x] Restore all three paper snapshots into an isolated directory and check integrity.
- [x] Test macro and news fallback and point-in-time feature selection.
- [x] Compare validation evidence and run regression checks.
- [x] Verify the Pi baseline and recovery drill. Track post-push release checks in the deployment session.
- [x] Verify CI and portal deployment status on the correct GitHub repository.
- [x] Exercise shared paper limits and restart failure reporting with isolated books.
- [x] Verify news event time alignment and report missing horizons.
- [x] Check Vercel and cloud gates; verify final revision and deployed versions in the release session.

## Native Quant Core - proposed work

See [sequence and estimates](plan.md) and [acceptance criteria](../docs/design/native-quant-roadmap.md).
IDs are dependencies in execution order within each stage unless noted.
Waves 1-3 evidence and the open decision rules: [strategy decision matrix](../docs/research/strategy-decision-matrix-2026-12-20.md).

- [x] 1A Offline: replay duplicate, reconnect, missing-hour and out-of-order fixtures; freeze expected counts.
- [x] 1B pilot: isolate local trades/BBO capture, verify overlap replay, exclusive writer and immutable Parquet revisions.
- [x] 1B tooling: add opt-in user service with a disk floor; no live process installed.
- [ ] 1B Extract one independent collector; validate archival replay and writer fencing on a private shadow stream.
- [ ] 1C After physical power repair: verify stable power, backup service revision, restore and worker isolation.
- [ ] 1D After 1B and 1C: rehearse and authorize coordinated paper rollout; check orders, heartbeats and rollback.
- [x] 1D tooling: report individual protective-order acknowledgements and terminal events.
- [x] 1D tooling: refuse a web-only switch when worker units still resolve the shared release pointer.
- [x] 2A tooling: report four volume/count windows, signed coverage and individual gap reasons without asserting verified signs.
- [ ] 2A Reconcile four consecutive 24h windows per market with official candles and event provenance.
- [x] 2B tooling: expose last TradFlow signal evaluation bar and reason in runner status.
- [ ] 2B Verify feature readiness, continuity and explicit no-trade reasons after a desk restart.
- [ ] 3A Freeze matched ARM64/x86-64 benchmarks; identify the largest end-to-end cost.
- [ ] 3B Run Rust shadow parity and reject any non-equivalent or uneconomic port. (Measured 5.7 % x86-64 / 8.3 % aarch64 slower with exact parity; rejected in [ADR](../docs/research/native-core-decision-2026-12-20.md). Awaits 3A closure per `roadmap_loop.py`.)
- [ ] 3C Exercise native artifact selection, fallback and rollback on both architectures.
- [ ] 4A Version availability, revisions, freshness and source permissions; test future-data invariance.
- [x] 4A tooling: expire RSS context at the same boundary in replay and the live feature adapter.
- [ ] 4B Measure incremental information per source against a frozen baseline with costs.
- [ ] 5A Reconcile marked risk, overlaps, stale inputs and pending orders against all three books.
- [x] 5A tooling: report non-netted marked exposure and separate pending notional on isolated fixtures.
- [ ] 5B Shadow stress scenarios and fault-inject admission races before any policy change.
- [ ] 6A Provision only approved private compute and storage; test access isolation, budget stop and recovery.
- [ ] 6B Reproduce one local run in cloud twice; prove retry idempotence and output parity.
- [x] 6B tooling: repeat a revision-pinned synthetic Nautilus replay in cloud without overwriting the receipt.
- [ ] 7A Pre-register trials, untouched splits, costs and rejection criteria.
- [x] 7A tooling: draft the prospective protocol before opening any holdout.
- [ ] 7B Publish a reviewed, redacted verdict; require separate approval for paper changes.
