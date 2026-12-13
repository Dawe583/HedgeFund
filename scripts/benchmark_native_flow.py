"""Deterministic comparative benchmark for the native hourly signed-flow kernel.

Stage 3B candidate (`docs/design/native-quant-roadmap.md`): Python keeps I/O,
symbol mapping, tick conversion and persistence, and Rust only aggregates one
ordered batch of prints into per-bucket integer sums. This harness builds one
seeded synthetic trace, proves the implementations agree exactly on every
bucket, then times them *across the Python boundary* — arrays in, Python lists
out — so the FFI and conversion cost sits inside the measurement instead of
being hidden behind it.

    cd backend
    .venv/bin/python ../scripts/benchmark_native_flow.py --events 200000
    PYTHONPATH=<dir holding hedgefund_native.so> .venv/bin/python \
        ../scripts/benchmark_native_flow.py --events 200000

Synthetic input only: no venue tape is read, nothing is written, and no
strategy, order or ledger path is touched. The reference implementations here
are also what `tests_trading/test_native_flow.py` pins the kernel against, so
the parity the tests assert is the parity this benchmark measures.
"""

from __future__ import annotations

import argparse
import hashlib
import math
import statistics
import sys
import time

import numpy as np

BUCKET_NS = 3_600_000_000_000  # one UTC hour, the desk's flow cadence
DEFAULT_EVENTS = 200_000
DEFAULT_HOURS = 168
DEFAULT_SEED = 20261213
DEFAULT_REPEAT = 9  # roadmap 3A asks for at least seven warm runs
START_NS = 1_767_225_600_000_000_000  # 2026-01-01T00:00:00Z


def synthetic_trades(
    events: int = DEFAULT_EVENTS,
    hours: int = DEFAULT_HOURS,
    seed: int = DEFAULT_SEED,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """One seeded trace of prints: timestamps, tick sizes, sides, validity.

    Sizes are already in integer ticks — the boundary the kernel requires — so
    nothing here stands in for a float that would cross it. Ten percent of the
    prints have an unknown aggressor and two percent are masked out, the two
    shapes a real tape produces and a kernel must not turn into zeros.
    """
    rng = np.random.default_rng(seed)
    span = hours * BUCKET_NS
    ts = np.sort(rng.integers(START_NS, START_NS + span, events, dtype=np.int64))
    size = rng.integers(1, 5_000, events, dtype=np.int64)
    side = rng.choice(np.array([1, -1, 0], dtype=np.int8), events, p=[0.45, 0.45, 0.10])
    valid = rng.random(events) >= 0.02
    return ts, size, side, valid


def reference_python(ts_ns, size_ticks, side, valid, bucket_ns: int = BUCKET_NS):
    """The desk's per-print loop (`trading/desk/frame.py:add_trade_flow`).

    Same contract, integer-accumulated: unknown side counts as a trade and in
    neither side sum, a bucket with no known side has no signed value, and an
    hour with no print yields no row rather than an invented zero.
    """
    buckets: dict[int, list[int]] = {}
    for t, s, d, ok in zip(ts_ns, size_ticks, side, valid):
        if not ok:
            continue
        bucket = buckets.setdefault((int(t) // bucket_ns) * bucket_ns, [0, 0, 0])
        bucket[2] += 1
        if d > 0:
            bucket[0] += int(s)
        elif d < 0:
            bucket[1] += int(s)
    starts = sorted(buckets)
    return (
        starts,
        [buckets[k][0] for k in starts],
        [buckets[k][1] for k in starts],
        [buckets[k][2] for k in starts],
        [buckets[k][0] > 0 or buckets[k][1] > 0 for k in starts],
    )


def reference_numpy(ts_ns, size_ticks, side, valid, bucket_ns: int = BUCKET_NS):
    """Vectorized reference: floor-divide, then scatter-add the integer sums.

    `np.add.at` keeps int64 exactness, but NumPy wraps silently where the
    kernel raises, so this is a comparison baseline, never a certified
    fallback for an overflowing bucket. Only usable prints may create a
    bucket — an hour whose every print was masked has no row, exactly like the
    per-print reference.
    """
    ts = np.asarray(ts_ns, dtype=np.int64)
    size = np.asarray(size_ticks, dtype=np.int64)
    direction = np.asarray(side, dtype=np.int8)
    usable = np.flatnonzero(np.asarray(valid, dtype=bool))
    starts = ((ts[usable] // bucket_ns) * bucket_ns) if usable.size else ts[:0]
    uniq, inverse = np.unique(starts, return_inverse=True)
    buy = np.zeros(uniq.size, dtype=np.int64)
    sell = np.zeros(uniq.size, dtype=np.int64)
    count = np.zeros(uniq.size, dtype=np.int64)
    np.add.at(count, inverse, 1)
    buyer = direction[usable] > 0
    seller = direction[usable] < 0
    np.add.at(buy, inverse[buyer], size[usable][buyer])
    np.add.at(sell, inverse[seller], size[usable][seller])
    return (
        uniq.tolist(),
        buy.tolist(),
        sell.tolist(),
        count.tolist(),
        [b > 0 or s > 0 for b, s in zip(buy.tolist(), sell.tolist())],
    )


def native_module():
    """The optional extension module, or None when the wheel is not installed."""
    try:
        import hedgefund_native
    except ModuleNotFoundError as exc:
        if exc.name != "hedgefund_native":
            raise
        return None
    return hedgefund_native


def native_available() -> bool:
    module = native_module()
    return module is not None and hasattr(module, "signed_flow_buckets")


def native_buckets(ts_ns, size_ticks, side, valid, bucket_ns: int = BUCKET_NS):
    """One call across the boundary: arrays in, Python lists out."""
    module = native_module()
    if module is None:
        raise RuntimeError("hedgefund_native is not installed")
    arrays = module.signed_flow_buckets(ts_ns, size_ticks, side, valid, bucket_ns)
    return tuple(array.tolist() for array in arrays)


def measure(call, repeats: int = DEFAULT_REPEAT) -> dict[str, float]:
    """Median/min/p95 seconds over `repeats` runs after one warm-up call.

    p95 of nine samples is the worst run; it is reported as the tail it is
    rather than smoothed into a claim of stability.
    """
    call()
    samples = []
    for _ in range(repeats):
        started = time.perf_counter()
        call()
        samples.append(time.perf_counter() - started)
    samples.sort()
    tail = min(len(samples) - 1, math.ceil(0.95 * len(samples)) - 1)
    return {
        "median": statistics.median(samples),
        "min": samples[0],
        "p95": samples[tail],
    }


def input_digest(*arrays: np.ndarray) -> str:
    digest = hashlib.sha256()
    for array in arrays:
        digest.update(np.ascontiguousarray(array).tobytes())
    return digest.hexdigest()


def compare(implementations: dict[str, object], args) -> list[str]:
    """Names of implementations that disagree with the Python reference."""
    expected = reference_python(*args)
    return [name for name, fn in implementations.items() if name != "python" and fn(*args) != expected]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--events", type=int, default=DEFAULT_EVENTS)
    parser.add_argument("--hours", type=int, default=DEFAULT_HOURS)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--repeat", type=int, default=DEFAULT_REPEAT)
    options = parser.parse_args(argv)
    if options.events < 1 or options.hours < 1 or options.repeat < 1:
        parser.error("events, hours and repeat must be positive")

    trace = synthetic_trades(options.events, options.hours, options.seed)
    print("native signed-flow benchmark — synthetic trace, no venue data")
    print(
        f"input: {options.events} prints, {options.hours} hourly buckets, "
        f"seed {options.seed}, sha256 {input_digest(*trace)[:16]}"
    )

    implementations = {"python": reference_python, "numpy": reference_numpy}
    if native_available():
        implementations["native"] = native_buckets
    else:
        print("native: hedgefund_native.signed_flow_buckets is not installed — "
              "reference timings only")

    disagreeing = compare(implementations, trace)
    if disagreeing:
        print(f"PARITY FAILURE: {', '.join(disagreeing)} disagree with the Python reference")
        return 1
    print(f"parity: exact on all {len(reference_python(*trace)[0])} buckets")

    rows = []
    for name, fn in implementations.items():
        timing = measure(lambda fn=fn: fn(*trace), options.repeat)
        rows.append((name, timing))

    baseline = dict(rows)["python"]["median"]
    print()
    print(f"{'implementation':<24}{'median ms':>11}{'min ms':>9}{'p95 ms':>9}{'events/s':>12}{'vs python':>11}")
    for name, timing in rows:
        print(
            f"{name:<24}{timing['median'] * 1e3:>11.2f}{timing['min'] * 1e3:>9.2f}"
            f"{timing['p95'] * 1e3:>9.2f}{options.events / timing['median']:>12,.0f}"
            f"{baseline / timing['median']:>10.2f}x"
        )
    if native_available():
        empty = (
            np.zeros(0, dtype=np.int64),
            np.zeros(0, dtype=np.int64),
            np.zeros(0, dtype=np.int8),
            np.zeros(0, dtype=bool),
        )
        overhead = measure(lambda: native_buckets(*empty), options.repeat)["median"]
        print()
        print(f"fixed cost: {overhead * 1e6:.2f} us per native call on an empty batch")
    print()
    print("Wall times include the Python boundary in both directions, and the Python")
    print("reference reads the same arrays. This measures the kernel alone: no")
    print("parsing, frame build, persistence or signal is in the numbers.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
