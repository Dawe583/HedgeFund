# Paper desk host runbook — owner's PC, then the Pi 4

Date: 2026-11-29. Executable path for roadmap packages **P2** (verify the
roster-driven Binance paper desk from the intended host) and **P3** (make
the paper host repeatable on the Raspberry Pi 4) of
[local-execution-handoff.md](local-execution-handoff.md). Paper only — no
funded orders, no venue credentials anywhere in this document.

**Why the PC first:** Binance USD-M REST returns **HTTP 451** from cloud
egress (re-measured 2026-11-29 from a Devin VM — both the probe and the
runner itself fail, cleanly, `binance klines GET failed: HTTP 451 … not
retryable`). The desk's venue reachability is host-dependent, so the soak
runs where the feed works: the owner's machine. The Pi move comes after
the soak has something to say.

**Venue note:** the desk today ingests Binance feeds for paper
measurement regardless of the future trading venue. Hyperliquid is the
primary trading target (indices, stocks, gold first; crypto secondary) —
that is a separate data path (the Hyperliquid-fed soak in the handoff
baseline) and a separate adapter, not something this runbook installs.

## Verified 2026-11-29, commit `8f985c3`

| check | result |
|---|---|
| P1 test set (`tests_trading` desk/feed/binance/divergence/rails/trailing/hardening/registry/auth files) | 173 passed |
| `fapi.binance.com/fapi/v1/klines` probe from cloud egress | HTTP 451 — `BLOCKED` from this host, as designed |
| P2 scratch roster registration + `resolve_roster_specs` | registers and resolves `randomctl-v1 / BTCUSDT / 1h` |
| P2 runner launch from a 451 host | clean failure, exit 1, no writes beyond scratch |
| `systemd-analyze verify` on all six units | clean (only "path not on this host" warnings — expected off-Pi) |
| P3 restore drill (online-backup API copy + `PRAGMA quick_check`) | `ok` |

Not verified anywhere yet: a closed-bar soak from a host where Binance
answers, a Pi boot, a real backup-push destination.

---

## Part A — run the desk on the PC (P2)

Prerequisites: macOS or Linux shell, Git, uv, curl; clean checkout at
`origin/main`; P1 green (the verified row above, or rerun the handoff P1
block if the tree moved).

### Step 1 — probe the feed route the desk actually uses

```bash
curl --fail --show-error --silent --max-time 15 \
  'https://fapi.binance.com/fapi/v1/klines?symbol=BTCUSDT&interval=1h&limit=2'
```

**Expected:** HTTP 200 with kline rows. HTTP 451 means
`BLOCKED: Binance ineligible from this host` — stop, no proxy workarounds,
no silent venue swap. A REST pass does not yet prove WebSocket data or a
fill.

### Step 2 — scratch roster, resolved config, one foreground runner

```bash
(
  set -eu
  umask 077
  export HF_RUN="$(mktemp -d -t hedgefund-p2.XXXXXX)"
  export TRADING_DATABASE_URL="sqlite:///$HF_RUN/trading.db"
  export TRADING_DATA_DIR="$HF_RUN"
  export TRADING_LIVE_TRADING=false TRADING_AGENTS_ENABLED=false
  printf 'Scratch: %s\n' "$HF_RUN"
  cd backend
  uv run --locked python ../scripts/register_negative_control.py \
    --db "$TRADING_DATABASE_URL" --symbol BTCUSDT --seed 42
  uv run --locked python -m trading.desk.runner >>"$HF_RUN/desk.log" 2>&1
)
```

**Expected:** the printed scratch dir gains `desk-worker.lock` and
`desk.log`; a seeded `randomctl-v1`; 60-second STATUS lines. Bare
`DATABASE_URL`/`DATA_DIR` are ignored — the trading settings read only
the `TRADING_*` names above, and the desk reads its roster from that DB.

Watch until a **new closed 1h bar** advances `bars_processed`; a live
quote or seeded history is not a processed bar. Exit codes: 0 = clean
stop, 2 = another worker owns the lock, 3 = feed watchdog fired (needs a
supervisor to restart into — on a foreground PC run it is a soak end,
not a remediation).

### Step 3 — drills and scoring

Score per the handoff's P2 pass criteria and
[paper-soak-runbook-2026-11-28.md](../research/paper-soak-runbook-2026-11-28.md)
§5–7: restart drill (record the printed `HF_RUN`, point the same env at
it, `test -f "$HF_RUN/trading.db"`, skip registration — appends to the
existing log), HALT file veto, API kill-switch veto and scratch-only
reset. `TRUNCATED` for an externally cut window, `FAIL` for a desk
failure, `INSUFFICIENT DATA` for unexercised behaviors. A graceful Ctrl-C
is not a crash; no open position during restart means re-arm went
unexercised.

A startup plus one new bar is a connectivity smoke, not a soak pass.

---

## Part B — move to the Raspberry Pi 4 (P3)

The design and the machinery already exist:
[deployment-and-access.md](deployment-and-access.md) §5–§9,
`deploy/systemd/`, `scripts/pi-bootstrap.sh`, `scripts/pi-backup.sh`,
`scripts/pi-ops-check.sh`, `scripts/deploy-pi.sh`. This section is the
operating order, not the design.

### Prerequisites on the Pi

- 64-bit Raspberry Pi OS **bookworm or later** — hard requirement:
  `nautilus_trader` ships `manylinux_2_35_aarch64` wheels; a 32-bit
  install cannot run the kernel at all. The bootstrap refuses anything
  else.
- The Binance probe (Part A step 1) run **on the Pi** — 451 there is the
  same hard block.
- SSH from the PC to the Pi working (`ssh-copy-id` once).

### Step 1 — get the tree onto the Pi

From the PC, either `scripts/deploy-pi.sh --host <pi>` (needs the deploy
gate: clean tree, HEAD == `origin/main`; on macOS it also needs GNU
coreutils `timeout`/`gtimeout` or it relies on SSH's own connect
timeout) or a manual rsync with the same committed filter — run it
**from the directory containing your `HedgeFund/` checkout**, and build
the dashboard artifact first or the web unit serves the API but no
frontend (`frontend/dist` is gitignored and travels with the deploy,
it is never built on the Pi):

```bash
# from the directory containing the HedgeFund/ checkout
(cd HedgeFund/frontend && npm ci && npm run build)
rsync -a --filter='. scripts/pi-rsync-filter.txt' HedgeFund/ <pi>:HedgeFund/
```

The filter is the safety piece: `.env`, every `*.db` and journal,
`.git`, venvs and `node_modules` never cross, and `--delete` cannot
touch the Pi's live data.

### Step 2 — bootstrap on the Pi

```bash
bash ~/HedgeFund/scripts/pi-bootstrap.sh
```

Idempotent, safe to re-run. It verifies aarch64 + glibc ≥ 2.35, installs
uv, `uv sync`s the backend, writes `backend/.env` from the example at
`chmod 600`, installs and **enables** the six units (rewritten for the
actual user), caps journald at 100M, and ends with the manual-remainder
list: tailscale auth + key expiry off, ssh keys toward the backup
destination, `backend/.env` contents (`TRADING_ENGINE_TOKEN`,
`HEDGEFUND_BACKUP_DEST`), fstab/swap SD-card measures.

Between bootstrap and step 3 the engine runs with an empty roster and
exits 0 under `Restart=always` — expected noise until the roster is
seeded. On a re-run where `.env` and a roster already exist, the
configured desk starts immediately; that is intended for a real
install, not a scratch rehearsal.

**Tailnet caveat (§4, D18):** until the M5 network-policy middleware
lands, anything that reaches the dashboard can also write — reads and
writes share the port. Keep write-capable peers LAN-side, or accept
that the tailnet view is not read-only yet.

### Step 3 — seed the roster and verify

Register the scratch roster into the Pi's trading DB (same command as
Part A step 2, with `TRADING_DATABASE_URL` pointing at the Pi's file),
then check:

```bash
curl -fsS -m 8 http://localhost:5830/api/health
systemctl is-active hedgefund-engine hedgefund-web   # one line per unit; check each
curl -fsS -m 8 http://localhost:5830/api/trading/status
journalctl -u hedgefund-engine -n 30 --no-pager
journalctl -u hedgefund-ops-check --since today --no-pager
```

**Expected:** health 200; **each** unit active — `is-active` exits 0
when any one unit is, so read the lines; a live heartbeat on
`/api/trading/status` (fresh within 120 s — the same tolerance the
dashboard lamp uses, twice the 60-second STATUS cadence); backup
timer producing a copy every 15 min
under `~/hedgefund-backups` and (once `HEDGEFUND_BACKUP_DEST` + ssh
keys are set) an off-Pi copy.

**Backup scope:** the timer calls `app.backup` and covers the wealth
DB (`DATABASE_URL`) only. A separate `TRADING_DATABASE_URL` file needs
its own backup and restore — handoff P3 item 2 is the drill: one
online-backup copy per file, `PRAGMA quick_check` on each restore.

### Step 4 — host sheet (fill once, keep beside this file)

OS/arch, glibc, storage paths, every DB's owner path, the one
supervisor (systemd — never combine with the cron watchdog scripts for
the same runner), Binance probe result and date, app reachability,
backup destination, restore-drill time.

### Step 5 — drills on the Pi

One restart (`sudo systemctl restart hedgefund-engine` — the flock guard
is inside the runner, a second book cannot form), one HALT drill, and
one restore drill per the handoff P3 block — restore each taken backup
into a fresh scratch file through the online-backup API and run
`PRAGMA quick_check` (verified above). Rehearse the backup timer only in
a disposable account — `pi-backup.sh` writes `~/hedgefund-backups` even
with a scratch URL.

### Cutover rule

One book at a time is a per-host guarantee (the flock is per data dir);
two hosts each running their own scratch desk is allowed while soaking,
but once the Pi is the paper host, stop the PC runner and keep exactly
one desk per roster DB.

## Rollback

`sudo systemctl stop hedgefund-engine` stops the desk; the PC foreground
run (Part A) remains the fallback. A bad deploy is `git revert` + push +
`deploy-pi.sh` — nothing Pi-side to undo.

## Troubleshooting

| symptom | likely cause | resolution |
|---|---|---|
| `HTTP 451` on probe or runner start | Binance ineligible from this host/egress | run from the owner's network; no workarounds |
| runner exit 2 | another worker holds `desk-worker.lock` | stop the other unit/process; the lock is the single-book guarantee |
| runner exit 3 | feed watchdog fired | on the Pi systemd restarts it; foreground it ended the soak — check `desk.log` staleness lines |
| `is-active` fails after bootstrap | `.env` keys empty or uv path | `journalctl -u <unit> -n 30`; fill `.env`, `systemctl restart` |
| ops check flags stale backup stamp | sleeping backup destination | expected if the Mac is asleep — the push is best-effort by design; check `~/hedgefund-backups` stamp |

## Change log

| Date | Change |
|---|---|
| 2026-11-29 | Initial version; P1/P2-setup/P3-restore verified on `8f985c3`, Binance 451 re-measured |
