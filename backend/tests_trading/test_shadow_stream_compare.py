import importlib.util
import json
import sqlite3
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "compare_shadow_streams.py"
spec = importlib.util.spec_from_file_location("shadow_stream_compare_test", SCRIPT)
compare_mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(compare_mod)

HOUR = compare_mod.HOUR
START = 480000 * HOUR
SYMBOL = "xyz:GOLD"


def make_shadow(path, trades):
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE events(id INTEGER PRIMARY KEY, symbol TEXT, channel TEXT,"
        " event_ms INTEGER, received_ms INTEGER, payload TEXT)"
    )
    for i, trade in enumerate(trades):
        conn.execute(
            "INSERT INTO events(symbol,channel,event_ms,received_ms,payload) VALUES (?,?,?,?,?)",
            (SYMBOL, "trades", trade["time"], trade["time"], json.dumps(trade)),
        )
    conn.commit()
    conn.close()


def make_research(path, events):
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE orderflow_events(id INTEGER PRIMARY KEY, symbol TEXT, venue TEXT,"
        " instrument_type TEXT, ts_event INTEGER, event_type TEXT, price REAL, size REAL,"
        " side TEXT, event_key TEXT, source TEXT, created_at TEXT)"
    )
    for event in events:
        conn.execute(
            "INSERT INTO orderflow_events(symbol,ts_event,event_type,size,side,event_key,source)"
            " VALUES (?,?,?,?,?,?,?)",
            (SYMBOL, event["ts_event"], "trade", event["size"], event["side"], event["event_key"],
             event.get("source", "hyperliquid_ws:trades")),
        )
    conn.commit()
    conn.close()


def trade(tid, ms_offset=1, side="B", sz="1.5"):
    return {"coin": SYMBOL, "time": START + ms_offset, "tid": tid, "px": "100", "sz": sz, "side": side}


def event(tid, ns_offset=1_000_000, side="buyer", size=1.5):
    ts_event = START * 1_000_000 + ns_offset
    # Matches the collector: event_key is "<ts_ms in ns>:<tid>".
    return {"ts_event": ts_event, "side": side, "size": size, "event_key": f"{ts_event}:{tid}"}


def test_matching_streams_report_match(tmp_path):
    shadow = tmp_path / "shadow.sqlite"
    research = tmp_path / "research.db"
    trades = [trade(1), trade(2, ms_offset=2, side="A", sz="0.5")]
    make_shadow(shadow, trades)
    make_research(research, [event(1), event(2, ns_offset=2_000_000, side="seller", size=0.5)])
    hours_s = compare_mod.shadow_hours(shadow, SYMBOL, START, START + HOUR)
    hours_r = compare_mod.research_hours(research, SYMBOL, START, START + HOUR)
    rows = compare_mod.compare(hours_s, hours_r, START, START + HOUR)
    assert rows[0]["verdict"] == "match"
    assert rows[0]["shadow"]["count"] == 2
    assert rows[0]["shadow"]["sell"] - rows[0]["shadow"]["buy"] != 0


def test_dropped_print_is_a_count_mismatch_not_zero(tmp_path):
    shadow = tmp_path / "shadow.sqlite"
    research = tmp_path / "research.db"
    make_shadow(shadow, [trade(1), trade(2, ms_offset=2)])
    make_research(research, [event(1)])
    rows = compare_mod.compare(
        compare_mod.shadow_hours(shadow, SYMBOL, START, START + HOUR),
        compare_mod.research_hours(research, SYMBOL, START, START + HOUR),
        START, START + HOUR,
    )
    assert rows[0]["verdict"] == "id_mismatch"
    assert rows[0]["only_shadow"] == [(START + 2, 2)]


def test_absent_stream_and_empty_window_are_distinguished(tmp_path):
    shadow = tmp_path / "shadow.sqlite"
    research = tmp_path / "research.db"
    make_shadow(shadow, [])
    make_research(research, [event(1)])
    rows = compare_mod.compare(
        compare_mod.shadow_hours(shadow, SYMBOL, START, START + 2 * HOUR),
        compare_mod.research_hours(research, SYMBOL, START, START + 2 * HOUR),
        START, START + 2 * HOUR,
    )
    assert rows[0]["verdict"] == "one_stream_absent"
    assert rows[1]["verdict"] == "both_absent"


def test_duplicate_payloads_count_once(tmp_path):
    shadow = tmp_path / "shadow.sqlite"
    research = tmp_path / "research.db"
    make_shadow(shadow, [trade(1), trade(1)])
    make_research(research, [event(1), event(1)])
    rows = compare_mod.compare(
        compare_mod.shadow_hours(shadow, SYMBOL, START, START + HOUR),
        compare_mod.research_hours(research, SYMBOL, START, START + HOUR),
        START, START + HOUR,
    )
    assert rows[0]["verdict"] == "match"
    assert rows[0]["shadow"]["count"] == 1


def test_cli_exit_code_and_readonly(tmp_path):
    shadow = tmp_path / "shadow.sqlite"
    research = tmp_path / "research.db"
    make_shadow(shadow, [trade(1), trade(2, ms_offset=2)])
    make_research(research, [event(1)])
    before_s, before_r = shadow.read_bytes(), research.read_bytes()
    rc = compare_mod.main([
        "--shadow", str(shadow), "--research", str(research), "--symbol", SYMBOL,
        "--start-ms", str(START), "--end-ms", str(START + HOUR),
    ])
    assert rc == 1
    assert shadow.read_bytes() == before_s and research.read_bytes() == before_r
    match_research = tmp_path / "research2.db"
    make_research(match_research, [event(1), event(2, ns_offset=2_000_000)])
    assert compare_mod.main([
        "--shadow", str(shadow), "--research", str(match_research), "--symbol", SYMBOL,
        "--start-ms", str(START), "--end-ms", str(START + HOUR),
    ]) == 0


def test_cli_rejects_unaligned_window(tmp_path):
    with pytest.raises(SystemExit):
        compare_mod.main([
            "--shadow", str(tmp_path / "a"), "--research", str(tmp_path / "b"),
            "--symbol", SYMBOL, "--start-ms", str(START + 1), "--end-ms", str(START + HOUR),
        ])


def test_equal_count_and_volume_with_disjoint_ids_is_not_a_match(tmp_path):
    """Aggregate agreement must never hide that the streams saw different prints."""
    shadow = tmp_path / "shadow.sqlite"
    research = tmp_path / "research.db"
    make_shadow(shadow, [trade(1), trade(2, ms_offset=2, side="A", sz="0.5")])
    # Same count, same aggregate buy/sell volume — but completely different ids.
    make_research(research, [event(91), event(92, ns_offset=2_000_000, side="seller", size=0.5)])
    rows = compare_mod.compare(
        compare_mod.shadow_hours(shadow, SYMBOL, START, START + HOUR),
        compare_mod.research_hours(research, SYMBOL, START, START + HOUR),
        START, START + HOUR,
    )
    assert rows[0]["verdict"] == "id_mismatch"
    assert rows[0]["only_shadow"] and rows[0]["only_research"]


def test_same_ids_with_flipped_side_is_a_fact_mismatch(tmp_path):
    shadow = tmp_path / "shadow.sqlite"
    research = tmp_path / "research.db"
    make_shadow(shadow, [trade(1)])
    make_research(research, [event(1, side="seller", size=1.5)])
    rows = compare_mod.compare(
        compare_mod.shadow_hours(shadow, SYMBOL, START, START + HOUR),
        compare_mod.research_hours(research, SYMBOL, START, START + HOUR),
        START, START + HOUR,
    )
    assert rows[0]["verdict"] == "fact_mismatch"
    assert rows[0]["conflicting"] == [(START + 1, 1)]


def test_desk_source_rows_never_mask_a_collector_gap(tmp_path):
    """Rows written by the live desk (hyperliquid_live:trades) are not the standalone collector."""
    shadow = tmp_path / "shadow.sqlite"
    research = tmp_path / "research.db"
    make_shadow(shadow, [trade(1)])
    desk_row = event(1)
    desk_row["source"] = "hyperliquid_live:trades"
    make_research(research, [desk_row])
    rows = compare_mod.compare(
        compare_mod.shadow_hours(shadow, SYMBOL, START, START + HOUR),
        compare_mod.research_hours(research, SYMBOL, START, START + HOUR),
        START, START + HOUR,
    )
    assert rows[0]["verdict"] == "one_stream_absent"


def test_conflicting_shadow_duplicates_are_never_a_match(tmp_path):
    shadow = tmp_path / "shadow.sqlite"
    research = tmp_path / "research.db"
    # Same (timestamp, tid) arrives twice with contradictory sides in the capture.
    make_shadow(shadow, [trade(1), trade(1, side="A")])
    make_research(research, [event(1)])
    rows = compare_mod.compare(
        compare_mod.shadow_hours(shadow, SYMBOL, START, START + HOUR),
        compare_mod.research_hours(research, SYMBOL, START, START + HOUR),
        START, START + HOUR,
    )
    assert rows[0]["verdict"] == "conflicting_duplicates"
    assert rows[0]["conflicting"] == [(START + 1, 1)]


def test_identical_shadow_duplicates_still_dedupe(tmp_path):
    shadow = tmp_path / "shadow.sqlite"
    research = tmp_path / "research.db"
    make_shadow(shadow, [trade(1), trade(1)])
    make_research(research, [event(1)])
    rows = compare_mod.compare(
        compare_mod.shadow_hours(shadow, SYMBOL, START, START + HOUR),
        compare_mod.research_hours(research, SYMBOL, START, START + HOUR),
        START, START + HOUR,
    )
    assert rows[0]["verdict"] == "match"
