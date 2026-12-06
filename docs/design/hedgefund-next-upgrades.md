# HedgeFund: next paper-platform upgrades

Keep execution paper-only. Do not add a fourth trading engine until the three
existing books produce reproducible results after costs. `randomctl` is a
control, not a source of alpha.

1. **Operations and recovery.** Give each runner and collector one supervisor.
   Add a dashboard health strip with deployed SHA, last closed bar, last
   heartbeat, restart count and backup age per service. Verify recovery by
   restoring a backup to a scratch host and rebooting the Pi. Do not enable
   optional cloud sync until its configuration and data scope are reviewed.
2. **Ledger and chart provenance.** Publish per-book cash, realized P/L, fees,
   funding, marks, FX and unrealized P/L from one reconciliation. Persist
   initial SL/TP, subsequent amendments and the actual exit reason. Extend
   the chart with a paginated audit timeline. Never reconstruct missing
   historical levels from exit prices or add paper equity to real net worth.
3. **Market data and execution.** Track venue, pair, instrument type, event
   time and ingestion time. Reconcile signed trade coverage against official
   bars. Treat exchange holidays separately from outages. Compare simulated
   fills against recorded spread, available depth, funding and latency; leave
   unsupported inputs unknown.
4. **Research and allocation.** Use identical execution assumptions in replay
   and shadow mode. Compare TradFlow and DataMomentum with the control and
   passive baselines on held-out periods. Require at least 30 trades,
   permutation p < 0.05, a positive lower 95% bootstrap Sharpe bound and a
   profitable majority of walk-forward folds before calling a result
   validated. Aggregate common exposures across all three books before
   allocating additional paper capital.

Order of work: recovery and reconciliation first; capture the tick tape in
parallel; validate strategies only after enough clean evidence accumulates.
