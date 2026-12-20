"""The first-seen news event study's read-only, anti-lookahead contract."""

import datetime as dt
import importlib.util
import json
import sqlite3
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "evaluate_news_events.py"
SPEC = importlib.util.spec_from_file_location("evaluate_news_events", SCRIPT)
study = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(study)

CANDLES_DDL = """
CREATE TABLE candles (
    symbol TEXT NOT NULL,
    timeframe TEXT NOT NULL,
    venue TEXT NOT NULL,
    instrument_type TEXT NOT NULL,
    open_time TEXT NOT NULL,
    open REAL NOT NULL,
    high REAL NOT NULL,
    low REAL NOT NULL,
    close REAL NOT NULL,
    volume REAL NOT NULL
)
"""
EVENTS_DDL = """
CREATE TABLE events (
    id INTEGER PRIMARY KEY,
    hash TEXT NOT NULL UNIQUE,
    symbol TEXT NOT NULL,
    kind TEXT NOT NULL,
    impact TEXT NOT NULL,
    title TEXT NOT NULL,
    summary TEXT NOT NULL,
    created_at TEXT NOT NULL
)
"""


def _stamp(hour: int) -> str:
    value = dt.datetime(2024, 1, 1, tzinfo=dt.UTC) + dt.timedelta(hours=hour)
    return value.strftime("%Y-%m-%d %H:%M:%S.%f")


def _row(symbol: str, venue: str, hour: int, close: float) -> tuple:
    return (symbol, "1h", venue, "perp", _stamp(hour), close, close, close, close, 1.0)


def _candles(tmp_path: Path, rows: list[tuple], name: str = "research.db") -> Path:
    path = tmp_path / name
    with sqlite3.connect(path) as conn:
        conn.execute(CANDLES_DDL)
        conn.executemany("INSERT INTO candles VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
    return path


def _events(tmp_path: Path, rows: list[tuple], name: str = "scaledown_ops.db") -> Path:
    path = tmp_path / name
    with sqlite3.connect(path) as conn:
        conn.execute(EVENTS_DDL)
        conn.executemany("INSERT INTO events VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows)
    return path


def _event(index: int, symbol: str, created_at: str) -> tuple:
    return (index, f"hash-{index}", symbol, "other", "medium", "title", "summary", created_at)


def test_returns_use_the_first_strictly_subsequent_closed_candles(tmp_path):
    candles = _candles(
        tmp_path,
        [
            _row("BTCUSDT", "binance-usdm", 0, 50),
            _row("BTCUSDT", "binance-usdm", 1, 100),
            _row("BTCUSDT", "binance-usdm", 2, 101),
            _row("BTCUSDT", "binance-usdm", 5, 104),
            _row("BTCUSDT", "binance-usdm", 13, 112),
            _row("BTCUSDT", "binance-usdm", 25, 124),
        ],
    )
    events = _events(tmp_path, [_event(1, "BTCUSDT", "2024-01-01T00:30:00+00:00")])

    report = study.evaluate(events, candles, venue="binance-usdm")

    assert report["coverage"]["events_with_entry"] == 1
    assert report["returns"]["all"]["1"]["mean"] == pytest.approx(0.01)
    assert report["returns"]["all"]["4"]["mean"] == pytest.approx(0.04)
    assert report["returns"]["all"]["12"]["mean"] == pytest.approx(0.12)
    assert report["returns"]["all"]["24"]["mean"] == pytest.approx(0.24)
    assert report["status"] == "descriptive_only"


def test_stored_forming_candle_is_not_a_forward_return(tmp_path):
    candles = _candles(tmp_path, [_row("BTCUSDT", "binance-usdm", i, 100 * i) for i in (1, 2)])
    events = _events(tmp_path, [_event(1, "BTCUSDT", "2024-01-01T00:30:00Z")])
    close = dt.datetime(2024, 1, 1, 3, tzinfo=dt.UTC)
    before = study.evaluate(events, candles, as_of=close - dt.timedelta(seconds=1))
    assert before["status"] == "no_horizon_coverage"
    assert study.evaluate(events, candles, as_of=close)["returns"]["all"]["1"]["mean"] == 1


def test_a_bar_opening_at_the_event_time_is_not_used(tmp_path):
    candles = _candles(
        tmp_path,
        [
            _row("BTCUSDT", "binance-usdm", 0, 90),
            _row("BTCUSDT", "binance-usdm", 1, 100),
            _row("BTCUSDT", "binance-usdm", 2, 200),
            _row("BTCUSDT", "binance-usdm", 3, 220),
        ],
    )
    events = _events(tmp_path, [_event(1, "BTCUSDT", "2024-01-01T01:00:00+00:00")])

    report = study.evaluate(events, candles, venue="binance-usdm")

    # Entry is 02:00 (close 200), not 01:00 (close 100); the 1h exit is 03:00.
    assert report["returns"]["all"]["1"]["mean"] == pytest.approx(0.10)


def test_missing_forward_bars_are_counted_not_filled(tmp_path):
    candles = _candles(
        tmp_path,
        [
            _row("BTCUSDT", "binance-usdm", 1, 100),
            _row("BTCUSDT", "binance-usdm", 2, 101),
            _row("BTCUSDT", "binance-usdm", 5, 104),
        ],
    )
    events = _events(tmp_path, [_event(1, "BTCUSDT", "2024-01-01T00:30:00+00:00")])

    report = study.evaluate(events, candles, venue="binance-usdm")

    assert report["coverage"]["horizons"]["1"]["measured"] == 1
    assert report["coverage"]["horizons"]["4"]["measured"] == 1
    assert report["coverage"]["horizons"]["12"]["measured"] == 0
    assert report["coverage"]["horizons"]["12"]["missing"] == 1
    assert report["coverage"]["horizons"]["24"]["measured"] == 0
    assert report["returns"]["all"]["12"]["n"] == 0


def test_an_event_after_the_tape_has_no_entry_and_no_returns(tmp_path):
    candles = _candles(
        tmp_path,
        [
            _row("BTCUSDT", "binance-usdm", 1, 100),
            _row("BTCUSDT", "binance-usdm", 2, 101),
        ],
    )
    events = _events(tmp_path, [_event(1, "BTCUSDT", "2024-01-01T06:00:00+00:00")])

    report = study.evaluate(events, candles, venue="binance-usdm")

    assert report["coverage"]["events_with_entry"] == 0
    assert report["coverage"]["events_no_entry"] == 1
    assert report["overlap"]["assessed"] is False
    assert report["status"] == "no_forward_coverage"
    assert report["benchmark"]["status"].startswith("not computed")


def test_an_entry_without_any_exit_is_no_horizon_coverage(tmp_path):
    candles = _candles(tmp_path, [_row("BTCUSDT", "binance-usdm", 2, 100)])
    events = _events(tmp_path, [_event(1, "BTCUSDT", "2024-01-01T01:30:00+00:00")])

    report = study.evaluate(events, candles, venue="binance-usdm")

    assert report["coverage"]["events_with_entry"] == 1
    assert report["coverage"]["events_with_any_horizon"] == 0
    assert report["status"] == "no_horizon_coverage"
    assert report["benchmark"]["status"].startswith("not computed")


def test_only_the_selected_venue_is_used(tmp_path):
    candles = _candles(
        tmp_path,
        [
            _row("BTCUSDT", "binance", 1, 100),
            _row("BTCUSDT", "binance", 2, 200),
            _row("BTCUSDT", "binance", 3, 300),
            _row("BTCUSDT", "binance-usdm", 1, 1000),
            _row("BTCUSDT", "binance-usdm", 2, 1010),
            _row("BTCUSDT", "binance-usdm", 3, 1020),
            _row("ETHUSDT", "binance", 1, 50),
            _row("ETHUSDT", "binance", 2, 60),
        ],
    )
    events = _events(
        tmp_path,
        [
            _event(1, "BTCUSDT", "2024-01-01T00:30:00+00:00"),
            _event(2, "ETHUSDT", "2024-01-01T00:30:00+00:00"),
            _event(3, "", "2024-01-01T00:30:00+00:00"),
        ],
    )

    report = study.evaluate(events, candles, venue="binance-usdm")

    assert report["returns"]["all"]["1"]["mean"] == pytest.approx(0.01)
    assert report["coverage"]["events_on_tape"] == 1
    assert report["coverage"]["events_unmapped_no_tape"] == 1
    assert report["coverage"]["events_without_symbol"] == 1


def test_overlapping_windows_are_reported_and_deoverlapped(tmp_path):
    candles = _candles(
        tmp_path,
        [_row("BTCUSDT", "binance-usdm", hour, 100 + hour) for hour in range(30)],
    )
    events = _events(
        tmp_path,
        [
            _event(1, "BTCUSDT", "2024-01-01T00:10:00+00:00"),
            _event(2, "BTCUSDT", "2024-01-01T00:20:00+00:00"),
            _event(3, "BTCUSDT", "2024-01-01T00:10:00+00:00"),
            _event(4, "BTCUSDT", "2024-01-02T02:00:00+00:00"),
        ],
    )

    report = study.evaluate(events, candles, venue="binance-usdm")

    assert report["overlap"]["assessed"] is True
    assert report["overlap"]["measured_events"] == 4
    assert report["overlap"]["clusters"] == 2
    assert report["overlap"]["overlapping_events"] == 2
    assert report["overlap"]["max_cluster_size"] == 3
    assert report["overlap"]["same_first_seen_groups"] == 1
    assert report["overlap"]["max_events_at_one_first_seen"] == 2
    assert report["returns"]["all"]["1"]["n"] == 4
    assert report["returns"]["non_overlapping"]["1"]["n"] == 2


def test_benchmark_is_same_tape_and_states_its_limits(tmp_path):
    candles = _candles(
        tmp_path,
        [_row("BTCUSDT", "binance-usdm", hour, 100 + hour) for hour in range(30)],
    )
    events = _events(tmp_path, [_event(1, "BTCUSDT", "2024-01-01T00:30:00+00:00")])

    report = study.evaluate(events, candles, venue="binance-usdm")

    benchmark = report["benchmark"]
    assert benchmark["status"] == "computed"
    assert benchmark["horizons"]["1"]["n"] > 0
    assert "unconditional" in benchmark["kind"]
    assert benchmark["limitations"]
    assert report["comparison"]["1"]["difference"] == pytest.approx(
        report["returns"]["all"]["1"]["mean"] - benchmark["horizons"]["1"]["mean"]
    )
    assert report["promotion"] == "none"
    assert "not alpha" in report["disclaimer"]
    assert report["limitations"]


def test_invalid_first_seen_rows_are_skipped_and_reported(tmp_path):
    candles = _candles(tmp_path, [_row("BTCUSDT", "binance-usdm", hour, 100) for hour in range(4)])
    events = _events(
        tmp_path,
        [
            _event(1, "BTCUSDT", "not-a-timestamp"),
            _event(2, "BTCUSDT", "2024-01-01T00:30:00+00:00"),
        ],
    )

    report = study.evaluate(events, candles, venue="binance-usdm")

    assert report["coverage"]["events_read"] == 2
    assert report["coverage"]["events_invalid_timestamp"] == 1
    assert report["coverage"]["events_valid_timestamp"] == 1
    assert report["coverage"]["events_with_entry"] == 1


def test_no_events_is_a_clean_report_not_a_write(tmp_path):
    candles = _candles(tmp_path, [_row("BTCUSDT", "binance-usdm", 1, 100)])
    events = _events(tmp_path, [])

    report = study.evaluate(events, candles, venue="binance-usdm")

    assert report["status"] == "no_events"
    assert report["coverage"]["events_read"] == 0
    assert report["benchmark"]["status"].startswith("not computed")


def test_an_event_first_seen_after_the_cutoff_keeps_its_own_counter(tmp_path):
    """A row collected after `as_of` is out of scope, not invisible: it is
    counted where it went, so the coverage still adds up to the rows read."""
    candles = _candles(
        tmp_path,
        [_row("BTCUSDT", "binance-usdm", hour, 100 + hour) for hour in range(6)],
    )
    events = _events(
        tmp_path,
        [
            _event(1, "BTCUSDT", "2024-01-01T00:30:00+00:00"),
            _event(2, "BTCUSDT", "2024-01-01T09:30:00+00:00"),
        ],
    )

    report = study.evaluate(
        events,
        candles,
        venue="binance-usdm",
        as_of=dt.datetime(2024, 1, 1, 3, tzinfo=dt.UTC),
    )

    coverage = report["coverage"]
    assert coverage["events_read"] == 2
    assert coverage["events_after_as_of"] == 1
    assert (
        coverage["events_valid_timestamp"] + coverage["events_invalid_timestamp"]
        == coverage["events_read"]
    ), "every row read is valid or invalid, and nothing vanishes"
    # The study itself is unchanged by the drop: one event was in scope.
    assert coverage["events_with_symbol"] + coverage["events_without_symbol"] == 1
    assert coverage["events_with_entry"] == 1
    assert report["returns"]["all"]["1"]["n"] == 1


def test_a_cutoff_before_every_event_is_not_reported_as_invalid_events(tmp_path):
    """All rows collected after `as_of` is a different answer from rows whose
    timestamp could not be read, and the status says which."""
    candles = _candles(
        tmp_path, [_row("BTCUSDT", "binance-usdm", hour, 100) for hour in range(4)]
    )
    events = _events(tmp_path, [_event(1, "BTCUSDT", "2024-01-01T00:30:00+00:00")])

    report = study.evaluate(
        events, candles, venue="binance-usdm", as_of=dt.datetime(2024, 1, 1, tzinfo=dt.UTC)
    )

    coverage = report["coverage"]
    assert coverage["events_read"] == 1
    assert coverage["events_valid_timestamp"] == 1
    assert coverage["events_invalid_timestamp"] == 0
    assert coverage["events_after_as_of"] == 1
    assert coverage["events_with_entry"] == 0
    assert report["status"] == "no_events_before_as_of"


def test_study_is_read_only_and_never_creates_a_missing_database(tmp_path):
    candles = _candles(tmp_path, [_row("BTCUSDT", "binance-usdm", hour, 100) for hour in range(4)])
    events = _events(tmp_path, [_event(1, "BTCUSDT", "2024-01-01T00:30:00+00:00")])
    before = {path.name: path.read_bytes() for path in (events, candles)}

    study.evaluate(events, candles, venue="binance-usdm")

    assert {path.name: path.read_bytes() for path in (events, candles)} == before
    missing = tmp_path / "missing.db"
    with pytest.raises(FileNotFoundError):
        study.evaluate(events, missing, venue="binance-usdm")
    assert not missing.exists()
    with pytest.raises(FileNotFoundError):
        study.evaluate(missing, candles, venue="binance-usdm")
    assert not missing.exists()


def test_a_first_seen_without_an_offset_is_refused_not_assumed_utc(tmp_path):
    candles = _candles(
        tmp_path, [_row("BTCUSDT", "binance-usdm", hour, 100) for hour in range(4)]
    )
    # No offset: the wall clock could be any zone, so it is not placed on the tape.
    events = _events(tmp_path, [_event(1, "BTCUSDT", "2024-01-01T00:30:00")])

    report = study.evaluate(events, candles, venue="binance-usdm")

    assert report["coverage"]["events_invalid_timestamp"] == 1
    assert report["coverage"]["events_with_entry"] == 0


def test_a_horizon_with_no_entries_has_no_coverage_ratio_not_a_zero(tmp_path):
    candles = _candles(
        tmp_path,
        [
            _row("BTCUSDT", "binance-usdm", 1, 100),
            _row("BTCUSDT", "binance-usdm", 2, 101),
        ],
    )
    # After the tape, so there is no entry to take a ratio over.
    events = _events(tmp_path, [_event(1, "BTCUSDT", "2024-01-01T06:00:00+00:00")])

    report = study.evaluate(events, candles, venue="binance-usdm")

    for hours in study.HORIZONS:
        assert report["coverage"]["horizons"][str(hours)]["measured"] == 0
        assert report["coverage"]["horizons"][str(hours)]["coverage_of_entries"] is None, (
            "nothing to cover is unknown, not 0% covered"
        )


def test_a_horizon_with_entries_reports_its_coverage_ratio(tmp_path):
    candles = _candles(
        tmp_path,
        [
            _row("BTCUSDT", "binance-usdm", 1, 100),
            _row("BTCUSDT", "binance-usdm", 2, 101),
            _row("BTCUSDT", "binance-usdm", 5, 104),
        ],
    )
    events = _events(tmp_path, [_event(1, "BTCUSDT", "2024-01-01T00:30:00+00:00")])

    report = study.evaluate(events, candles, venue="binance-usdm")

    assert report["coverage"]["horizons"]["1"]["coverage_of_entries"] == 1.0
    assert report["coverage"]["horizons"]["12"]["coverage_of_entries"] == 0.0


def test_costs_are_a_stated_assumption_and_no_return_is_charged(tmp_path):
    candles = _candles(
        tmp_path,
        [_row("BTCUSDT", "binance-usdm", hour, 100 + hour) for hour in range(30)],
    )
    events = _events(tmp_path, [_event(1, "BTCUSDT", "2024-01-01T00:30:00+00:00")])

    report = study.evaluate(events, candles, venue="binance-usdm")

    costs = report["costs"]
    assert costs["charged"] is False, "the returns stay gross; the cost is a hurdle"
    assert costs["round_trip_fraction"] == study.COST_ROUND_TRIP > 0
    assert "assumption" in costs["source"] and "not read" in costs["source"], (
        "provenance: an assumed fee is labelled as assumed"
    )
    assert "gross" in costs["note"]
    assert any("cost" in line for line in report["limitations"])


def test_a_database_without_an_events_table_is_an_error(tmp_path):
    candles = _candles(tmp_path, [_row("BTCUSDT", "binance-usdm", 1, 100)])
    empty = tmp_path / "empty.db"
    with sqlite3.connect(empty):
        pass

    with pytest.raises(ValueError, match="events table"):
        study.evaluate(empty, candles, venue="binance-usdm")


def test_cli_prints_json_with_no_promotion(tmp_path, capsys):
    candles = _candles(
        tmp_path,
        [_row("BTCUSDT", "binance-usdm", hour, 100 + hour) for hour in range(4)],
    )
    events = _events(tmp_path, [_event(1, "BTCUSDT", "2024-01-01T00:30:00+00:00")])

    code = study.main(
        [
            "--events-db",
            str(events),
            "--research-db",
            str(candles),
            "--venue",
            "binance-usdm",
        ]
    )

    assert code == 0
    report = json.loads(capsys.readouterr().out)
    assert report["promotion"] == "none"
    assert report["status"] == "descriptive_only"
