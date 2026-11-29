# Paper soak runbook — Arc A, written against the CLI that exists today

Date: 2026-11-28. This is the repaired runbook the 90-day plan's weeks
11–12 entry demands before the paper soak re-run (`plan-90day-2026-11-27.md`:
"the soak runbook repaired first — it currently describes a CLI that no
longer exists"). It replaces every operational instruction in
`soak-2026-11-26.md` — that document remains the evidence log of the first,
truncated soak; **nothing in its "Launch commands" or "manual relaunch"
sections can execute** (the `--bot/--symbol/--timeframe` flags were deleted
with the static roster, deliberately and forever — see
`m3-paper-plan.md` slice 4 implementation notes). The rule that broke the
first runbook applies to this one: a runbook that cannot execute is not a
runbook. Every command below was re-derived from the code as it exists at
commit `9ec05f3` and the core loop was rehearsed end-to-end the day this
was written (§8).

**Verdict up front: the soak is executable today as a control-plane soak —
the negative control `randomctl-v1` is registered in paper, the runner
boots it, every measurement surface exists. What is NOT executable is the
soak the Arc-A narrative imagines — a validated edge under load — because
L, the program's only validated family, has no carry-book shape in the
kernel and operationalizing it is engineering the declaration explicitly
did not budget (`l-verdict-2026-11-28.md`, "What the verdict does NOT
say"). Run the control soak now; treat the L soak as a separate, unbudgeted
engineering project with its own acceptance. Do not pretend the first is
the second.**

---

## 1. Executable today vs blocked prerequisites — the honest partition

### Executable today (verified in code, core loop rehearsed 2026-11-28)

| capability | evidence |
|---|---|
| roster-driven runner boots registered paper strategies | `trading/desk/runner.py`; rehearsal §8: seeded 1499 bars, live tape, clean SIGTERM shutdown |
| negative control `randomctl` v1 registered in paper (production db) | `strategies`/`strategy_versions`/`strategy_states` rows in `data.db`, registered 2026-11-27 22:49 UTC |
| continuity instrumentation: missed/backfilled bars, feed staleness, heartbeats, 60s STATUS lines | `runner.py` STATUS shape; backfill measured in `live-smoke-2026-11-26.md` §5 |
| feed watchdog: subscription-death shape exits 3 for supervised restart | `runner.py` `feed_watchdog_verdict`; design measured against the first soak's failure |
| divergence budget surfaces: per-fill dev ticks, entry lag, distributional comparison gate | `trading/divergence.py`, `/api/trading/divergence` |
| veto tape: every refused entry a `risk_events` row with inputs | `desk/node.py` veto hook, `/api/trading/rails` `vetoes_today` |
| signal tape: every emission including rejections in `signals` rows | `desk/provenance.py` `signal_observed` |
| restart-safety: rearm from `open_positions`, rearm economics anchored to original entries | `node.py` `rearm_open_positions`; subprocess-tested in m3 slice 1 |
| kernel strategies validate/register through the CLI | `trading.research validate/register` |

### Blocked prerequisites (each stated with what closes it)

1. **A validated edge in the roster — BLOCKED, and honestly so.** The four
   kernel strategies the validate CLI covers (`scalp/hft/breakout/meanrev`)
   are all REJECTED, the rejection surviving three independent measurement
   configurations (`live-readiness-audit-2026-11-26.md` §6 item 1). The one
   validated family, L, **cannot enter the roster at all**: the carry book
   is a two-instrument pair (short perp / long spot or the mirror), the
   kernel is single-instrument by design, the live desk data path carries
   no funding at all (measured: the desk subscribes klines and bookTicker
   quotes only — `desk/` contains zero funding references; the kernel's
   funding-settlement support exists exclusively in the backtest path,
   fed from research-db funding rows, and even there it is
   single-instrument cash on one leg, not the two-leg composite), and the
   validate CLI's `--bot` choices do not include it. Operationalizing L
   means at minimum: a two-instrument book abstraction in or beside the
   kernel, a live funding ingestion seam (stream plus seed/backfill) into
   the desk path, settlement-aware execution semantics for the pair, and a
   divergence budget definition for accrual books. None of this is
   budgeted work. **Until it exists, no L soak is possible on any host,
   and any document claiming otherwise is fiction.**
2. **A production-grade soak host — BLOCKED.** The Pi 4 (the M6 deployment
   target, `deployment-and-access.md`) died 2026-09-30 of SD-card
   corruption and no replacement exists. The systemd units are unwritten
   skeletons in a design doc. There is no supervisor anywhere in the system
   today: the Pi scripts (`pi-run-desk.sh`, `pi-desk-watchdog.sh`) assume
   cron on a machine that no longer exists. Consequence: the feed
   watchdog's exit-3 restart path **has no supervising process to restart
   into** — on macOS a watchdog kill is a soak end, not a remediation. A
   macOS soak is therefore a smoke-grade measurement of the desk software,
   not a measurement of the production topology. What closes this: a host
   decision (replacement Pi or accepted degradation), then M6.
3. **Negative-control load evidence — BLOCKED, bootstrapping.** `randomctl`
   has been registered since 2026-11-27 and has never run: zero trades,
   zero risk_events, zero signals rows for it in `data.db` (measured
   2026-11-28). The operational plane has still never run under load. The
   control soak in this runbook IS the fix — its first boot produces the
   first load evidence — but until a soak completes, every measurement
   surface is calibrated against zero samples, and results must be read
   that way.
4. **Order-path evidence at scale — NOT closable in 24h.** The divergence
   budget's distributional comparison refuses below 30 trades per side for
   the correct reason. `randomctl` at `p_entry 1/24`, `hold_bars 24` on 1h
   bars produces roughly one entry per day on average — a 24h soak yields
   a handful of closed trades at most. Fill-deviation and entry-lag
   aggregates per fill DO accumulate and are worth reading; the
   paper-vs-backtest distributional comparison stays `insufficient-data`
   for weeks, by design, and the soak must not pretend otherwise.

## 2. What runs — the CLI surface as it exists

```
uv run python -m trading.desk.runner [--venue binance|hyperliquid] [--stale-after SECONDS]
```

This runbook's historical soak uses the default Binance route. For the
separate Hyperliquid sandbox, see [the Hyperliquid run instructions](#hyperliquid-index-stock-and-gold-paper-desk).
There are no `--bot/--symbol/--timeframe` flags;
the roster IS the lifecycle registry — every strategy version whose latest
state row is `paper` boots as `<key>-v<N>` per universe symbol
(`runner.py::resolve_roster_specs`). An empty roster exits 0 with a STATUS
line saying so: the gate working, not a failure.

| fact | value | source |
|---|---|---|
| exit 0 | clean shutdown, or empty roster | `runner.py::main` |
| exit 1 | desk build failure, or node thread died unordered | same |
| exit 2 | flock held — a second desk process is double sizing, refused | `desk/worker.py` |
| exit 3 | feed watchdog: quotes alive while bars silent past 2× the staleness timeout — subscription-death shape, the first soak's core finding, now the remediation path | `runner.py::feed_watchdog_verdict` |
| `--stale-after` default | 1.5× each bot's own bar interval, floor 120 s. An explicit value overrides all bots. | `node.py::DeskNode` |
| STATUS cadence | 60 s, one JSON line per bot: `bars_processed, frame_rows, missed_bars, backfilled_bars, feed_stale, fills, positions, open_position, instrument` | `runner.py::status_line` |
| heartbeats | `bot_status` rows at boot, every cadence, `running=0` at shutdown; failures counted in `heartbeat_failures` | `runner.py::write_heartbeats` |
| rail snapshots | `__state_rails/<bot>` kv rows at the same cadence: equity, drawdown, kill/daily/streak state, exposure vs caps, vetoes total, declared budget + feed counters | `runner.py::write_rail_snapshots` |
| flock | `<data_dir>/desk-worker.lock`, held for process lifetime | `desk/worker.py` |
| halt sentinel | `<data_dir>/HALT` — existence halts entries and defers re-arms, fail-closed | m3 slice 4 notes |
| shutdown | SIGINT/SIGTERM → event flag → monitor stops the node from the main thread; measured SIGTERM-to-final-STATUS ≲ 20 s | rehearsal §8; smoke §6 |

**The env prefix trap, restated because it already cost one smoke:**
`trading.config.Settings` has `env_prefix="TRADING_"`. Bare
`DATABASE_URL`/`DATA_DIR` are silently ignored and the process writes into
the production `backend/data.db` + `backend/data/`. The correct variables
are `TRADING_DATABASE_URL` and `TRADING_DATA_DIR`. Verify isolation by the
lock file appearing in the intended data dir and nowhere else — before the
soak, not after.

### Hyperliquid index, stock and gold paper desk

From `backend/`, register the negative control in a fresh local book:

```bash
export TRADING_DATA_DIR="$(mktemp -d)"
export TRADING_LIVE_TRADING=false
paper_dir="$TRADING_DATA_DIR/hyperliquid-paper"
mkdir -p "$paper_dir"
uv run --locked python ../scripts/register_negative_control.py \
  --db "sqlite:///$paper_dir/desk.db" \
  --symbol xyz:SP500 --symbol xyz:NVDA --symbol xyz:GOLD
uv run --locked python -m trading.desk.runner --venue hyperliquid
```

`xyz:XYZ100`, `xyz:AAPL` and native `BTC` are examples of other exact
Hyperliquid perpetual symbols; these are derivatives, not shares or bullion.
Use the same data directory to resume the book. This mode keeps its registry,
trades, worker lock and `HALT` file under `hyperliquid-paper/` regardless of
`TRADING_DATABASE_URL`. The normal dashboard does not read the separate book.

Nautilus's Rust-backed data adapter uses public mainnet quotes and publishes
a closed candle when the next period first trades. Missing bars are recovered
from the same market where available, never synthesized. The sandbox accounts
in simulated USD, matching Nautilus's fee and P&L units for these contracts.
Execution uses quotes, not the elapsed candle's intrabar prices. It assumes
enough liquidity at the best quote for one fill per order; displayed size is
not a fill cap. Resting limit orders fill at their posted price only when
the opposing quote reaches or crosses it.
No wallet, order route or funded orders are involved. This is a wiring
test; it does not validate an alpha strategy or model funding, real margin,
queue position or market impact.

## 3. The roster decision — which database the soak writes

Two honest configurations, pick deliberately:

**Production db (recommended for the real soak).** `randomctl-v1` is
already registered there; the desk writes control trades, signals, veto
tape and heartbeats into the database the dashboard reads — which is
exactly the point of the negative control: the operational plane,
including the human-visible surfaces, runs under load against expectations
known by construction. The rows are honestly labeled (`randomctl` key, the
instrumentation declaration in the version params, `gate_source=kernel`,
`mode=paper`). No flags needed beyond the defaults — but isolation means
nothing here because there is nothing to isolate: production IS the
measurement.

**Scratch db (for rehearsals and drills).** Point both variables at
throwaway paths and re-register the control there first — the roster is
database state, not code state:

```
cd backend
uv run python ../scripts/register_negative_control.py \
  --db "sqlite:////tmp/soak-scratch.db"
TRADING_DATABASE_URL="sqlite:////tmp/soak-scratch.db" \
TRADING_DATA_DIR=/tmp/soak-scratch-data \
  uv run python -m trading.desk.runner >> /tmp/soak-scratch.log 2>&1 &
```

This is exactly the rehearsal of §8; it boots in seconds and trades
nothing real anywhere.

**Do not** run a scratch-db soak and then read the dashboard — the
surfaces read the production db. Either the measurement is end-to-end
(production db) or it is a rehearsal (scratch db, log-file evidence only).

## 4. Launch — macOS, the only host that exists today

```
cd /Users/dawe/Developer/HedgeFund/backend
mkdir -p data/soak-YYYY-MM-DD
TRADING_DATA_DIR=/Users/dawe/Developer/HedgeFund/backend/data/soak-YYYY-MM-DD \
  nohup caffeinate -s uv run python -m trading.desk.runner \
  >> /Users/dawe/Developer/HedgeFund/backend/data/soak-YYYY-MM-DD/soak.log 2>&1 &
```

Notes, each one bought with a scar:

1. **`>>` append, never `>` overwrite.** The first soak lost 18 hours of
   STATUS continuity evidence to a single overwrite on relaunch
   (`soak-2026-11-26.md`, process failure section). One log, appended,
   forever; rotate by date-stamped copy if it grows, never by truncation.
2. `caffeinate -s` prevents system sleep while the process runs — lid-close
   does not partition the tape. It does nothing about reboots, travel, or
   battery: those end the soak window, and §7 says how to score that.
3. The database defaults to production `backend/data.db` — correct for the
   real soak (§3). The separate `TRADING_DATA_DIR` isolates the flock, the
   halt sentinel, and the log per soak.
4. `nohup` because there is no supervisor on macOS: exit 3 (watchdog) and
   exit 1 (node death) both END the soak process — there is nothing to
   restart it. That is honest degradation, written down: the restart-safety
   evidence the soak produces comes from the deliberate drill (§6), not
   from supervision. On the future host, systemd `Restart=always` makes
   watchdog exits remediations; here they are incidents requiring the
   operator.
5. Launch-time bot names in the STATUS lines are `<key>-v<N>` —
   `randomctl-v1` today. If the roster is empty the process exits 0
   immediately with the empty-roster STATUS line; that is the correct
   answer, and the first thing to check after launch.

## 5. What is measured — the evidence surfaces and where they live

| surface | where | what it answers |
|---|---|---|
| continuity | STATUS lines: `missed_bars` (budget 0), `backfilled_bars` | did the stream plus REST recovery deliver every closed bar |
| liveness | `heartbeat_failures` counter; `bot_status` rows | is the desk's own bookkeeping writable |
| feed health | `feed_stale` flips; watchdog log lines; exit code 3 | silent-degradation detection AND (on a supervised host) remediation |
| signal tape | `signals` table — every emission incl. `below_confidence`, `qty_zero`, `veto:*`, `flat_noop`, `entered`, `exited` | the desk decides audibly, never silently |
| veto tape | `risk_events` where `decision='veto'`; `/api/trading/rails` `vetoes_today` | rails and sizing caps firing with their inputs recorded |
| divergence budget | `trades.entry_dev_ticks/exit_dev_ticks/entry_lag_bars`; `/api/trading/divergence`; budget-breach `risk_events` with rail `divergence_budget` | paper-vs-backtest drift against the declared budget (control defaults: dev ≤ 2 ticks, lag 0, missed 0) |
| state divergence | `open_positions` rows vs kernel state across restarts; rearm fills anchored to original entries | restart-safety — the drill in §6 |
| reconciliation | `/api/overview/fund` reconciliation gap | ledger statement vs engine equity — reads `no-mapping` today (the institution mapping is unset, audit §4); the soak does NOT fix this, it only makes the engine-equity half exist |
| dashboard | `/api/trading/status`, `/rails`, `/positions`, `/divergence` | the human surface — control rows should render honestly, including absence |

## 6. The restart drill — inside every soak, deliberately

The first soak's restart measurement never ran (the reboot was external).
Every re-run performs one deliberate drill inside the window:

1. Note the last STATUS line: `fills`, `positions`, `bars_processed` per
   bot.
2. `kill -TERM <pid>`. Expect: `shutdown requested` within ~10 s, final
   STATUS, `bot_status.running=0`, process exit 0 within ~20 s.
3. Relaunch with the identical command (append mode). Expect at boot:
   seed in seconds, `rearm` log lines for any open positions, no duplicate
   `open_positions` rows, and — if a bar closed during the gap —
   `backfilled_bars` incrementing while `missed_bars` stays 0.
4. Accept: positions re-armed with economics anchored to the ORIGINAL
   entry (entry price/time/evidence unchanged in the rows); bars processed
   resume; the frame counter continuity holds.

One drill per soak is evidence; zero is a hole the acceptance table marks
explicitly rather than silently forgiving. Note the frame-start boundary
caveat the control carries by construction (`random_control_bot.py`
docstring): a restart can produce at most one slightly-early re-entry for
the control — known, bounded, and part of its expectations, not a defect.

## 7. Acceptance criteria and stop conditions

### What 24h on this host can and cannot prove

A 24h control soak on macOS proves: continuity instrumentation under real
tape, restart-safety via the drill, veto/signal/provenance tapes under
load, watchdog behavior, dashboard honesty. It cannot prove: production
uptime topology (no supervisor, no 24/7 host), fill quality at scale
(n too small by design), anything about L. A control soak that passes is
the operational plane's first load evidence — valuable and insufficient,
both, in writing.

### Acceptance (scored at window close, each row honest)

| criterion | pass | evidence source |
|---|---|---|
| continuous operation for the window | process uptime spans the window, or every interruption is a scored drill/incident | STATUS continuity in the log |
| zero missed bars | `missed_bars` 0 in every final STATUS line (backfilled are recovered, not missed) | STATUS, `/api/trading/divergence` |
| zero heartbeat failures | counter 0 at final STATUS | STATUS |
| restart drill passed | §6 steps all verified | drill notes + db rows |
| divergence budget held | no un-explained `divergence_budget` breach rows; per-fill dev/lag aggregates within budget | `/api/trading/divergence`, `risk_events` |
| control expectations held | entries ~1/day average, holds ≤ 24h, post-cost expectancy negative — zero edge before costs, costs real (audit §2: ~0.13% round-trip of notional) | `trades`, `signals` tapes |
| veto tape exercised or honestly absent | either vetoes fired and every row carries its inputs, or none fired and the rail snapshots show why (caps not binding at control sizes — an honest absence, recorded) | `risk_events`, `__state_rails/` snapshots |
| control plane responsive | halt sentinel file halts entries while present (one deliberate touch test); kill-switch endpoint trip halts entries (one deliberate trip, then reset) — each performed once per soak, recorded | drill notes, `signals` outcomes after each test |

A truncated window (host reboot, network outage, operator error) is scored
truncated — never passed, never failed — with the cause in the log, exactly
as the first soak closed. A soak whose failure cause is the desk software
itself is a failed soak and a bug report.

### Stop conditions (act, don't watch)

- **watchdog exit 3**: the subscription-death shape fired. On macOS the
  process is now dead — relaunch manually (append mode), record the
  incident with the watchdog log line; two watchdog fires in one soak is a
  vendor-failure reproduction and outranks the soak: stop, write the
  incident, the probe program owns it (`flap-probe-2026-11-26.md` ruled out
  the hard-partition path; a live reproduction refines the search).
- **kill-switch tripped**: the control lost 12% of paper equity. That is
  the rails working — the control trades randomly, and some fraction of
  random books bleed to the rail. Record it as the control exercising the
  kill path end-to-end (the most valuable veto-tape evidence there is),
  and decide deliberately: the soak's continuity measurement can continue
  with entries vetoed, but say so in the scoring — do not silently reset
  the rail. Never reset a rail mid-soak without writing it down.
- **host sleep/reboot/network failure**: soak truncated, §7 scoring. Never
  paper over lost hours with relaunches that pretend continuity.
- **`heartbeat_failures` nonzero**: the db write path is broken; the soak's
  evidence quality is degraded exactly where it matters. Investigate now,
  not at window close.

## 8. Rehearsal evidence — this runbook's core loop, measured 2026-11-28

Executed against a scratch db on this machine before this document was
written, exactly the §3 scratch path (all times UTC):

1. `register_negative_control.py --db sqlite:////tmp/soak-rehearsal.db` —
   roster printed: `randomctl-v1`, 1h, BTCUSDT, budget
   `dev_ticks=2.0, entry_lag_bars=0, missed_bars=0`.
2. Runner booted 20:58:5x: seed `GET /fapi/v1/klines` 1499 bars complete
   by 20:59:02, node running, instrument `BTCUSDT-PERP.BINANCE` tick 0.10
   step 0.001.
3. First closed 1h bar processed at the 21:00 close; STATUS at uptime 60 s:
   `bars_processed 1, frame_rows 1500, missed_bars 0, feed_stale false,
   heartbeat_failures 0`.
4. SIGTERM at uptime ~120 s: `shutdown requested` logged, final STATUS
   printed, `bot_status.randomctl-v1.running=0`, rail snapshot row present
   with the full snapshot shape (equity 1000.0, caps, divergence block).
   Clean exit inside 25 s including the measurement's own sleeps.

The documented noise applies: `Skipping stale quote` warnings cluster at
bar boundaries (bookTicker carries no exchange timestamp — smoke §7), a
divergence class to watch in fill inspection, not a data-path defect.

## 9. After the soak — what the evidence feeds

1. The soak log document: a `soak-YYYY-MM-DD.md` evidence log in the first
   soak's shape — launch record, timeline, drills, incidents, the scored
   acceptance table. Written as it happens, never reconstructed after.
2. The operational plane's load evidence stops being zero: veto tape,
   signals, divergence aggregates and dashboard rendering have run against
   known expectations, and any surface that reported edge in the control
   is broken, not insightful — file it as a measurement bug.
3. The weeks 11–12 decision document gets its operational inputs: the
   divergence budget measured (within the n it can honestly have), the
   M5 audit updated where the soak moved items 2–3. The capital question
   stays unanswered until item 1 of the blocked list moves — and moving it
   is the L-operationalization engineering decision, which this runbook
   deliberately does not smuggle in.

## 10. If the roster ever holds a real strategy

Same commands, same surfaces, same scoring — plus: the version's declared
budget replaces the control defaults, the distributional comparison starts
counting toward its 30-per-side bar, and the soak's meaning changes from
instrumentation calibration to evidence accumulation for the M5 audit.
What does NOT change: paper is a measurement, never a license; the audit's
item ordering stands; and `candidate_live → live` remains impossible
without mandate and signoff regardless of what any soak reads.
