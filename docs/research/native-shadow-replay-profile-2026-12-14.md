# Native shadow replay profile — 2026-12-14

This is a performance/engineering measurement, not alpha evidence and not a
production cutover approval. It evaluates the first native-core candidate in
`docs/design/native-quant-roadmap.md`: hourly signed-flow aggregation.

## Method

`scripts/benchmark_shadow_replay.py` generated one deterministic synthetic
HIP-3-shaped tape: 50,000 unique prints plus 1,000 exact retry payloads
(51,000 payload rows) across 24 hourly buckets. Input SHA-256 begins
`766ce618d9f06409`; size scale was 1,000,000 integer ticks per unit. Exact
retries exercise reconnect-style duplication; the side sampler targets ten
percent unknown aggressors. Both implementations used the production
`trading.shadow_tape` validation/deduplication code and matched exactly on
buyer/seller integer-tick totals and print counts.

The measured Python pipeline is:

```text
JSON parse -> validate/deduplicate -> Decimal forensic aggregation
```

The native-assisted upper-bound candidate is:

```text
JSON parse -> validate/deduplicate -> integer tick conversion -> Rust aggregation
```

The candidate is an upper bound, not a replacement: forensic IDs, issue
reporting, persistence, frame construction, feature/signal math, risk and
policy remain in Python and are mostly outside the comparison. CI ran seven
warm repetitions after one cold run on both hosted architectures. CPU
frequency state was unavailable in both runners, so throttling could neither
be detected nor ruled out.

## Matched CI results

| architecture / CPU | pipeline | median | p95 | p99 | events/s | total change |
|---|---|---:|---:|---:|---:|---:|
| x86-64, AMD EPYC 9V45, 4 CPUs | Python replay | 181.68 ms | 188.74 ms | 188.74 ms | 280,721 | — |
| x86-64, AMD EPYC 9V45, 4 CPUs | native candidate | 192.07 ms | 197.37 ms | 197.37 ms | 265,523 | **5.7% slower** |
| aarch64, model unavailable, 4 CPUs | Python replay | 300.41 ms | 306.26 ms | 306.26 ms | 169,767 | — |
| aarch64, model unavailable, 4 CPUs | native candidate | 325.21 ms | 328.26 ms | 328.26 ms | 156,821 | **8.3% slower** |

Native extension hashes in the measured wheels began `755796adf19cb606`
(x86-64) and `284c4ccfc96b9296` (aarch64).

Median stage times:

| stage | x86-64 Python | x86-64 native path | aarch64 Python | aarch64 native path |
|---|---:|---:|---:|---:|
| JSON parse | 58.70 ms | 54.98 ms | 93.25 ms | 91.15 ms |
| validation + deduplication | 90.25 ms | 88.24 ms | 136.21 ms | 134.81 ms |
| Decimal aggregation | 33.27 ms | — | 71.17 ms | — |
| integer tick conversion | — | 48.45 ms | — | 98.61 ms |
| Rust aggregation across FFI | — | 0.32 ms | — | 0.40 ms |

## Decision and limits

The largest end-to-end cost is **validation plus deduplication**, followed by
JSON parsing. The Rust aggregation kernel itself is effectively free at this
batch size, but the Python-owned integer tick conversion costs more than the
Decimal aggregation it replaces. Consequently the measured batch candidate is
slower on both architectures and fails the roadmap's 20% end-to-end release
gate by a wide margin. **The signed-flow port is rejected in its current form;
Python remains the implementation.**

This does not prove that no future pipeline could benefit. A design that
validates directly into integer ticks, or one dominated by much larger
already-validated batches, could shift the cost balance. That would be a new
candidate requiring the same parity and tail-latency evidence.

Stage 3A is still not closed: this covers a synthetic trace only, frequency
state was unavailable, and licensed private traces plus frame construction,
signal, risk and persistence profiles remain missing. Stage 3B's economic
question is answered negatively for the current batch candidate, but the
roadmap dependency still leaves it open until the 3A measurement baseline is
complete.
