# Gate policy reconciliation — permutation Sharpe p-value (invariant #14)

Date: 2026-12-20. Node: Wave 2 / 7A-U1.
Scope: `backend/trading/research.py` (`gate_stats`), `backend/tests_trading/test_research.py`.
Sources compared: `AGENTS.local.md` invariant #14, `docs/design/native-quant-roadmap.md`
§7B (lines 346–355), and the code as it stood before this change.

## 1. The discrepancy, stated exactly

Three documents disagreed about one condition of the validation gate.

| Source | Required permutation Sharpe p-value? |
| --- | --- |
| `AGENTS.local.md` invariant #14 (lines 48–50) | **Yes** — `permutation p-value for Sharpe < 0.05` is one of four conditions a VALIDATED row must satisfy |
| `docs/design/native-quant-roadmap.md` §7B (lines 349–355) | **Yes** for project guidance; states that `gate_stats` reports it but "deliberately removed its veto"; blocks promotion until reconciled |
| `backend/trading/research.py` before this change (old lines 15–22, 1099–1108) | **No** — "Monte Carlo diagnostics are present (the order-permutation Sharpe p-value is diagnostic, not a test for edge)"; the veto was removed by comment, not by code path |

The code enforced three conditions (≥ 30 trades, bootstrap Sharpe 95 % CI lower bound > 0,
walk-forward majority profitable) plus the mere *presence* of Monte Carlo diagnostics.
A row with `permutation_p = 0.9` could therefore be written as `validated`, while the
documented invariant rejects it. That is a code/doctrine drift in the **permissive**
direction: the code certified rows the policy rejects, and any downstream consumer
(`registry.transition` to `validated`, the ledger API, the dashboard) inherited the
looser verdict. It was never a documented policy change — invariant #14 was never amended.

## 2. Why the veto was removed (the honest reason, not a straw man)

`docs/research/permutation-methodology-2026-11-26.md` records the measurement behind the
2026-11-27 "stats repair":

- `monte_carlo_test` permutes the **dollar PnL sequence** and recomputes Sharpe from
  per-trade fractional returns (`diff / running equity`). The null hypothesis is
  **ordering luck**, never entry luck — permuting cannot touch when or why entries fired.
- Because each trade's return denominator is the equity at its position in the sequence,
  the statistic's dispersion collapses when trades are uniform: every permutation then
  resembles every other, so a *steady* edge cannot beat its own shuffles by construction.
- Both directions were measured in the F5/F7/F8 ledger: pre-fix noise-trading cells
  produced p as low as 0.000–0.005 (ordering artifacts, later voided), while corrected
  F7/F8 cells with 27/28 positive in-sample measures sat at p 0.10–0.86 everywhere.
- The conclusion drawn at the time: the veto "certified volatility-luck and rejected
  consistency — the precise inversion of its purpose". The replacement instruments named
  were the block bootstrap CI, the random-entries null and phase B.

That analysis is correct about what the statistic measures. It is also, by its own text,
a **false-negative** argument: the veto is too strict for steady edges. It is not evidence
that the veto is *unsafe*; a strict gate rejects good strategies, which costs opportunity,
while a loose gate certifies bad ones, which costs capital. The two errors are not
symmetric, and the documented invariant chose the strict side.

## 3. What invariant #14 requires

VALIDATED only if **all four** hold:

1. trade count ≥ 30 (`MIN_TRADES`, `min_trades` parameter);
2. permutation p-value for Sharpe **< 0.05** (`PERMUTATION_P_MAX`);
3. bootstrap Sharpe 95 % CI lower bound **> 0**;
4. walk-forward **majority** of windows profitable.

"Else REJECTED — never paper." There is no clause permitting a missing, inconclusive or
high p-value to pass, and no clause delegating the decision to a later tier.

## 4. Decision

**Align the code with invariant #14, fail-closed.** The invariant is the authority; the
code was the outlier. Roadmap §7B already dictates the direction of the fix: "Do not tune
the test to obtain a pass" and "Until reconciled, block promotion even if the code returns
validated." Removing the veto *was* tuning the test to obtain a pass — it widened the
accepted set after seeing that the statistic rejected cells the program wanted to keep.

Rules applied:

- **Never loosen a validation gate.** A gate may only be changed by an approved policy
  change that edits the invariant and the roadmap first; code never relaxes itself.
- **Fail-closed on missing evidence.** `p_value_sharpe is None`, a non-finite value, or an
  `error` payload from the Monte Carlo tier all **reject**. An unmeasured condition is not
  a satisfied condition.
- **Equality rejects.** The documented bound is `< 0.05`; `p == 0.05` fails.
- **No retroactive rewriting.** Existing ledger and `backtest_validations` rows keep the
  verdict they were written with. This change governs new measurements only; rows already
  promoted under the loose gate are a known, visible artifact of the drift and are not
  silently re-judged here.
- **The known cost is recorded, not hidden.** Steady-edge cells that the old code
  validated will now be rejected (see §6). If a better entry-information test replaces the
  permutation statistic, that is a policy amendment with its own evidence — the
  random-entries null and phase B remain the instruments for entry luck, and they are
  reported alongside, never substituted silently.

## 5. What changed

`backend/trading/research.py`

- Module docstring (lines 15–29): condition 2 is now "order-permutation Sharpe p-value
  < `PERMUTATION_P_MAX` (0.05), measured and finite — a missing or unmeasured p-value is a
  failure, never a pass", with a pointer to this document.
- `gate_stats` (line 1079; veto block lines 1107–1122): replaces the "veto removed"
  comment with the enforcement —

  ```python
  if "error" in mc:
      reasons.append(f"permutation test inconclusive: {mc['error']}")
  elif p_sharpe is None or not math.isfinite(float(p_sharpe)):
      reasons.append("permutation p-value missing — edge cannot be certified (fail-closed)")
  elif float(p_sharpe) >= PERMUTATION_P_MAX:
      reasons.append(f"permutation p {p_sharpe} >= {PERMUTATION_P_MAX} ...")
  ```

  `PERMUTATION_P_MAX = 0.05` (line 97) already existed and was previously unused; it is
  now the single threshold, not a duplicated literal.
- The entries-null comment (line ~986) no longer claims the permutation veto "never could"
  answer the entry question; the statistic still cannot (ordering luck ≠ entry luck), and
  that stays true with the veto restored.

Consumers: `validate_core`/`validate_strategy` and `trading/basket.py` both read
`gate_stats`, so both now inherit the veto. `trading/carry.py` has its own accrual-book
gate with `permutation_p = None` by amendment (no trade ordering exists to permute); it is
out of this reconciliation's scope and unchanged — but note that under invariant #14 a
`None` p-value is a rejection, so the carry amendment remains an explicit, documented
exception rather than a precedent for `gate_stats`.

## 6. Measured effect (real statistics, seed 42, 4h bars/year 2190, initial $1000)

| Fixture | trades | permutation p | bootstrap CI lower | walk-forward | before | after |
| --- | --- | --- | --- | --- | --- | --- |
| wins clustered first, losses last | 50 | 0.0 | +20.90 | 4/5 | validated | **validated** |
| steady alternating +15/−10 | 40 | 0.388 | +7.28 | 5/5 | validated | **rejected** (permutation only) |
| uniform +10 every trade | 40 | 1.0 | +377.65 | 5/5 | validated | **rejected** (permutation only) |
| zero-mean random entries (seed 7) | 60 | 0.009 | −25.68 | 1/5 | rejected | **rejected** (bootstrap + walk-forward) |
| seed-2 shuffle of the winning vector | 50 | 0.765 | +31.77 | 5/5 | validated | **rejected** (permutation only) |

Two things this table states honestly:

1. The cost is real and measurable: a steady edge with a genuinely positive CI and five
   profitable windows is rejected because its shuffles are indistinguishable from it. That
   is invariant #14's declared trade-off, not a bug to be "repaired" by deleting the veto.
2. The veto is **necessary, not sufficient**: the random-entry null produced
   `p = 0.009` and was still rejected by the bootstrap and walk-forward conditions. The
   permutation statistic can look significant on noise, which is exactly why it may not be
   the only condition — and why its absence may not be a pass either.

## 7. Regression tests added (`backend/tests_trading/test_research.py`)

All run the **real** statistics — no monkeypatched verdicts — except the boundary test,
which patches bootstrap/walk-forward *passing* so the permutation condition is the only
variable.

- `test_gate_validates_only_when_all_four_conditions_hold` (line 89): clustered-wins vector
  meets all four → `validated`, `reasons == []`.
- `test_gate_rejects_a_steady_edge_that_fails_the_permutation_veto` (line 101): ≥ 30
  trades, `ci_lower > 0`, walk-forward majority, but `p >= 0.05` → `rejected`, reason names
  the permutation condition. This is the documented false-negative shape pinned as policy.
- `test_gate_rejects_a_random_entry_null` (line 117): zero-mean random entries → `rejected`
  with non-empty reasons (permutation alone did not save it).
- `test_gate_rejects_order_shuffled_winning_trades` (line 128): the winning vector shuffled
  → `rejected` on the permutation veto only.
- `test_gate_treats_permutation_p_as_fail_closed` (line 140): parametrized over
  `0.049 → validated`, `0.05 → rejected`, `0.06 → rejected`, `None → rejected`.

Fixture adjustment, reported explicitly: `test_gate_requires_finite_bootstrap_and_walk_forward_evidence`
(line 34) monkeypatched `p_value_sharpe = 0.9` as inert filler and expected `validated` in
its last case. Its name and its parametrization measure *bootstrap and walk-forward*
evidence only, so the filler now passes (`0.01`) and a comment says why; the permutation
dimension is covered by the dedicated tests above. No assertion was weakened — the case
still proves that a finite CI plus a walk-forward majority validates, and it would now fail
if any of the other three conditions regressed.

## 8. Verification

```
cd backend && uv run pytest -q tests_trading/test_research.py tests_trading/test_registry.py
50 passed, 12 warnings in 3.49s
```

Adjacent consumers of `gate_stats` were also run, since the veto changes their verdicts:

```
cd backend && uv run pytest -q tests_trading/test_basket.py tests_trading/test_search.py
13 passed, 20 warnings in 1.82s
```

Not run: the full `uv run pytest` gate (out of this node's assignment), the trading router
suite, and any live/paper path. `backend/data.db` was not read or written; every test above
uses throwaway or in-memory databases.

## 9. Residual risk

- **Opportunity cost, not capital risk.** Steady-edge candidates that the old code
  validated will now be rejected. The program's stated preference is to miss an edge rather
  than certify a lucky one, and phase B plus the entries-null tier remain the evidence
  channels for the strategies this veto refuses.
- **Historical rows.** Verdicts written before 2026-12-20 under the loose gate are not
  re-judged. Any promotion decision that leans on such a row should be re-measured, not
  trusted.
- **The statistic is still order-only.** Restoring the veto does not make the permutation
  test measure entry luck. If it is ever replaced, the replacement must amend invariant #14
  and the roadmap in the same change, with measured evidence — the failure mode this
  document exists to prevent is a code-only relaxation.
