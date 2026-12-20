"""The orderflow_events retention script's fail-closed contract.

Wave 4 ops needs raw tick evidence gone from a saturated SD card, and the only
safe way to get it is to prove the hour is already preserved elsewhere. These
tests pin that boundary: dry-run touches no byte, a certified old hour is
pruned, and every other combination — NULL `signed_volume`, a missing bar, a
bar for another venue, a recent hour, a sub-floor window — keeps its events,
because `repair-orderflow-signed` would need them.
"""

import calendar
import datetime as dt
import importlib.util
import json
import sqlite3
from pathlib import Path

import pytest

from trading.models import init_schema, make_engine, make_session_factory
from trading.storage import upsert_orderflow_bars, upsert_orderflow_events

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "prune_orderflow_events.py"
SPEC = importlib.util.spec_from_file_location("prune_orderflow_events", SCRIPT)
prune_mod = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(prune_mod)

SYMBOL = "xyz:GOLD"
VENUE = "hyperliquid"
NOW = dt.datetime(2026, 3, 1, 12, 30, tzinfo=dt.UTC)


def ns_of(value: dt.datetime) -> int:
    """Epoch nanoseconds, computed independently of the module under test."""
    return calendar.timegm(value.utctimetuple()) * 1_000_000_000 + value.microsecond * 1_000


def whole_hour(offset: dt.timedelta) -> dt.datetime:
    return (NOW - offset).replace(minute=0, second=0, microsecond=0)


def make_store(tmp_path, hours, *, trades=2):
    """A throwaway research store holding exactly the hours asked for.

    `hours` entries are (opened, signed_volume, has_bar); every hour gets
    `trades` raw events at that hour's start.
    """
    engine = make_engine(f"sqlite:///{tmp_path}/research.db")
    init_schema(engine)
    session = make_session_factory(engine)()
    for opened, signed_volume, has_bar in hours:
        if has_bar:
            upsert_orderflow_bars(
                session,
                SYMBOL,
                "1h",
                [{"open_time": opened, "volume": 10.0, "trade_count": trades, "signed_volume": signed_volume}],
                venue=VENUE,
                instrument_type="perp",
            )
        open_ns = ns_of(opened)
        upsert_orderflow_events(
            session,
            SYMBOL,
            [
                {
                    "ts_event": open_ns + i * 1_000_000,
                    "price": 100.0,
                    "size": 1.5,
                    "side": "buyer",
                    "event_key": f"{open_ns}:{i}",
                }
                for i in range(trades)
            ],
            venue=VENUE,
            instrument_type="perp",
        )
    session.close()
    engine.dispose()
    return tmp_path / "research.db"


def event_rows(db: Path) -> int:
    conn = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True, isolation_level=None)
    try:
        return conn.execute("SELECT count(*) FROM orderflow_events").fetchone()[0]
    finally:
        conn.close()


OLD = dt.timedelta(days=90)
RECENT = dt.timedelta(days=1)


def test_dry_run_reports_eligibility_without_touching_the_store(tmp_path):
    db = make_store(tmp_path, [(whole_hour(OLD), 1.5, True), (whole_hour(RECENT), 1.5, True)])
    before = db.read_bytes()
    report = prune_mod.prune(db, keep_days=60, now=NOW)
    assert db.read_bytes() == before
    assert event_rows(db) == 4
    assert report["dry_run"] is True
    assert report["eligible_rows"] == 2
    assert report["kept_recent_rows"] == 2
    assert report["protected_null_or_missing_bar_rows"] == 0
    assert report["cutoff_utc"] == "2025-12-31T12:30:00Z"
    assert "deleted_rows" not in report


def test_old_hour_with_certified_signed_volume_is_pruned(tmp_path):
    db = make_store(tmp_path, [(whole_hour(OLD), 1.5, True)])
    report = prune_mod.prune(db, keep_days=60, apply=True, now=NOW)
    assert report["dry_run"] is False
    assert report["deleted_rows"] == 2
    assert report["eligible_rows"] == 2
    assert event_rows(db) == 0
    conn = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True, isolation_level=None)
    try:
        assert conn.execute("SELECT count(*) FROM orderflow_bars").fetchone()[0] == 1
    finally:
        conn.close()


def test_null_signed_volume_bar_protects_its_events(tmp_path):
    """A NULL bar is what repair-orderflow-signed recomputes from these events."""
    db = make_store(tmp_path, [(whole_hour(OLD), None, True)])
    report = prune_mod.prune(db, keep_days=60, apply=True, now=NOW)
    assert report["deleted_rows"] == 0
    assert report["protected_null_or_missing_bar_rows"] == 2
    assert event_rows(db) == 2


def test_missing_bar_protects_its_events(tmp_path):
    db = make_store(tmp_path, [(whole_hour(OLD), None, False)])
    report = prune_mod.prune(db, keep_days=60, apply=True, now=NOW)
    assert report["deleted_rows"] == 0
    assert report["protected_null_or_missing_bar_rows"] == 2
    assert event_rows(db) == 2


def test_bar_for_another_venue_never_certifies_the_hour(tmp_path):
    """Aggregate identity is (symbol, timeframe, venue, hour); a venue is not a detail."""
    engine = make_engine(f"sqlite:///{tmp_path}/research.db")
    init_schema(engine)
    session = make_session_factory(engine)()
    opened = whole_hour(OLD)
    upsert_orderflow_bars(
        session,
        SYMBOL,
        "1h",
        [{"open_time": opened, "volume": 10.0, "signed_volume": 1.5}],
        venue="binance-usdm",
        instrument_type="perp",
    )
    upsert_orderflow_events(
        session,
        SYMBOL,
        [{"ts_event": ns_of(opened), "price": 100.0, "size": 1.5, "side": "buyer", "event_key": "v1"}],
        venue=VENUE,
        instrument_type="perp",
    )
    session.close()
    engine.dispose()
    db = tmp_path / "research.db"
    report = prune_mod.prune(db, keep_days=60, apply=True, now=NOW)
    assert report["deleted_rows"] == 0
    assert report["protected_null_or_missing_bar_rows"] == 1
    assert event_rows(db) == 1


def test_recent_hour_is_protected_even_when_the_bar_is_certified(tmp_path):
    db = make_store(tmp_path, [(whole_hour(RECENT), 1.5, True)])
    report = prune_mod.prune(db, keep_days=60, apply=True, now=NOW)
    assert report["deleted_rows"] == 0
    assert report["kept_recent_rows"] == 2
    assert event_rows(db) == 2


def test_keep_days_below_the_floor_is_refused(tmp_path):
    db = make_store(tmp_path, [(whole_hour(OLD), 1.5, True)])
    with pytest.raises(prune_mod.PruneRefused):
        prune_mod.prune(db, keep_days=13, apply=True, now=NOW)
    assert event_rows(db) == 2
    before = db.read_bytes()
    assert prune_mod.main(["--db", str(db), "--keep-days", "13", "--apply"]) == 2
    assert db.read_bytes() == before
    assert event_rows(db) == 2


def test_vacuum_without_apply_is_refused(tmp_path):
    db = make_store(tmp_path, [(whole_hour(OLD), 1.5, True)])
    with pytest.raises(prune_mod.PruneRefused):
        prune_mod.prune(db, keep_days=60, vacuum=True, now=NOW)


def test_missing_store_is_refused_and_never_created(tmp_path):
    missing = tmp_path / "absent.db"
    with pytest.raises(prune_mod.PruneRefused):
        prune_mod.prune(missing, now=NOW)
    assert not missing.exists()
    assert prune_mod.main(["--db", str(missing), "--apply"]) == 2
    assert not missing.exists()


def test_batched_deletion_removes_every_eligible_row(tmp_path):
    hours = [(whole_hour(OLD + i * dt.timedelta(hours=1)), 1.5, True) for i in range(3)]
    hours += [(whole_hour(RECENT), 1.5, True), (whole_hour(OLD + dt.timedelta(days=1)), None, True)]
    db = make_store(tmp_path, hours, trades=3)
    report = prune_mod.prune(db, keep_days=60, batch_size=2, apply=True, now=NOW)
    assert report["eligible_rows"] == 9
    assert report["deleted_rows"] == 9
    assert report["batches"] == 5
    assert report["protected_null_or_missing_bar_rows"] == 3
    assert report["kept_recent_rows"] == 3
    assert event_rows(db) == 6


def test_cli_dry_run_emits_the_documented_json(tmp_path, capsys, monkeypatch):
    db = make_store(tmp_path, [(whole_hour(OLD), 1.5, True), (whole_hour(RECENT), 1.5, True)])
    monkeypatch.setattr(prune_mod, "_utcnow", lambda: NOW)
    assert prune_mod.main(["--db", str(db), "--keep-days", "30"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["dry_run"] is True
    for key in ("eligible_rows", "protected_null_or_missing_bar_rows", "kept_recent_rows", "cutoff_utc"):
        assert key in report
    assert report["eligible_rows"] == 2
    assert report["cutoff_utc"] == "2026-01-30T12:30:00Z"
    assert event_rows(db) == 4
