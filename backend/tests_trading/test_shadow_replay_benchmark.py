"""Contract tests for the end-to-end shadow replay benchmark harness."""

import importlib.util
import json
import sqlite3
from decimal import Decimal
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "benchmark_shadow_replay.py"
SPEC = importlib.util.spec_from_file_location("benchmark_shadow_replay", SCRIPT)
bench = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(bench)


def test_synthetic_payloads_are_deterministic_and_in_window():
    first, shape = bench.synthetic_payloads(events=200, hours=2, seed=7, size_scale=1_000)
    second, _ = bench.synthetic_payloads(events=200, hours=2, seed=7, size_scale=1_000)
    assert first == second
    assert len(first) == 204  # two percent exact retry payloads
    assert shape["start_ms"] == bench.START_MS
    assert shape["end_ms"] == bench.START_MS + 2 * bench.HOUR
    times = [json.loads(payload)["time"] for payload in first]
    assert min(times) >= shape["start_ms"]
    assert max(times) < shape["end_ms"]
    assert len({json.loads(payload)["tid"] for payload in first}) == 200


def test_synthetic_payloads_follow_the_requested_market():
    payloads, _shape = bench.synthetic_payloads(
        events=20, hours=1, seed=3, size_scale=1_000, symbol="xyz:SILVER"
    )
    assert {json.loads(payload)["coin"] for payload in payloads} == {"xyz:SILVER"}


def test_small_profile_has_exact_signed_parity():
    if not hasattr(bench, "native_replay_profile"):
        pytest.fail("benchmark harness missing native profile")
    try:
        import hedgefund_native  # noqa: F401
    except ModuleNotFoundError:
        pytest.skip("hedgefund_native is not installed")
    payloads, shape = bench.synthetic_payloads(events=200, hours=2, seed=11, size_scale=1_000)
    _stages, bars = bench.python_replay_profile(payloads, bench.SYMBOL, shape["start_ms"], shape["end_ms"])
    _native_stages, native = bench.native_replay_profile(
        payloads, bench.SYMBOL, shape["start_ms"], shape["end_ms"], 1_000
    )
    bench.assert_signed_parity(bars, native, 1_000)


def test_fractional_size_is_not_truncated_into_the_native_kernel():
    bucket = {bench.START_MS: ({(bench.START_MS + 1, 1): (Decimal("10"), Decimal("0.0015"), "B")}, set())}
    with pytest.raises(ValueError, match="exact multiple"):
        bench.indexed_tick_arrays(bucket, 1_000)


def test_cli_writes_machine_keyed_json(tmp_path):
    try:
        import hedgefund_native  # noqa: F401
    except ModuleNotFoundError:
        pytest.skip("hedgefund_native is not installed")
    output = tmp_path / "bench.json"
    assert bench.main(["--events", "200", "--hours", "2", "--repeat", "2", "--json-out", str(output)]) == 0
    result = json.loads(output.read_text())
    assert result["schema"] == 1
    assert result["validated_prints"] == 200
    assert result["excluded_or_duplicate_payloads"] == 4
    assert result["machine"]["machine"]
    assert result["comparison"]["median_time_reduction"] < 1
    assert "validate_deduplicate" in result["python"]["warm"]


def test_json_output_cannot_overwrite_the_input_tape(tmp_path):
    path = tmp_path / "shadow.sqlite"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE events(id INTEGER PRIMARY KEY, symbol TEXT, channel TEXT, event_ms INTEGER, payload TEXT)")
    conn.commit()
    conn.close()
    before = path.read_bytes()
    with pytest.raises(SystemExit):
        bench.main([
            "--sqlite", str(path), "--start-ms", str(bench.START_MS), "--end-ms", str(bench.START_MS + bench.HOUR),
            "--json-out", str(path),
        ])
    assert path.read_bytes() == before


def test_sqlite_payload_reader_is_read_only_and_ordered(tmp_path):
    path = tmp_path / "shadow.sqlite"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE events(id INTEGER PRIMARY KEY, symbol TEXT, channel TEXT, event_ms INTEGER, payload TEXT)")
    conn.executemany(
        "INSERT INTO events(symbol,channel,event_ms,payload) VALUES (?,?,?,?)",
        [
            (bench.SYMBOL, "trades", bench.START_MS + 20, '{"tid":2}'),
            (bench.SYMBOL, "trades", bench.START_MS + 10, '{"tid":1}'),
            (bench.SYMBOL, "bbo", bench.START_MS + 15, '{"quote":1}'),
        ],
    )
    conn.commit()
    conn.close()
    before = path.read_bytes()
    payloads, shape = bench.sqlite_payloads(path, bench.SYMBOL, bench.START_MS, bench.START_MS + bench.HOUR)
    assert payloads == ['{"tid":1}', '{"tid":2}']
    assert shape["start_ms"] == bench.START_MS
    assert path.read_bytes() == before
