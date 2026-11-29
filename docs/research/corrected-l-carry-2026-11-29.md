# Corrected L-carry ledger: historical remeasurement, no promotion

With the engine's [scheduled-settlement repair](https://github.com/Dawe583/HedgeFund/commit/6fcc8d26168ec33cd5726b5a3a1914d6f7ad3947), **15/15** registered cells passed phase A and **8/15** passed the unchanged phase-B research gate.
Phase B is a previously seen era. The registered thresholds also differ from the written protocol.
Neither the passes nor their return ranking are fresh validation, evidence of long-term profitability, or grounds to promote a strategy.

## Protocol and data

- [Declared split and gate](program-2026-11-26.md): phase A from 2023-11-01 to 2025-11-01; phase B ends at the archive cutoff, 2026-11-01 (UTC, both end-exclusive). The original phase B ran into November 2026; that tail was not replayed.
- Rebuilt an isolated SQLite tape with closed Binance spot and USD-M 4h trade klines and raw funding timestamps, including archive mark-price data for provenance. The corrected gate used the trade closes and rates. All **435** Binance archive files passed SHA-256 verification; the sorted archive path-to-digest mapping hashes to `6c3f0c9bde82065308c3822b3857bb18ea00e9e7bd92450546719e3f76e9f482`. No gaps were interpolated.
- Ran the exact registered grid with seed 42, validated its phase-A ledger and ran each eligible phase-B cell once. The floor was 500 scheduled settlements (actual per cell: 2,193 in A and 1,095 in B); the Sharpe bootstrap lower bound had to exceed zero and at least three of five walk-forward windows had to be profitable. Permutation/Monte Carlo were not applicable. The original ledger was not modified.
- **Grid mismatch:** the declaration says 3/5 bp, but the code registered rates `0.00003 / 0.00005` (0.3/0.5 bp), despite the `b30bp / b50bp` names. The results apply to the registered cells, not the literal 3/5 bp grid. No thresholds were changed and no substitute grid was run against the already-seen period.

## Results

Every phase-A cell passed; bootstrap Sharpe lower bounds ranged from 2.536 to 9.390 and four or five windows were profitable per cell. Phase B below shows engine return (% of **one leg's notional**), lower Sharpe confidence bound, and profitable windows out of five. Bold marks a research-gate pass.

| Registered setting | BTCUSDT: return / lower / windows | ETHUSDT: return / lower / windows | SOLUSDT: return / lower / windows |
|---|---:|---:|---:|
| Always on | **+3.52 / 4.25 / 5** | **+2.47 / 2.34 / 4** | −0.36 / −2.02 / 3 |
| 21 events, 0.3 bp | **+2.25 / 0.75 / 3** | +0.73 / −0.99 / 2 | −1.12 / −2.61 / 2 |
| 21 events, 0.5 bp | **+2.07 / 0.76 / 3** | **+1.47 / 0.12 / 3** | −0.22 / −1.85 / 2 |
| 42 events, 0.3 bp | **+2.90 / 2.28 / 4** | **+1.55 / 0.32 / 3** | +0.70 / −1.01 / 3 |
| 42 events, 0.5 bp | **+2.97 / 2.90 / 4** | +1.18 / −0.10 / 2 | +0.92 / −0.61 / 4 |

BTC passed every setting, ETH passed three and SOL passed none. All seven failures had nonpositive Sharpe lower bounds, and four also missed the walk-forward majority. Four passes had observed Sharpe below their ledger-estimated minimum detectable Sharpe (both 21-event BTC filters and both passing ETH filters). These are correlated settings on three market tapes, not eight independent confirmations.

The highest engine return on BTC and ETH was the always-on control. The native book inherits existing positions at the split, charges 8.5 bp per leg on transitions and does not force liquidation at the phase-B cutoff. It omits the cash hurdle and constraints on borrowing, fills, collateral and liquidation. These modeled percentages should not be compared directly with the [independent controls](independent-profitability-2026-11-29.md), which separately used a fixed-quantity book, two-leg committed capital, a round trip, adverse fee scenarios and a cash benchmark. The independent carry returns all fell short of cash. No lifecycle state, execution policy or live deployment changed.

## Reproduce

With the research PR checked out and locked backend dependencies installed, run from its `backend/`. Use a fresh filename under the existing scratch data directory:

```sh
uv run --locked python -m scripts.stage_l_carry_archive "$PWD/data/corrected-l.sqlite"
export CARRY_DB="$PWD/data/corrected-l.sqlite"
export CARRY_PY="$PWD/.venv/bin/python"
git fetch origin pull/2/head
git worktree add --detach ../.worktrees/l-carry-engine 6fcc8d26168ec33cd5726b5a3a1914d6f7ad3947
cd ../.worktrees/l-carry-engine/backend
"$CARRY_PY" -m trading.sweep --family L --phase A --seed 42 --db "sqlite:///$CARRY_DB" \
  --snapshot-out "${CARRY_DB%.sqlite}-phase-A.json"
```

Verify that each registered candidate/symbol pair has exactly one passing A row
and that the new ledger has no B rows before running the full-grid B command:

```sh
"$CARRY_PY" - <<'PY'
import os
import sqlite3
from trading.candidates import carry_candidates

expected = sorted((c.name, s, "validated") for c in carry_candidates() for s in c.symbols)
with sqlite3.connect(os.environ["CARRY_DB"]) as db:
    assert sorted(db.execute("SELECT candidate, symbol, verdict FROM search_ledger WHERE phase='A'")) == expected
    assert not db.execute("SELECT 1 FROM search_ledger WHERE phase='B'").fetchone()
PY
```

Only if the check succeeds:

```sh
"$CARRY_PY" -m trading.sweep --family L --phase B --seed 42 --db "sqlite:///$CARRY_DB" \
  --snapshot-out "${CARRY_DB%.sqlite}-ledger.json"
```

Retain the scratch ledger and archive fingerprint rather than overwriting the
original evidence. Before prospective validation, reconcile the band units,
freeze the strategy and benchmark, and collect future paper data with both-leg
costs and the full capital denominator.
