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

## Local paper restore drill

Run from the backend directory on the Pi, with the parent target directory
private to the service user. Do not point the target at a running book.

```sh
umask 077
mkdir -p "$HOME/hedgefund-paper-drill"
snapshot="$HOME/hedgefund-paper-drill/$(date -u +%Y%m%dT%H%M%SZ)"
uv run --no-sync python -m app.backup --paper "$snapshot" "$HOME/HedgeFund/backend"
test -f "$snapshot/complete"
for book in main crypto tradflow; do
  test "$(sqlite3 -batch -readonly "$snapshot/$book.db" 'PRAGMA integrity_check;')" = ok || exit 1
  sqlite3 -batch -readonly "$snapshot/$book.db" \
    'SELECT count(*) FROM open_positions; SELECT count(*) FROM trades;'
done
```

Each book is a consistent SQLite snapshot; the three are not an atomic
fund-wide transaction. A missing `complete` file means the set is incomplete.
Do not send these snapshots off-host until the destination and scope are
approved. The separate `hedgefund-paper-backup.timer` keeps the latest 24
completed hourly generations in `~/hedgefund-paper-backups`, outside the
wealth backup's rsync tree. Install both unit files and verify a manual first
run before enabling the timer and the updated ops check. Exercising a Pi
reboot remains a separate acceptance check.

On an existing three-book Pi, confirm each runner's effective `TRADING_DATA_DIR`
points to the corresponding directory in the drill. The timer is intentionally
not enabled by single-book bootstrap. After staging the verified code and
installing the units, run `sudo systemctl start hedgefund-paper-backup.service`,
check its journal and inspect the copied databases before running
`sudo systemctl enable --now hedgefund-paper-backup.timer`. Let the service
create the private snapshot root. Confirm TradFlow's user manager survives
logout with `loginctl show-user dawe -p Linger`.
