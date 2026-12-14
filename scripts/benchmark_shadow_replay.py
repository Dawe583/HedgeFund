"""Profile the end-to-end shadow-tape replay around the native signed-flow kernel.

The kernel benchmark (`scripts/benchmark_native_flow.py`) measures aggregation
only. This harness measures the pipeline that would actually use it: JSON
parsing, venue-print validation/deduplication, Python Decimal aggregation,
tick conversion, and the native aggregation call across the Python boundary.
The production validation and aggregation stages come from
`trading.shadow_tape`; they are not benchmark-only copies.

Synthetic input is the default. A captured SQLite store can be benchmarked
with `--sqlite PATH --symbol xyz:GOLD --start-ms ... --end-ms ...`; the store
is opened read-only and nothing is written back. The native-assisted path is
an upper-bound candidate, not a replacement for forensic replay: validation,
identity preservation, issue reporting, persistence and policy stay in Python.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import platform
import resource
import sqlite3
import statistics
import subprocess
import sys
import time
from decimal import Decimal
from importlib.metadata import version
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from trading.shadow_tape import HOUR, aggregate_indexed, index_prints  # noqa: E402

DEFAULT_EVENTS = 50_000
DEFAULT_HOURS = 24
DEFAULT_REPEAT = 7
DEFAULT_SEED = 20261214
DEFAULT_SIZE_SCALE = 1_000_000
SYMBOL = "xyz:GOLD"
START_MS = 480000 * HOUR


def synthetic_payloads(events: int, hours: int, seed: int, size_scale: int,
                       duplicate_rate: float = 0.02, unknown_rate: float = 0.10,
                       symbol: str = SYMBOL) -> tuple[list[str], dict]:
    """One deterministic clean tape: exact retries and unknown sides, no corrupt facts."""
    if not 0 <= duplicate_rate < 1 or not 0 <= unknown_rate < 1:
        raise ValueError("duplicate and unknown rates must be in [0, 1)")
    rng = np.random.default_rng(seed)
    start = START_MS
    span = hours * HOUR
    times = np.sort(rng.integers(start + 1, start + span, events, dtype=np.int64))
    ticks = rng.integers(1, 5_000, events, dtype=np.int64)
    sides = rng.choice(np.array(["B", "A", "?"]), events, p=[
        (1 - unknown_rate) / 2, (1 - unknown_rate) / 2, unknown_rate,
    ])
    prices = np.round(rng.uniform(2_000, 3_000, events), 2)
    unique = []
    for tid, (ts, size_ticks, side, price) in enumerate(zip(times, ticks, sides, prices), 1):
        size = Decimal(int(size_ticks)) / Decimal(size_scale)
        unique.append(json.dumps({
            "coin": symbol, "time": int(ts), "tid": tid, "px": format(price, ".2f"),
            "sz": format(size, "f"), "side": str(side),
        }, sort_keys=True, separators=(",", ":")))
    duplicate_count = int(events * duplicate_rate)
    duplicates = [unique[int(i)] for i in rng.choice(events, duplicate_count, replace=False)] if duplicate_count else []
    payloads = unique + duplicates
    order = np.random.default_rng(seed + 1).permutation(len(payloads))
    shuffled = [payloads[int(i)] for i in order]
    return shuffled, {
        "start_ms": start, "end_ms": start + span, "unique_prints": events,
        "duplicate_payloads": duplicate_count, "unknown_rate": unknown_rate,
    }


def sqlite_payloads(path: Path, symbol: str, start_ms: int, end_ms: int) -> tuple[list[str], dict]:
    """Read one closed capture window without opening the store for writing."""
    uri = path.resolve().as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    try:
        rows = [row[0] for row in conn.execute(
            "SELECT payload FROM events WHERE symbol=? AND channel='trades'"
            " AND event_ms>=? AND event_ms<? ORDER BY event_ms,id",
            (symbol, start_ms, end_ms),
        )]
    finally:
        conn.close()
    return rows, {"start_ms": start_ms, "end_ms": end_ms, "unique_prints": None, "duplicate_payloads": None}


def payload_digest(payloads: list[str]) -> str:
    digest = hashlib.sha256()
    for payload in payloads:
        digest.update(payload.encode())
        digest.update(b"\n")
    return digest.hexdigest()


def _timed(stage_times: dict[str, float], name: str, fn):
    start = time.perf_counter()
    out = fn()
    stage_times[name] = stage_times.get(name, 0.0) + time.perf_counter() - start
    return out


def python_replay_profile(payloads: list[str], symbol: str, start_ms: int, end_ms: int):
    stages: dict[str, float] = {}
    total_start = time.perf_counter()
    trades = _timed(stages, "parse_json", lambda: [json.loads(payload) for payload in payloads])
    buckets = _timed(stages, "validate_deduplicate", lambda: index_prints(symbol, start_ms, end_ms, trades))
    bars = _timed(stages, "aggregate_decimal", lambda: aggregate_indexed(buckets))
    stages["total"] = time.perf_counter() - total_start
    return stages, bars


def _size_ticks(size: Decimal, size_scale: int) -> int:
    scaled = size * size_scale
    integral = scaled.to_integral_value()
    if scaled != integral:
        raise ValueError(f"size {size} is not an exact multiple of the declared tick scale")
    return int(integral)


def indexed_tick_arrays(buckets, size_scale: int):
    """Convert validated unique facts once; conversion remains Python-owned."""
    rows = []
    for hour in sorted(buckets):
        prints, _ = buckets[hour]
        for (ts_ms, _tid), fact in sorted(prints.items()):
            if fact is None:
                continue
            _price, size, side_text = fact
            side = 1 if side_text == "B" else -1 if side_text == "A" else 0
            rows.append((ts_ms * 1_000_000, _size_ticks(size, size_scale), side))
    rows.sort()
    count = len(rows)
    ts = np.empty(count, dtype=np.int64)
    size = np.empty(count, dtype=np.int64)
    side = np.empty(count, dtype=np.int8)
    for index, (ts_ns, ticks, direction) in enumerate(rows):
        ts[index] = ts_ns
        size[index] = ticks
        side[index] = direction
    valid = np.ones(count, dtype=bool)
    return ts, size, side, valid


def native_replay_profile(payloads: list[str], symbol: str, start_ms: int, end_ms: int, size_scale: int):
    import hedgefund_native

    def aggregate(arrays):
        return tuple(
            array.tolist()
            for array in hedgefund_native.signed_flow_buckets(*arrays, HOUR * 1_000_000)
        )

    stages: dict[str, float] = {}
    total_start = time.perf_counter()
    trades = _timed(stages, "parse_json", lambda: [json.loads(payload) for payload in payloads])
    buckets = _timed(stages, "validate_deduplicate", lambda: index_prints(symbol, start_ms, end_ms, trades))
    arrays = _timed(stages, "tick_conversion", lambda: indexed_tick_arrays(buckets, size_scale))
    native = _timed(stages, "native_aggregation_ffi", lambda: aggregate(arrays))
    stages["total"] = time.perf_counter() - total_start
    return stages, native


def python_totals(bars) -> dict[int, tuple[Decimal, Decimal, int]]:
    return {
        int(bar["open_ms"]): (Decimal(bar["buy"]), Decimal(bar["sell"]), len(bar["ids"]))
        for bar in bars
    }


def native_totals(native, size_scale: int) -> dict[int, tuple[Decimal, Decimal, int]]:
    starts, buy, sell, count, _signed = native
    scale = Decimal(size_scale)
    return {
        int(start_ns // 1_000_000): (Decimal(int(b)) / scale, Decimal(int(s)) / scale, int(c))
        for start_ns, b, s, c in zip(starts, buy, sell, count)
    }


def assert_signed_parity(bars, native, size_scale: int) -> None:
    expected = python_totals(bars)
    got = native_totals(native, size_scale)
    hours = set(expected) | set(got)
    for hour in sorted(hours):
        reference = expected.get(hour, (Decimal(0), Decimal(0), 0))
        candidate = got.get(hour, (Decimal(0), Decimal(0), 0))
        if reference != candidate:
            raise AssertionError(
                f"native signed-flow parity failed in hour {hour}: python={reference}, native={candidate}"
            )


def percentile(samples: list[float], q: float) -> float:
    ordered = sorted(samples)
    index = max(0, math.ceil(q * len(ordered)) - 1)
    return ordered[index]


def summarize(samples: list[float]) -> dict[str, float]:
    return {
        "min": min(samples), "median": statistics.median(samples),
        "p95": percentile(samples, 0.95), "p99": percentile(samples, 0.99),
    }


def transpose_stage_samples(runs: list[dict[str, float]]) -> dict[str, dict[str, float]]:
    names = sorted({name for run in runs for name in run})
    return {
        name: summarize([run.get(name, 0.0) for run in runs])
        for name in names
    }


def cpu_model() -> str:
    try:
        for line in Path("/proc/cpuinfo").read_text(errors="replace").splitlines():
            if line.startswith("model name") or line.startswith("Model"):
                return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return "unavailable"


def frequency_state() -> dict:
    base = Path("/sys/devices/system/cpu/cpu0/cpufreq")
    try:
        current = int((base / "scaling_cur_freq").read_text())
        maximum = int((base / "cpuinfo_max_freq").read_text())
    except (OSError, ValueError):
        return {"state": "unavailable", "throttled": None}
    return {
        "state": f"{current / 1e6:.2f}/{maximum / 1e6:.2f} GHz",
        "throttled": current < maximum * 0.95,
    }


def rustc_version() -> str:
    try:
        return subprocess.check_output(["rustc", "-vV"], text=True, timeout=3).splitlines()[0]
    except (OSError, subprocess.SubprocessError, IndexError):
        return "unavailable"


def metadata() -> dict:
    native_path = None
    native_sha256 = None
    try:
        import hedgefund_native
        extension = getattr(hedgefund_native, "hedgefund_native", hedgefund_native)
        native_path = getattr(extension, "__file__", None)
        if native_path and Path(native_path).is_file():
            native_sha256 = hashlib.sha256(Path(native_path).read_bytes()).hexdigest()
    except ModuleNotFoundError:
        pass
    return {
        "platform": platform.platform(), "machine": platform.machine(),
        "python": platform.python_version(), "numpy": version("numpy"),
        "cpu_model": cpu_model(), "logical_cpus": os.cpu_count(),
        "frequency": frequency_state(), "rustc": rustc_version(),
        "rustflags": os.environ.get("RUSTFLAGS", ""),
        "native_module": native_path, "native_sha256": native_sha256,
        "thread_env": {key: os.environ.get(key) for key in (
            "OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS",
        )},
    }


def profile_implementation(fn, repeat: int):
    cold_stages, cold_output = fn()
    warm_runs = []
    output = cold_output
    for _ in range(repeat):
        stages, output = fn()
        warm_runs.append(stages)
    return cold_stages, warm_runs, output


def rss_mib() -> float:
    # Linux ru_maxrss is KiB. It is a process high-water mark, not an allocation delta.
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--events", type=int, default=DEFAULT_EVENTS)
    parser.add_argument("--hours", type=int, default=DEFAULT_HOURS)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--repeat", type=int, default=DEFAULT_REPEAT)
    parser.add_argument("--size-scale", type=int, default=DEFAULT_SIZE_SCALE)
    parser.add_argument("--sqlite", type=Path)
    parser.add_argument("--symbol", default=SYMBOL)
    parser.add_argument("--start-ms", type=int)
    parser.add_argument("--end-ms", type=int)
    parser.add_argument("--json-out", type=Path)
    options = parser.parse_args(argv)
    if options.events < 1 or options.hours < 1 or options.repeat < 1:
        parser.error("events, hours and repeat must be positive")
    if options.size_scale <= 0 or 10 ** round(math.log10(options.size_scale)) != options.size_scale:
        parser.error("size scale must be a positive power of ten")
    if options.sqlite is not None:
        if options.start_ms is None or options.end_ms is None or options.start_ms >= options.end_ms:
            parser.error("--sqlite requires --start-ms and --end-ms for a half-open window")
        payloads, shape = sqlite_payloads(options.sqlite, options.symbol, options.start_ms, options.end_ms)
        source = {"kind": "sqlite", "path": str(options.sqlite)}
    else:
        if options.hours > 96:
            parser.error("synthetic replay is bounded to at most 96 whole hours")
        payloads, shape = synthetic_payloads(
            options.events, options.hours, options.seed, options.size_scale, symbol=options.symbol
        )
        source = {"kind": "synthetic", "seed": options.seed}
    if (options.sqlite is not None and options.json_out is not None
            and options.sqlite.expanduser().resolve() == options.json_out.expanduser().resolve()):
        parser.error("--json-out must not overwrite the --sqlite input tape")
    if not payloads:
        parser.error("input contains no trade payloads")
    start_ms = shape["start_ms"]
    end_ms = shape["end_ms"]
    input_sha256 = payload_digest(payloads)

    def python_run():
        return python_replay_profile(payloads, options.symbol, start_ms, end_ms)

    def native_run():
        return native_replay_profile(payloads, options.symbol, start_ms, end_ms, options.size_scale)

    python_cold, python_warm, python_bars = profile_implementation(python_run, options.repeat)
    python_peak_rss = rss_mib()
    try:
        native_cold, native_warm, native_out = profile_implementation(native_run, options.repeat)
    except ModuleNotFoundError:
        print("native: hedgefund_native.signed_flow_buckets is not installed", file=sys.stderr)
        return 2
    native_peak_rss = rss_mib()
    assert_signed_parity(python_bars, native_out, options.size_scale)
    validated_prints = sum(len(bar["ids"]) for bar in python_bars)

    result = {
        "schema": 1,
        "source": source,
        "symbol": options.symbol,
        "start_ms": start_ms,
        "end_ms": end_ms,
        "payload_rows": len(payloads),
        "unique_prints": shape["unique_prints"],
        "duplicate_payloads": shape["duplicate_payloads"],
        "validated_prints": validated_prints,
        "excluded_or_duplicate_payloads": len(payloads) - validated_prints,
        "input_sha256": input_sha256,
        "size_scale": options.size_scale,
        "repeat_warm_runs": options.repeat,
        "machine": metadata(),
        "python": {
            "cold": python_cold,
            "warm": transpose_stage_samples(python_warm),
            "events_per_s_median": len(payloads) / transpose_stage_samples(python_warm)["total"]["median"],
            "peak_rss_mib_after_python": python_peak_rss,
        },
        "native_candidate": {
            "cold": native_cold,
            "warm": transpose_stage_samples(native_warm),
            "events_per_s_median": len(payloads) / transpose_stage_samples(native_warm)["total"]["median"],
            "peak_rss_mib_after_native": native_peak_rss,
        },
        "limitations": [
            "synthetic input unless --sqlite is supplied; no licensed private tape is bundled",
            "the native candidate keeps parsing, validation, IDs, issues and persistence in Python",
            "frame construction, signal math, risk and storage I/O are outside this replay comparison",
            "peak RSS is a process high-water mark after both implementations, not an allocation delta",
        ],
    }
    py_total = result["python"]["warm"]["total"]["median"]
    native_total = result["native_candidate"]["warm"]["total"]["median"]
    result["comparison"] = {
        "median_total_speedup": py_total / native_total,
        "median_time_reduction": 1 - native_total / py_total,
        "signed_parity": "exact for buyer/seller integer tick totals and print counts",
    }

    print("shadow replay end-to-end benchmark — forensic validation stays in Python")
    print(
        f"input: {len(payloads)} payload rows, {(end_ms - start_ms) // HOUR} hourly buckets, "
        f"sha256 {input_sha256[:16]}"
    )
    machine = result["machine"]
    native_hash = machine["native_sha256"] or "unavailable"
    print(
        f"machine: {machine['machine']}, {machine['cpu_model']}, {machine['logical_cpus']} CPUs, "
        f"frequency {machine['frequency']['state']}, native sha256 {native_hash[:16]}"
    )
    print("signed parity: exact buyer/seller tick totals and print counts")
    print()
    print(f"{'implementation':<18}{'median ms':>11}{'p95 ms':>9}{'p99 ms':>9}{'events/s':>12}{'total cut':>11}")
    for key, label in (("python", "python replay"), ("native_candidate", "native candidate")):
        warm = result[key]["warm"]["total"]
        speed = result[key]["events_per_s_median"]
        reduction = result["comparison"]["median_time_reduction"] if key == "native_candidate" else 0.0
        cut = f"{reduction:.1%}" if key == "native_candidate" else "-"
        print(
            f"{label:<18}{warm['median'] * 1e3:>11.2f}{warm['p95'] * 1e3:>9.2f}"
            f"{warm['p99'] * 1e3:>9.2f}{speed:>12,.0f}{cut:>11}"
        )
    print()
    for key, label in (("python", "python"), ("native_candidate", "native candidate")):
        print(label + " stages, median ms:")
        for name, stats in sorted(result[key]["warm"].items()):
            if name != "total":
                print(f"  {name:<24}{stats['median'] * 1e3:>9.2f}")
    print()
    print("The native number is a best-case candidate: it excludes forensic bar formatting,")
    print("frame construction, signals, risk and persistence. A sub-20% reduction here cannot")
    print("justify a production port; a larger reduction still requires private-tape evidence.")
    if options.json_out is not None:
        options.json_out.parent.mkdir(parents=True, exist_ok=True)
        temp = options.json_out.with_name(options.json_out.name + ".tmp")
        temp.write_text(json.dumps(result, sort_keys=True, indent=2) + "\n")
        temp.replace(options.json_out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
