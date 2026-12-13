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
   a positive lower 95% block-bootstrap Sharpe bound and a profitable majority
   of walk-forward folds. Assess edge against random entries and on untouched
   Phase B data; the order-permutation Sharpe p-value is diagnostic, not a
   veto. Aggregate common exposures across all three books before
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
uv run --no-sync python -m app.backup --restore-paper-drill "$snapshot" "$snapshot-restored"
test -f "$snapshot-restored/complete"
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

## Existing Pi release acceptance

### Shared paper admission

Set `TRADING_THREE_BOOK_BUDGET=1` on all three Hyperliquid workers together
only on a complete three-book installation. Use the same local state root and
service user. Verify the setting in each running process; a mixed rollout is
not protected. The gate adds the existing gross, class and symbol limits to
local checks. It measures absolute entry notional plus pending requests against
summed realized portfolio equity, not live marked exposure or drawdown. It
never resizes, exits or vetoes restart recovery. Missing, nonpositive or stale
(over two minutes) equity blocks new entries.

`data/paper_admissions.db` serializes checks and reservations. Successful ledger
insertion releases a reservation. A crash or failed submission can leave one
behind; `fund_unresolved_entry` is a reconciliation alarm. Inspect `pending`
against all three ledgers and the original order trail with workers stopped.
Do not expire reservations by age or restore a partial set of books and resume.
Use the updated backup command: its completion marker requires the sidecar
when present at capture. Copies are individually consistent, not simultaneous.

### Release checks

1. Record the exact deployed commit and effective working directory and command
   for web, Main, Crypto and TradFlow. Inspect installed unit locations with
   `systemctl show -p FragmentPath -p DropInPaths -p WorkingDirectory UNIT`
   (use `systemctl --user` for TradFlow). Do not replace custom units with the
   single-book bootstrap or run the old single-engine deploy blindly.
2. Confirm three distinct existing book paths under the state root, one worker
   per book, and no parallel cron launcher. Keep the original paper balances
   and book IDs. Confirm live trading is false and the crypto leverage cap is
   at most 8x before starting the release. Protect databases, WAL files,
   lock files, HALT files and env files from any code copy.
3. Stage the branch in a separate release directory, build there, and run the
   backup/restore drill against the current state root before switching any
   process. The scheduled backup unit must use that same state root; use a
   systemd override if the Pi's checkout layout differs. Preserve the
   previous release and switch only the verified code path.
4. Verify `/api/health` and each `/api/trading/status?book=...`. Run the ops
   check and confirm the backup timer's next run. Check that each expected
   bot processes a newly closed bar and no longer reports a stale feed.
   A service reported as active is not proof of new market data.
5. Certify a fresh TradFlow tape window for each market using the read-only
   command in the estimator audit. Exercise a logout and a controlled reboot,
   then verify books, open positions and automatic restarts. Test Vercel
   separately: authenticated Pi-first request, then fallback without Tailscale
   from a test browser. A fallback must show the actual snapshot timestamp;
   neither the Pi API nor the private snapshot may become public.

## Pi release installer

`scripts/pi-release-install.sh` is the supported host-side installer for the
three-book paper release. Copy the verified release tree to the Pi, run
`uv sync` in its `backend/`, then run the installer on the Pi as the service
user:

```bash
bash scripts/pi-release-install.sh ~/.local/share/hedgefund-releases/current
```

The installer writes only host-local configuration under
`~/.config/hedgefund/`. It points the web service and every trading control
plane at the owner's central SQLite database `~/HedgeFund/backend/data.db`,
keeps the three isolated paper books in `data/`, `data-crypto/` and
`data-tradflow/`, and points ScaleDown state plus notes at the same central
state root so a release switch does not erase them. It installs systemd units
for web, Main, Crypto, and seven ScaleDown agents, plus the user unit for
TradFlow. Secrets stay only in `~/HedgeFund/backend/.env`; the installer does
not read or copy them.

Use `--no-restart` to install without restarting anything. Without that flag
the installer enables and restarts the complete supervised set. Verification:

```bash
curl -fsS http://localhost:5830/api/health
for b in main crypto tradflow; do
  curl -fsS "http://localhost:5830/api/trading/status?book=$b"
done
systemctl is-active hedgefund-scaledown-research hedgefund-scaledown-news \
  hedgefund-scaledown-alerts hedgefund-scaledown-digest \
  hedgefund-scaledown-events hedgefund-scaledown-filings \
  hedgefund-scaledown-postmortem
```
