"""Stage 3B signed-flow candidate: exact parity across the Python boundary.

`hedgefund_native.signed_flow_buckets` is an offline candidate, not a live
input — nothing under `trading/` imports it and it activates no desk path.
Python keeps I/O, symbol mapping, tick conversion and persistence; the kernel
only aggregates one ordered batch of prints into per-bucket integer sums.

These tests pin the contract the desk's per-print loop already has
(`trading/desk/frame.py:add_trade_flow` and `_flow_extra`): an unknown
aggressor is a trade but not a zero, an hour with no known side carries no
signed value, a masked print is skipped rather than zeroed, and an hour with
no print yields no row. They also pin the error contract — ordering, side
codes, sizes, lengths, bucket width, overflow — and the chunked-batch
determinism that lets Python own the boundary.

The reference implementations live in `scripts/benchmark_native_flow.py`, so
the parity asserted here is the parity the benchmark measures. The reference
tests run without the wheel; the kernel tests skip when it is not installed.
"""

import importlib.util
from itertools import pairwise
from pathlib import Path

import numpy as np
import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "benchmark_native_flow.py"
SPEC = importlib.util.spec_from_file_location("benchmark_native_flow", SCRIPT)
bench = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(bench)

HOUR = bench.BUCKET_NS
MAX = 2**63 - 1


def trace(ts, size, side, valid=None):
    """One batch of prints, with validity defaulting to every print vouched for."""
    count = len(ts)
    return (
        np.asarray(ts, dtype=np.int64),
        np.asarray(size, dtype=np.int64),
        np.asarray(side, dtype=np.int8),
        np.asarray(np.ones(count, dtype=bool) if valid is None else valid, dtype=bool),
    )


CASES = [
    {
        "name": "empty batch",
        "trace": trace([], [], []),
        "expect": ([], [], [], [], []),
    },
    {
        "name": "single buyer print",
        "trace": trace([0], [7], [1]),
        "expect": ([0], [7], [0], [1], [True]),
    },
    {
        # One nanosecond either side of the boundary, plus a negative
        # timestamp: the bucket key floors, it never truncates toward zero.
        "name": "hour boundaries",
        "trace": trace([-1, 0, HOUR - 1, HOUR, 2 * HOUR + 5], [1, 2, 3, 4, 5], [1] * 5),
        "expect": ([-HOUR, 0, HOUR, 2 * HOUR], [1, 5, 4, 5], [0, 0, 0, 0], [1, 2, 1, 1], [True] * 4),
    },
    {
        # The desk's rule: unknown is a trade, not a zero on either side, and
        # an unknown-only hour has no signed value at all.
        "name": "unknown sides only",
        "trace": trace([0, 0], [5, 6], [0, 0]),
        "expect": ([0], [0], [0], [2], [False]),
    },
    {
        "name": "mixed known and unknown",
        "trace": trace([0, 0, 0], [5, 6, 7], [1, 0, -1]),
        "expect": ([0], [5], [7], [3], [True]),
    },
    {
        # Zero-size prints on known sides: counted, but not signed flow, which
        # is exactly what `buy + sell > 0` says in the desk.
        "name": "zero sizes on known sides",
        "trace": trace([0, 0], [0, 0], [1, -1]),
        "expect": ([0], [0], [0], [2], [False]),
    },
    {
        # A masked print is unusable, not zero: its side code and size are
        # never inspected, so junk there must not raise.
        "name": "masked junk row",
        "trace": trace([0, 0], [5, -9], [1, 7], [True, False]),
        "expect": ([0], [5], [0], [1], [True]),
    },
    {
        # A batch whose prints are all unusable is an empty batch, not zeros.
        "name": "every print masked",
        "trace": trace([0, HOUR], [5, 6], [1, -1], [False, False]),
        "expect": ([], [], [], [], []),
    },
    {
        "name": "duplicate timestamps",
        "trace": trace([5, 5, 5], [1, 2, 3], [1, -1, 0]),
        "expect": ([0], [1], [2], [3], [True]),
    },
    {
        # A silent hour produces no row — never an invented zero-volume hour.
        "name": "hours with no prints",
        "trace": trace([0, 3 * HOUR], [1, 2], [1, -1]),
        "expect": ([0, 3 * HOUR], [1, 0], [0, 2], [1, 1], [True, True]),
    },
    {
        "name": "one-nanosecond buckets",
        "trace": trace([0, 1, 2], [1, 1, 1], [1, -1, 0]),
        "bucket_ns": 1,
        "expect": ([0, 1, 2], [1, 0, 0], [0, 1, 0], [1, 1, 1], [True, True, False]),
    },
    {
        # One representable step below the accumulation ceiling, reached exactly.
        "name": "near-ceiling sizes",
        "trace": trace([0, 0], [MAX // 2, MAX // 2], [1, 1]),
        "expect": ([0], [MAX - 1], [0], [2], [True]),
    },
]


@pytest.fixture
def kernel():
    if not bench.native_available():
        pytest.skip("hedgefund_native.signed_flow_buckets is not installed")
    return bench.native_module()


def merged(parts):
    """Re-aggregate per-chunk results the way Python would merge a chunked batch."""
    slots: dict[int, int] = {}
    starts, buy, sell, count = [], [], [], []
    for part_starts, part_buy, part_sell, part_count, _ in parts:
        for index, start in enumerate(part_starts):
            slot = slots.get(start)
            if slot is None:
                slot = slots[start] = len(starts)
                starts.append(start)
                buy.append(0)
                sell.append(0)
                count.append(0)
            buy[slot] += part_buy[index]
            sell[slot] += part_sell[index]
            count[slot] += part_count[index]
    order = sorted(range(len(starts)), key=starts.__getitem__)
    return (
        [starts[i] for i in order],
        [buy[i] for i in order],
        [sell[i] for i in order],
        [count[i] for i in order],
        [buy[i] > 0 or sell[i] > 0 for i in order],
    )


@pytest.mark.parametrize("case", CASES, ids=[case["name"] for case in CASES])
def test_references_match_the_desk_semantics(case):
    """Both references reproduce the desk's rules exactly, on every edge case."""
    bucket_ns = case.get("bucket_ns", HOUR)
    assert bench.reference_python(*case["trace"], bucket_ns) == case["expect"]
    assert bench.reference_numpy(*case["trace"], bucket_ns) == case["expect"]


@pytest.mark.parametrize("case", CASES, ids=[case["name"] for case in CASES])
def test_native_matches_the_references(case, kernel):
    bucket_ns = case.get("bucket_ns", HOUR)
    assert bench.native_buckets(*case["trace"], bucket_ns) == case["expect"]
    assert bench.native_buckets(*case["trace"], bucket_ns) == bench.reference_python(
        *case["trace"], bucket_ns
    )


def test_synthetic_trace_parity_across_every_bucket(kernel):
    """The benchmark's own workload, on a full day of hourly buckets."""
    args = bench.synthetic_trades(events=5_000, hours=24, seed=3)
    expected = bench.reference_python(*args)
    assert len(expected[0]) == 24
    assert sum(expected[3]) == int(args[3].sum())
    assert bench.native_buckets(*args) == expected
    assert bench.native_buckets(*args) == bench.reference_numpy(*args)


def test_prefix_invariance(kernel):
    """A bucket-aligned prefix agrees exactly; a mid-hour cut only ever undercounts."""
    ts, size, side, valid = bench.synthetic_trades(events=4_000, hours=12, seed=11)
    full = bench.native_buckets(ts, size, side, valid)
    for hours in (0, 1, 5, 11, 12):
        cut = int(np.searchsorted(ts, bench.START_NS + hours * HOUR, side="left"))
        part = bench.native_buckets(ts[:cut], size[:cut], side[:cut], valid[:cut])
        assert part == tuple(values[:len(part[0])] for values in full)

    cut = int(np.searchsorted(ts, bench.START_NS + 6 * HOUR + HOUR // 3, side="left"))
    part = bench.native_buckets(ts[:cut], size[:cut], side[:cut], valid[:cut])
    assert part[3][-1] <= full[3][6]
    assert part[1][-1] <= full[1][6]
    assert part[2][-1] <= full[2][6]


def test_chunk_boundaries_merge_to_the_single_batch(kernel):
    """Random chunking is Python's job, and it must reconstruct the same buckets."""
    ts, size, side, valid = bench.synthetic_trades(events=6_000, hours=36, seed=5)
    expected = bench.native_buckets(ts, size, side, valid)
    cuts = [0, *sorted(int(c) for c in np.random.default_rng(5).integers(0, 6_000, 9)), 6_000]
    parts = [
        bench.native_buckets(ts[a:b], size[a:b], side[a:b], valid[a:b])
        for a, b in pairwise(cuts)
    ]
    assert merged(parts) == expected


def test_strided_input_matches_contiguous(kernel):
    """No silent copy or rejection: a view is read element by element."""
    ts, size, side, valid = bench.synthetic_trades(events=200, hours=6, seed=8)
    stride = (slice(None, None, 3),)
    assert bench.native_buckets(ts[stride], size[stride], side[stride], valid[stride]) == (
        bench.reference_python(ts[stride], size[stride], side[stride], valid[stride])
    )


def test_overflow_is_an_error_not_a_wrap(kernel):
    half = MAX // 2 + 1
    with pytest.raises(OverflowError):
        kernel.signed_flow_buckets(*trace([0, 0], [half, half], [1, 1]), HOUR)
    with pytest.raises(OverflowError):
        kernel.signed_flow_buckets(*trace([0, 0], [half, half], [-1, -1]), HOUR)
    assert bench.native_buckets(*trace([0], [MAX], [1])) == ([0], [MAX], [0], [1], [True])


def test_unsorted_timestamps_are_rejected(kernel):
    with pytest.raises(ValueError, match="non-decreasing"):
        kernel.signed_flow_buckets(*trace([2 * HOUR, HOUR], [1, 1], [1, 1]), HOUR)


def test_bad_side_codes_and_sizes_are_rejected(kernel):
    for side in (2, -2):
        with pytest.raises(ValueError, match="side codes"):
            kernel.signed_flow_buckets(*trace([0], [1], [side]), HOUR)
    with pytest.raises(ValueError, match="non-negative"):
        kernel.signed_flow_buckets(*trace([0], [-1], [1]), HOUR)


def test_length_and_bucket_width_are_validated(kernel):
    ts, size, side, valid = trace([0, 1], [1, 1], [1, 1])
    with pytest.raises(ValueError, match="same length"):
        kernel.signed_flow_buckets(ts, size[:-1], side, valid, HOUR)
    for width in (0, -HOUR):
        with pytest.raises(ValueError, match="positive"):
            kernel.signed_flow_buckets(ts, size, side, valid, width)


def test_dtypes_are_not_silently_widened(kernel):
    ts, size, side, valid = trace([0], [1], [1])
    with pytest.raises(TypeError):
        kernel.signed_flow_buckets(ts.astype(np.int32), size, side, valid, HOUR)
    with pytest.raises(TypeError):
        kernel.signed_flow_buckets(ts, size.astype(np.float64), side, valid, HOUR)


def test_repeated_calls_are_deterministic(kernel):
    args = bench.synthetic_trades(events=1_000, hours=8, seed=13)
    assert bench.native_buckets(*args) == bench.native_buckets(*args)
