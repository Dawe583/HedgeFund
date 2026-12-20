# Strategy decision matrix after Waves 1-3 — 2026-12-20

Date: 2026-12-20. Node: Wave 4 / integrator docs.
Scope: documentation only. No code, gate, kernel, ledger, Pi unit or release
pointer was changed by this node. This file states the verified state and the
decision rule each open candidate must answer; it is not evidence of alpha and
not an approval to change a running desk.

Related: [gate policy reconciliation](gate-policy-reconciliation-2026-12-20.md),
[native core decision](native-core-decision-2026-12-20.md),
[ScaleDown architecture](../scaledown-architecture.md),
[prospective protocol](native-core-prospective-protocol.md).

## 1. Verified baseline

Base commit `ddd5fee` ("Render read-only cross-book MarkedRiskStrip in Trading
view"), the head of `origin/main` at the time of writing.

| suite | reported by the wave gate | checked in this node |
| --- | --- | --- |
| backend (`uv run pytest`) | 3372 passed | **not re-run** (working agreement: heavy suites run in the cloud sandbox/CI, not on the owner's Mac). `pytest --collect-only -q` collects **3379** tests in 4.74 s. The 7-test gap is **not** fully explained by the one module-level skip found here — `tests_trading/test_factor_quantiles.py` is `importorskip("alphalens")` and `alphalens` is absent (`backend/tests_trading/test_factor_quantiles.py:13`) — so either 6 further nodes were skipped/deselected or the wave's run predates the final commit. The reported number is not re-derived by this document |
| frontend (`npm test`) | 518 passed | **re-run: `tests 518 / pass 518 / fail 0`**. One earlier full run in this shared tree failed 19 `tests/scaledown.test.ts` assertions with `TypeError: Cannot read properties of undefined (reading 'data')` at `frontend/src/components/ScaledownPanel.tsx:1243`, while the same file passed **77/77 standalone**. `git status` shows another agent's in-flight edits to both `frontend/tests/scaledown.test.ts` and `frontend/src/components/ScaledownPanel.tsx` in this worktree, which is the plausible cause (a test written before its component half) and the reason the first run is not treated as a product regression. The passing run reported exactly 518, matching the wave's number |

Working tree note: this checkout is shared. `backend/data/ledger_snapshot.json`
and the files listed above were already modified by other work before this node
and were left untouched. The baseline claims above are therefore about the
committed tree plus whatever was on disk at run time, not a clean checkout.

## 2. Live Pi operational state

Everything in this section is **reported from the host during this wave**, not
independently re-verified from this checkout. Where the repository can confirm
a claim, the reference is given.

| observation | reading | what it does and does not prove |
| --- | --- | --- |
| host online, `vcgencmd get_throttled` = `0x0` | no under-voltage, no frequency cap, no throttle now or since boot | proves the SoC is not being throttled **now**. It does **not** prove the physical power repair of stage 1C happened, nor that the supply holds under the next grid + 3 workers (bit decoding: `scripts/pi-ops-check.sh:152-170`) |
| 3 paper engines running on release `db9e4db` | the three books are up on the pre-wave release | the wave's code is **not** deployed to the desk. `db9e4db` is the last merge commit before the wave's own commits (`docs/research/cron-watchdog-incident-2026-12-18.md:4` records that release's restart history) |
| 7 ScaleDown units running | research, news, alerts, digest, events, filings, postmortem | matches the repository exactly: `scripts/pi-release-install.sh:219-225` installs those seven units. Running ≠ producing evidence: `SCALEDOWN_FORECAST` stays off (below) and no forecast accuracy is measurable yet |
| `research.db` = 1.4 GB + 128 MB WAL; `validate-grid` in `folio_wait_bit_common` D-state | uninterruptible I/O wait on the SD card while the nightly grid reads a large store | a host/IO property, not a code defect. Consistent with WAL: `_tune_sqlite` sets `journal_mode=WAL` with no `wal_autocheckpoint` override (`backend/trading/models.py:883-890`), and a long read snapshot cannot truncate the WAL, so it grows; on an SD card that is slow synchronous I/O. **Interpretation, not a measurement** — this checkout cannot reproduce it, and no mitigation was applied |
| `repair-orderflow-signed`: `xyz:NVDA` 97/97, `xyz:SP500` 99/99; `xyz:GOLD`/`SILVER`/`XYZ100` 187-188/873 | repaired/candidates pairs printed by the tool (`backend/trading/research.py:1745-1749`) | the two new markets are fully repaired from certified tape; the three TradFlow markets are **~21-22 % repaired** — most candidate bars have no stored event tape that certifies, and the tool refuses to infer flow from candles by design (`research.py:1644-1655`). So TradFlow's input is still incomplete for ~78 % of those bars, and the strict gate is working as intended rather than failing |

## 3. Strategy decision criteria

Each row is a decision rule with a stopping condition. No row permits relaxing
a gate after seeing a result.

| candidate | the decision it must answer | rule | current state |
| --- | --- | --- | --- |
| `tradflow` (absorption/continuation, `xyz:GOLD`/`SILVER`/`XYZ100`) | is there a poolable edge at all? | Pre-register **one** pooled-basket comparison before the run: pool the three markets' trades into the single composite claim `trading/basket.py` already implements, apply the same four gate conditions, and require the **bootstrap Sharpe CI lower bound > 0** on untouched data. CI lower ≤ 0, or an untestable window, ⇒ **retire the hourly design**. `MIN_TRADES` (30, `backend/trading/research.py:95`) is never lowered, the grid is never widened, and the exploratory 72-cell flow probe is never cited as evidence | rejected on real certified tape: 6/3/3 trades, all failing first on the 30-trade floor; no harvestable hourly edge in the 90-day probe ([tradflow-first-real-validation-2026-12-15.md](tradflow-first-real-validation-2026-12-15.md)) |
| `hyperliquid_carry` (BTC spot long / perp short, funding) | does realized cost beat the assumed cost? | Collect a **fresh prospective settlement-by-settlement paper tape** with realized quote/fill timing and venue margin fields, then compare **measured HL fee + spread** against the declared **24.5 bps perp / 25 bps spot stress** charged at entry and exit. Same fixed configuration, no refit. If measured cost ≥ the stress assumption, the holdout gets worse, not better | holdout **UNPROVEN**: net +0.410 %, excess vs cash −0.464 %, CI lower −2.138; stress assumption at `docs/research/hyperliquid-carry-fourth-2026-12-14.md:37`, verdict and next test at lines 194-216 |
| ML gate (`ml_forecast`/`ml_rolling` champion) | does the data-driven threshold fire too much or too little? | `oof_threshold` is now wired **causally**: the champion's walk-forward `oof_thr` lowers a bot's declared gate and never raises it, and a missing note leaves the declared gate alone (`backend/trading/ml/predict.py:53-67`, `backend/trading/paper.py:652-655`). Monitor **trade frequency** per bot after the next champion promotion — a lowered gate is a real behavioural change; promotion also carries the `balanced_accuracy`/degeneracy gates (`ecb2669`) | wired and unit-tested; no live promotion observed, so no frequency measurement exists yet |
| Rust native core, stage **3B** | is the port economic end-to-end? | **Rejected.** Reopens only on a new candidate measuring **≥ 20 % lower end-to-end replay time or peak RSS on both x86-64 and aarch64**, with exact parity and no tail-latency regression ([native-core-decision-2026-12-20.md](native-core-decision-2026-12-20.md) §4). A faster kernel microbenchmark, a synthetic-only win, or a single-architecture win does not reopen it | measured 5.7 % (x86-64) and 8.3 % (aarch64) **slower**; the ported kernel is 0.32/0.40 ms of a 181.68/300.41 ms pipeline. Stage 3A remains open |
| ScaleDown forecaster | does the frontier model beat the heuristic out of sample? | `SCALEDOWN_FORECAST=1` **stays disabled** until the read-only `AgentPrediction` evaluator produces out-of-sample evidence on **≥ 30 matured calls** (`SMALL_SAMPLE_N = 30` in `backend/trading/scaledown_forecaster_eval.py`) and the ScaleDown `classify` source beats the heuristic's realized direction rate on the same horizon. Below that count the evaluator reports `small_sample` and the switch does not move | evaluator and `GET /api/scaledown/quality` exist (`fbf0dc1`); switch still off at `backend/trading/agents/forecaster.py:97`. **Doc drift:** `docs/scaledown-architecture.md:94-100` still says the next step is adding an outcome column — the evaluator now derives the realized direction by joining candles `mode=ro` instead, so that paragraph needs an update by its owner |

## 4. Commit provenance (Waves 1-3, chronological)

| commit | what it settled |
| --- | --- |
| `ccb4db9` | reject malformed OHLCV before it can key a frame |
| `ee570cb` | carry and lead-lag tapes require UTC hourly-aligned indexes |
| `63a8e93` | feed watchdog hardening, snapshot-safe signed-flow repair, quote liveness |
| `05ed4fc` | ScaleDown eval scoring, alert starvation, metrics recovery, daemon guards |
| `706ec34` | ScaleDown UI wire contracts, stale dates, guards, research-run form |
| `455bd3b` | TerminalTape surfaces stale feeds and expired `quote_alive_until` |
| `b06c47f` | failed entries roll back, stops held until exit fills, refused bars skipped |
| `814aa48` | RSI ceiling, backtest entry lookahead/stop, forecast horizon, ML drift gate |
| `59b201b` | ScaleDown P1-P3 backend read-back, re-triage, stats, postmortem unit |
| `ecb2669` | ML promotion: `balanced_accuracy`, degeneracy gate, OOF threshold |
| `29797a6` | route ErrorBoundary, notes retry/status a11y, single-row history dedupe |
| `105f2ff` | mixed-TF fills keyed per spec interval, refused seed bars counted, UTC-offset-0 |
| `6e1501f` | **Wave 2 / 7A-U1**: permutation Sharpe veto restored — code now matches invariant #14, fail-closed |
| `4f13ef3` | read-only cross-book marked risk + UTC equity-curve exporter |
| `f306352` | `compact_history` tests, metrics quality join, architecture contract doc, `Etc/UTC` fix |
| `4187ddd` | measured half-spread cost breakdown (`trading/costs.py`), divergence prose |
| `0afb687` | ScaleDown brief/scenario history, scenario pct unit, bot feed health |
| `332ef6b` | causal `oof_threshold` from champion notes into the paper ML gate |
| `fbf0dc1` | `GET /api/scaledown/quality` + read-only `AgentPrediction` evaluator |
| `5f4ee22` | **Wave 3 / 3B**: BBO half-spread in `compare_l2_fills`; Rust 3B rejected |
| `da447a0` | real-data ops loader in `prompt_lab`, hardened `evaluate_news_events` |
| `ddd5fee` | read-only cross-book `MarkedRiskStrip` in the Trading view (baseline) |

## 5. What this matrix does not claim

Still open in [tasks/todo.md](../../tasks/todo.md), and deliberately **not**
ticked by this document:

- **1C physical power repair** — `throttled=0x0` is a current-state reading, not
  a repair record or a load test.
- **1D coordinated paper rollout** — the desk still runs `db9e4db`; nothing from
  Waves 1-3 is deployed.
- **2A** four consecutive 24 h windows reconciled per market; **2B** readiness
  after a desk restart.
- **3A** matched ARM64/x86-64 baseline (synthetic only, frequency state
  unavailable); **3C** artifact selection/fallback.
- **4A/4B, 5A/5B, 6A/6B, 7A/7B** — the read-back surfaces exist, the live
  three-book reconciliation and the untouched-split verdicts do not.
- **7B** a reviewed, redacted verdict: the gate conflict that blocked promotion
  (`native-core-prospective-protocol.md:37-38`) is now resolved by `6e1501f`,
  but no holdout has been opened.

## 6. Residual risk

- **Historical verdicts.** Rows promoted before `6e1501f` were judged by the
  loose gate and are not re-judged; any promotion leaning on one must be
  re-measured (gate reconciliation §9).
- **The Pi is the bottleneck, not the code.** A 1.4 GB store with a growing WAL
  on an SD card turns a nightly grid into D-state I/O; any research result
  produced while that is happening deserves a rerun on a quiet host.
- **TradFlow input is still ~78 % unrepaired** for its three mandated markets.
  Pooling cannot fix a hole; the pooled-basket rule above only becomes
  answerable once the tape exists.
- **One frontend run failed, the next passed.** Most likely another agent's
  half-written `scaledown.test.ts`/`ScaledownPanel.tsx` in the shared worktree
  (§1). It is recorded rather than closed: the 518/518 pass was not taken on a
  clean checkout, so it does not by itself certify `ddd5fee`.
