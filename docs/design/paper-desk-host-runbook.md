# Paper desk host runbook — owner's PC, then the Pi 4

Date: 2026-11-29. Executable path for roadmap packages **P2** (verify the
roster-driven paper desk from the intended host) and **P3** (make the
paper host repeatable on the Raspberry Pi 4) of
[local-execution-handoff.md](local-execution-handoff.md). Paper only — no
funded orders, no venue credentials anywhere in this document.

**Primary desk: Hyperliquid** (indices, stocks, gold — `xyz:` perpetuals;
crypto secondary), per the owner's 2026-11-29 direction. The desk keeps an
isolated book under `<TRADING_DATA_DIR>/hyperliquid-paper/` — its own
registry, trades, worker lock and `HALT` file regardless of
`TRADING_DATABASE_URL` — while the control plane (heartbeats, the
dashboard kill-switch) still reads the configured `TRADING_DATABASE_URL`.
Binance remains an optional venue
(`--venue binance`, default), but Binance USD-M REST returns **HTTP 451**
from cloud egress (re-measured 2026-11-29 — both the probe and the runner
fail cleanly), so that path can only run from the owner's host. The
Hyperliquid public API answers from cloud, which is what made the
verification below possible here at all.

## Verified 2026-11-29, commits `8f985c3` and `7d2e3ae`

| check | result |
|---|---|
| P1 test set (`tests_trading` desk/feed/binance/divergence/rails/trailing/hardening/registry/auth files) | 173 passed |
| Hyperliquid `POST /info {"type":"allMids"}` probe from cloud egress | HTTP 200 |
| HL scratch roster registration into `hyperliquid-paper/desk.db` | `randomctl-v1` on `xyz:SP500`, `xyz:NVDA`, `xyz:GOLD` |
| `python -m trading.desk.runner --venue hyperliquid` | seeded 1500 warm-up bars per symbol on the live tape, `STATUS "venue": "HYPERLIQUID"`, clean SIGTERM shutdown |
| `fapi.binance.com/fapi/v1/klines` probe from cloud egress | HTTP 451 — `BLOCKED` from this host, as designed |
| P2 Binance scratch roster + runner launch from a 451 host | clean failure, exit 1, no writes beyond scratch |
| `systemd-analyze verify` on all six units | clean (only "path not on this host" warnings — expected off-Pi) |
| P3 restore drill (online-backup API copy + `PRAGMA quick_check`) | `ok` |

Not verified anywhere yet: a closed-bar soak from the paper host, a Pi
boot, a real backup-push destination. (`feed_stale: true` on the short
cloud run is expected: 1h bars close hourly, the run lasted two minutes.)

---

## Part A — run the desk on the PC (P2)

Prerequisites: macOS or Linux shell, Git, uv, curl; clean checkout at
`origin/main`; P1 green (the verified row above, or rerun the handoff P1
block if the tree moved).

### Step 1 — probe the Hyperliquid API

```bash
curl --fail --show-error --silent --max-time 15 \
  -X POST -H 'content-type: application/json' \
  -d '{"type":"allMids"}' https://api.hyperliquid.xyz/info
```

**Expected:** HTTP 200 with a JSON map of mid prices. A REST pass does
not yet prove a fill — the runner's STATUS lines are the evidence.

### Step 2 — scratch book, roster, one foreground runner

```bash
(
  set -eu
  umask 077
  export HF_RUN="$(mktemp -d -t hedgefund-p2.XXXXXX)"
  export TRADING_DATA_DIR="$HF_RUN"
  export TRADING_DATABASE_URL="sqlite:///$HF_RUN/trading.db"
  export TRADING_LIVE_TRADING=false TRADING_AGENTS_ENABLED=false
  printf 'Scratch: %s\n' "$HF_RUN"
  mkdir -p "$HF_RUN/hyperliquid-paper"
  cd backend
  uv run --locked python ../scripts/register_negative_control.py \
    --db "sqlite:///$HF_RUN/hyperliquid-paper/desk.db" \
    --symbol xyz:SP500 --symbol xyz:NVDA --symbol xyz:GOLD
  uv run --locked python -m trading.desk.runner --venue hyperliquid \
    >>"$HF_RUN/desk.log" 2>&1
)
```

`xyz:XYZ100`, `xyz:AAPL` and native `BTC` are other valid Hyperliquid
perpetual symbols; these are derivatives, not shares or bullion.

**Expected:** `hyperliquid-paper/` inside the scratch dir gains
`desk-worker.lock`, `desk.db` and `HALT` handling; a seeded
`randomctl-v1` with ~1500 warm-up bars per symbol; 60-second STATUS
lines carrying `"venue": "HYPERLIQUID"`. Bare
`DATABASE_URL`/`DATA_DIR` are ignored — the trading settings read only
the `TRADING_*` names. The book (registry, trades, positions) is
isolated, the control plane is not: the runner writes heartbeats into
`TRADING_DATABASE_URL` and the desk reads the dashboard's kill-switch
row from it — in this scratch both point at the scratch file, so a
loopback API would see the lamp and a `POST /api/trading/kill-switch`
would halt the desk.

Watch until a **new closed 1h bar** advances `bars_processed`; a live
quote or seeded history is not a processed bar. Exit codes: 0 = clean
stop, 2 = another worker owns the lock, 3 = feed watchdog fired (needs a
supervisor to restart into — on a foreground PC run it is a soak end,
not a remediation).

### Step 3 — drills and scoring

Score per the handoff's P2 pass criteria and
[paper-soak-runbook-2026-11-28.md](../research/paper-soak-runbook-2026-11-28.md):
restart drill (point the same `TRADING_DATA_DIR` at the book, skip
registration — the desk resumes), HALT drill (`touch
$HF_RUN/hyperliquid-paper/HALT` vetoes entries), and scratch-only reset.
`TRUNCATED` for an externally cut window, `FAIL` for a desk failure,
`INSUFFICIENT DATA` for unexercised behaviors. A graceful Ctrl-C is not
a crash; no open position during restart means re-arm went unexercised.

A startup plus one new bar is a connectivity smoke, not a soak pass.

### Optional — the Binance desk (`--venue binance`)

Same shape, two differences: the roster registers into
`$HF_RUN/trading.db` via `TRADING_DATABASE_URL` (the dashboard reads
this book, so the heartbeat lamp and `/api/trading/status` apply — a
live heartbeat is fresh within 120 s, twice the 60-second STATUS
cadence), and the probe is Binance's klines endpoint, which returns
**HTTP 451** from ineligible egress — a hard stop, no proxy workarounds:

```bash
(
  set -eu
  umask 077
  export HF_RUN="$(mktemp -d -t hedgefund-p2.XXXXXX)"
  export TRADING_DATABASE_URL="sqlite:///$HF_RUN/trading.db"
  export TRADING_DATA_DIR="$HF_RUN"
  export TRADING_LIVE_TRADING=false TRADING_AGENTS_ENABLED=false
  printf 'Scratch: %s\n' "$HF_RUN"
  code="$(curl --show-error --silent --max-time 15 --output /dev/null \
    --write-out '%{http_code}' \
    'https://fapi.binance.com/fapi/v1/klines?symbol=BTCUSDT&interval=1h&limit=2' \
    )" || { echo 'FAIL: Binance probe transport error' >&2; exit 1; }
  case "$code" in
    200) ;;
    451) echo 'BLOCKED: Binance ineligible from this host' >&2; exit 1 ;;
    *) echo "FAIL: Binance probe returned HTTP $code" >&2; exit 1 ;;
  esac
  cd backend
  uv run --locked python ../scripts/register_negative_control.py \
    --db "$TRADING_DATABASE_URL" --symbol BTCUSDT --seed 42
  uv run --locked python -m trading.desk.runner   # --venue binance is the default
)
```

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
- The Hyperliquid probe (Part A step 1) run **on the Pi**.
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
`chmod 600`, registers the explicit paper-only DataMomentum experiment into
the Hyperliquid paper book, installs and **enables** the service/timer set
(rewritten for the actual user), caps journald at 100M, and ends with the manual-remainder
list: tailscale auth + key expiry off, ssh keys toward the backup
destination, `backend/.env` contents (`TRADING_ENGINE_TOKEN`,
`HEDGEFUND_BACKUP_DEST`), fstab/swap SD-card measures.

`hedgefund-engine.service` launches the runner with
`--venue hyperliquid` — the Pi runs the Hyperliquid desk, keeping its
book under `backend/data/hyperliquid-paper/` unless `.env` overrides
`TRADING_DATA_DIR`. Bootstrap seeds only DataMomentum: a paper-only
experiment whose registered params cannot be promoted. It is there so the
desk exercises a data-driven allocation immediately; it is not validated
alpha and it is not the negative control. On a re-run registration is
idempotent and the configured desk starts immediately.

**Tailnet caveat (§4, D18):** until the M5 network-policy middleware
lands, anything that reaches the dashboard can also write — reads and
writes share the port. Keep write-capable peers LAN-side, or accept
that the tailnet view is not read-only yet.

### Step 3 — optionally seed the negative control and verify

DataMomentum is already in the roster from bootstrap. For operational
calibration, explicitly register the negative control into the Pi's
Hyperliquid book — the same scratch shape as Part A step 2, pointed at the
desk's real data dir (`backend/data` unless `.env` sets
`TRADING_DATA_DIR`). This remains an operator act, not an automatic
bootstrap side effect:

```bash
cd ~/HedgeFund/backend
set -a; . ./.env; set +a                    # the same env the unit's EnvironmentFile reads.
                                            # Quote a value containing spaces: systemd strips
                                            # the quotes, the shell needs them
data_dir="${TRADING_DATA_DIR:-$PWD/data}"
mkdir -p "$data_dir/hyperliquid-paper"
uv run --locked python ../scripts/register_negative_control.py \
  --db "sqlite:///$data_dir/hyperliquid-paper/desk.db" \
  --symbol xyz:SP500 --symbol xyz:NVDA --symbol xyz:GOLD
sudo systemctl restart hedgefund-engine     # once the HL unit is in place: a fresh install
                                            # has it from bootstrap; an existing Pi has it
                                            # after the deploy (the deploy reinstalls units)
```

then check:

```bash
curl -fsS -m 8 http://localhost:5830/api/health
systemctl is-active hedgefund-engine hedgefund-web   # one line per unit; check each
journalctl -u hedgefund-engine -n 30 --no-pager      # STATUS lines, "venue": "HYPERLIQUID"
journalctl -u hedgefund-ops-check --since today --no-pager
```

**Expected:** health 200; **each** unit active — `is-active` exits 0
when any one unit is, so read the lines; a live heartbeat on
`/api/trading/status` (fresh within 120 s — the runner writes
heartbeats into the app DB for the Hyperliquid desk too, so the lamp
is honest); fresh STATUS lines in the engine journal (60-second
cadence, `"venue": "HYPERLIQUID"`, warm-up bars seeded); backup
timer producing a copy every 15 min
under `~/hedgefund-backups` and (once `HEDGEFUND_BACKUP_DEST` + ssh
keys are set) an off-Pi copy.

**Backup scope:** the timer calls `app.backup` and covers the wealth
DB (`DATABASE_URL`) only. `hyperliquid-paper/desk.db` (and any
`TRADING_DATABASE_URL` file) needs its own backup and restore — handoff
P3 item 2 is the drill: one online-backup copy per file, `PRAGMA
quick_check` on each restore.

### Step 4 — host sheet (fill once, keep beside this file)

OS/arch, glibc, storage paths, every DB's owner path (including
`data/hyperliquid-paper/desk.db`), the one supervisor (systemd — never
combine with the cron watchdog scripts for the same runner), venue and
probe result with date, app reachability, backup destination,
restore-drill time.

### Step 5 — drills on the Pi

One restart (`sudo systemctl restart hedgefund-engine` — the flock guard
is inside the runner, a second book cannot form), one HALT drill
(`touch "${TRADING_DATA_DIR:-$HOME/HedgeFund/backend/data}/hyperliquid-paper/HALT"`
after exporting `.env` as in step 3), and one
restore drill per the handoff P3 block — restore each taken backup
into a fresh scratch file through the online-backup API and run
`PRAGMA quick_check` (verified above). Rehearse the backup timer only in
a disposable account — `pi-backup.sh` writes `~/hedgefund-backups` even
with a scratch URL.

### Cutover rule

One book at a time is a per-host guarantee (the flock is per data dir);
two hosts each running their own scratch desk is allowed while soaking,
but once the Pi is the paper host, stop the PC runner and keep exactly
one desk per book.

On a Pi already running the Binance desk: seed the Hyperliquid roster
(step 3) **before** the deploy, and skip step 3's restart — the running
unit is still the Binance one until the deploy reinstalls it. The new
book is independent, so the seed lands while the old engine still runs;
the deploy's own restart then brings up the seeded Hyperliquid desk and
the post-deploy verification applies. Seeding late instead means a
restart into an empty roster (exits 0 — expected noise, but no desk
until the roster exists).

## Rollback

`sudo systemctl stop hedgefund-engine` stops the desk; the PC foreground
run (Part A) remains the fallback. A bad deploy is `git revert` + push +
`deploy-pi.sh` — nothing Pi-side to undo.

## Troubleshooting

| symptom | likely cause | resolution |
|---|---|---|
| `HTTP 451` on Binance probe or runner start | Binance ineligible from this host/egress | the optional venue only — run from the owner's network or run the Hyperliquid desk; no workarounds |
| `feed_stale: true` persisting past the first hour on the HL desk | symbol not trading that period, subscription death, or a full feed interruption | check the journal's seed lines; exit 3 only fires on prolonged bar silence while quotes still arrive — a dead wire leaves the desk running with `feed_stale`, the restart changes nothing there |
| runner exit 2 | another worker holds `desk-worker.lock` | stop the other unit/process; the lock is the single-book guarantee (per venue: `hyperliquid-paper/` has its own lock) |
| runner exit 3 | feed watchdog fired | on the Pi systemd restarts it; foreground it ended the soak — check `desk.log` staleness lines |
| HL desk healthy but heartbeat lamp dark | heartbeat writes into the configured `TRADING_DATABASE_URL` failed | `journalctl -u hedgefund-engine` shows heartbeat-write errors; check the app DB path |
| `is-active` fails after bootstrap | `.env` keys empty or uv path | `journalctl -u <unit> -n 30`; fill `.env`, `systemctl restart` |
| ops check flags stale backup stamp | sleeping backup destination | expected if the Mac is asleep — the push is best-effort by design; check `~/hedgefund-backups` stamp |

## Change log

| Date | Change |
|---|---|
| 2026-11-29 | Initial version; P1/P2-setup/P3-restore verified on `8f985c3`, Binance 451 re-measured |
| 2026-11-29 | Hyperliquid made the primary desk (PR #31 landed): HL probe + roster + `--venue hyperliquid` verified end-to-end on `7d2e3ae` from cloud; Binance moved to the optional path; engine unit and `pi-run-desk.sh` updated |
