# Native core decision: roadmap stage 3B (Rust shadow-replay aggregation) rejected — 2026-12-20

Date: 2026-12-20. Node: Wave 3 EXEC / 3B.
Decision: **3B is REJECTED.** Python remains the implementation of shadow-replay
aggregation; no further Rust port of that stage is authorized by this evidence.
Scope: the decision record only. No code, kernel, dependency, roadmap or ledger
file was changed by this node.
Evidence: `docs/research/native-shadow-replay-profile-2026-12-14.md` (the measured
profile), `docs/design/native-quant-roadmap.md` §3A/§3B/§3C (lines 207–259).

## 1. What 3B proposed

Roadmap §3B asks for a PyO3/maturin batch interface over contiguous timestamps,
tick sizes, side codes and validity masks, shadowed against the Python
implementation on identical traces. §3C sets the release gate that decides
whether any such port ships:

> at least 20% lower end-to-end replay time or peak RSS on the target workload,
> without a material tail-latency regression on either architecture
> (`native-quant-roadmap.md`, lines 237–239)

3B therefore succeeds only if the port moves the **whole** measured pipeline. A
faster kernel that disappears at the Python boundary does not qualify, and §3C
already names that failure: "Reject ports whose gain disappears at the Python
boundary" (line 21).

## 2. What was measured

`scripts/benchmark_shadow_replay.py` replayed one deterministic synthetic
HIP-3-shaped tape: 50,000 unique prints plus 1,000 exact retry payloads
(51,000 rows) across 24 hourly buckets, input SHA-256 beginning
`766ce618d9f06409`, size scale 1,000,000 integer ticks per unit, ten percent
unknown aggressors. Both paths used the production `trading.shadow_tape`
validation/deduplication code and matched exactly on buyer/seller integer-tick
totals and print counts. Seven warm repetitions followed one cold run per
architecture; CI runners are 4-CPU, and CPU frequency state was unavailable on
both, so throttling could neither be detected nor ruled out.

| architecture | pipeline | median | events/s | total change |
|---|---|---:|---:|---:|
| x86-64, AMD EPYC 9V45 | Python replay | 181.68 ms | 280,721 | — |
| x86-64, AMD EPYC 9V45 | native candidate | 192.07 ms | 265,523 | **5.7% slower** |
| aarch64, model unavailable | Python replay | 300.41 ms | 169,767 | — |
| aarch64, model unavailable | native candidate | 325.21 ms | 156,821 | **8.3% slower** |

Stage medians, same runs:

| stage | x86 Python | x86 native | aarch64 Python | aarch64 native |
|---|---:|---:|---:|---:|
| JSON parse | 58.70 ms | 54.98 ms | 93.25 ms | 91.15 ms |
| validation + deduplication | 90.25 ms | 88.24 ms | 136.21 ms | 134.81 ms |
| Decimal aggregation | 33.27 ms | — | 71.17 ms | — |
| integer tick conversion | — | 48.45 ms | — | 98.61 ms |
| Rust aggregation across FFI | — | **0.32 ms** | — | **0.40 ms** |

The stage medians reconstruct the totals to within 0.6 ms on every row
(x86 Python 182.22 vs 181.68; x86 native 191.99 vs 192.07; aarch64 Python
300.63 vs 300.41; aarch64 native 324.97 vs 325.21). No material stage is
missing from the accounting, so the ranking below is not an artifact of an
unmeasured component.

## 3. Why the port fails, arithmetically

1. **The kernel is already free.** 0.32 ms (x86) and 0.40 ms (aarch64) against
   totals of 181.68 ms and 300.41 ms. The stage being ported is 0.18% and 0.13%
   of the pipeline it is supposed to accelerate.
2. **JSON parse plus validation/deduplication is the pipeline.** 148.95 ms of
   181.68 ms (82%) on x86, 229.46 ms of 300.41 ms (76%) on aarch64. Both stay
   in Python in this candidate, and both are dominated by work a different
   aggregation kernel cannot touch: payload parsing and per-print identity
   validation/deduplication.
3. **The candidate pays for its own boundary.** Integer tick conversion costs
   48.45 ms (x86) and 98.61 ms (aarch64) — more than the Decimal aggregation it
   replaces (33.27 ms and 71.17 ms), a loss of 15.18 ms and 27.44 ms in the
   ported stages alone. Its small parse (−3.72 ms / −2.10 ms) and validation
   (−2.01 ms / −1.40 ms) gains offset only part of that, leaving the measured
   10.39 ms (5.7%) and 24.80 ms (8.3%) regressions.
4. **Even a free kernel would miss the gate on x86.** Deleting the Decimal
   aggregation outright — 33.27 ms to zero, with zero conversion cost, an upper
   bound the candidate does not approach — yields 18.3% end-to-end on x86-64,
   below the 20% gate. Only aarch64 (23.7%) would clear it in that hypothetical.
   A port that must also pay 48.45 ms of conversion cannot reach the gate at all.

The roadmap's own summary of the failure is unchanged by this record: the batch
signed-flow candidate "is slower on both architectures and fails the roadmap's
20% end-to-end release gate by a wide margin" (profile, lines 59–67).

## 4. The exact condition that reopens 3B

3B reopens only on a **new candidate** that, on matched warm benchmarks,
measures **≥ 20% lower end-to-end replay time (or peak RSS) than the Python
pipeline on the same frozen input, on both x86-64 and aarch64**, with:

- the same warm protocol (one cold run, ≥ 7 warm repetitions, median plus p95/p99
  reported), recorded CPU model, thread count, compiler flags and wheel hash;
- exact parity on buyer/seller integer-tick totals, print counts, IDs, validity
  and direction, and no material tail-latency regression on either architecture;
- the 3A baseline complete for the workload in question — licensed private
  traces and the frame construction, signal, risk and persistence profiles that
  the synthetic tape does not cover (profile, lines 74–79).

Anything less leaves 3B closed. In particular these do **not** reopen it: a
faster kernel microbenchmark, a synthetic-only result, an estimate extrapolated
from stage medians, or a single-architecture win. A candidate whose saving is
theorized rather than measured end-to-end is the failure mode §3C exists to
reject.

The one design the profile itself names as potentially shifting the balance — a
pipeline that validates directly into integer ticks, so the conversion is not a
second pass — is a **new candidate** under the condition above, not a reopening
of this one.

## 5. What this decision does not say

- It rejects the *signed-flow batch aggregation port*, not Rust in general. The
  existing first-party exports (`barrier_labels`, `quant_ensemble_signals`) and
  the Nautilus execution path are untouched.
- It does not close 3A. The baseline is synthetic only, frequency state was
  unavailable, and licensed private traces plus frame, signal, risk and
  persistence profiles are still missing.
- It does not decide 3C artifact selection, fallback or rollback, which remain
  open for any future certified candidate.
- It records a decision on existing evidence. No new measurement was run for
  this document; nothing here should be cited as a benchmark.

## 6. Residual risk

- **Rejection rests on synthetic input.** A real licensed trace with different
  parse/validation proportions could shift the balance, and this record cannot
  see that. That risk is the reason §4 requires the 3A baseline rather than an
  inference from this tape.
- **The boundary could move in Python's favour, not Rust's.** A faster JSON
  parser or a cheaper dedup path would make the aggregation share *smaller*
  still, widening the gap this decision records. Such a change needs its own
  profile and does not require 3B.
- **Throttling was not ruled out.** Both runners lacked CPU frequency state, so
  the absolute medians are not comparable across runs; the *relative* stage
  shares and the sign of the change are, and both point the same way on two
  architectures.
- **A future candidate may still win.** If one does, it must arrive with
  matched-warm end-to-end evidence meeting §4 — this decision blocks an
  uneconomic port, not a measured improvement.
