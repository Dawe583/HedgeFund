"""The TradFlow readiness diagnostic's read-only, evidence-only contract.

Stage 2A asks two separate questions — is the stored tape the complete tape,
and can the signed-flow feature be computed from it — and the diagnostic must
never merge them into a claim of verified sign. These tests pin the four
window certifications, the independent 96-hour continuity and coverage counts,
the exact failed hours, and that nothing is written.
"""

import datetime as dt
import importlib.util
import json
from pathlib import Path

import pandas as pd
import pytest
from sqlalchemy import text

from trading.models import init_schema, make_engine, make_session_factory
from trading.storage import (
    upsert_candles,
    upsert_orderflow_bars,
    upsert_orderflow_events,
)

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "tradflow_readiness.py"
SPEC = importlib.util.spec_from_file_location("tradflow_readiness", SCRIPT)
diag = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(diag)

START = dt.datetime(2026, 1, 1, tzinfo=dt.UTC)
HOUR = dt.timedelta(hours=1)
VENUE = "hyperliquid"
MARKETS = ("xyz:GOLD", "xyz:SILVER", "xyz:XYZ100")
END = "2026-01-05T00:00:00Z"


def database(tmp_path):
    engine = make_engine(f"sqlite:///{tmp_path}/research.db")
    init_schema(engine)
    return make_session_factory(engine)()


def stage(session, anomalies: dict[tuple[str, int], str] | None = None, hours: int = 96):
    """Stage synthetic candles, measured flow and trade events for 96 hours.

    A normal hour reconciles exactly: candle volume 10, two trades 5+5, coverage
    1.0. `gap` omits the hour entirely, `zero` keeps a zero-volume candle, and
    `unknown`/`tamper` keep count and volume identical while the sides differ.
    """
    anomalies = anomalies or {}
    for symbol in MARKETS:
        candles, bars, events = [], [], []
        for hour in range(hours):
            opened = START + hour * HOUR
            ns = int(pd.Timestamp(opened).value)
            kind = anomalies.get((symbol, hour))
            if kind == "gap":
                continue
            if kind == "zero":
                candles.append({
                    "open_time": opened, "open": 100.0, "high": 101.0,
                    "low": 99.0, "close": 100.0, "volume": 0.0,
                })
                continue
            candles.append({
                "open_time": opened, "open": 100.0, "high": 101.0,
                "low": 99.0, "close": 100.0, "volume": 10.0,
            })
            buy, sell, count, sizes, sides = 5.0, 5.0, 2, (5.0, 5.0), ("buyer", "seller")
            if kind == "unknown":  # one fill with no published aggressor side
                buy, sell, count, sizes, sides = 4.0, 1.0, 3, (4.0, 1.0, 5.0), ("buyer", "seller", None)
            if kind == "tamper":  # sides swapped, count and volume unchanged
                sides = ("seller", "buyer")
            bars.append({
                "open_time": opened, "volume": 10.0, "trade_count": count,
                "buy_volume": buy, "sell_volume": sell, "signed_volume": buy - sell,
                # Collector's own denominator, deliberately 1.0: never trusted.
                "signed_coverage": 1.0,
                "source": "hyperliquid_ws:trades+l2",
            })
            for position, (side, size) in enumerate(zip(sides, sizes)):
                events.append({
                    "ts_event": ns + position, "price": 100.0, "size": size,
                    "side": side, "event_key": f"{symbol}-{hour}-{position}",
                    "source": "hyperliquid_ws:trades",
                })
        upsert_candles(session, symbol, "1h", candles, venue=VENUE, instrument_type="perp")
        if bars:
            upsert_orderflow_bars(session, symbol, "1h", bars, venue=VENUE, instrument_type="perp")
        if events:
            upsert_orderflow_events(session, symbol, events, venue=VENUE, instrument_type="perp")


def run(tmp_path, capsys) -> tuple[int, dict]:
    code = diag.main(["--db", str(tmp_path / "research.db"), "--end", END])
    return code, json.loads(capsys.readouterr().out)


def test_complete_synthetic_span_certifies_and_reports_no_sign_verification(tmp_path, capsys):
    session = database(tmp_path)
    stage(session)
    session.close()
    before = (tmp_path / "research.db").read_bytes()

    code, report = run(tmp_path, capsys)

    assert code == 0
    assert report["start"] == "2026-01-01T00:00:00Z"
    assert report["end"] == END
    assert report["ready"] is True
    assert report["signed_flow_verified"] is False
    assert report["signed_flow_evidence"] == "volume-only"
    for market in report["markets"]:
        assert market["tape"] == {
            "windows_certified": 4, "windows_expected": 4, "certified": True,
        }
        assert [window["certified_bars"] for window in market["windows"]] == [24, 24, 24, 24]
        assert [window["reason"] for window in market["windows"]] == [None] * 4
        assert market["continuity"] == {
            "hours_expected": 96, "official_hours": 96,
            "missing_hours": [], "zero_volume_hours": [], "continuous": True,
        }
        assert market["coverage"]["qualified_hours"] == 96
        assert market["coverage"]["cvd_last_24h_qualified"]
        assert market["coverage"]["qualified"] is True
        assert market["coverage"]["failed_hours"] == []
        assert market["ready"] is True
    assert (tmp_path / "research.db").read_bytes() == before


def test_bad_delta_blocks_recent_window_despite_full_volume(tmp_path, capsys):
    session = database(tmp_path)
    stage(session)
    session.execute(text("UPDATE orderflow_bars SET signed_volume=8 WHERE symbol='xyz:GOLD'"))
    session.commit()
    session.close()
    code, report = run(tmp_path, capsys)
    assert code == 1
    coverage = report["markets"][0]["coverage"]
    assert not coverage["cvd_last_24h_qualified"]
    assert coverage["failed_hours"][0]["status"] == "inconsistent_flow"


def test_gap_is_reported_at_its_exact_hour_and_stays_quarantined(tmp_path, capsys):
    session = database(tmp_path)
    stage(session, {("xyz:GOLD", 50): "gap"})
    session.close()

    code, report = run(tmp_path, capsys)

    assert code == 1
    gold = report["markets"][0]
    assert gold["continuity"]["missing_hours"] == ["2026-01-03T02:00:00Z"]
    assert gold["continuity"]["official_hours"] == 95
    assert gold["continuity"]["continuous"] is False
    assert [window["certified"] for window in gold["windows"]] == [True, True, False, True]
    assert gold["windows"][2]["start"] == "2026-01-03T00:00:00Z"
    assert gold["windows"][2]["end"] == "2026-01-04T00:00:00Z"
    assert "complete grid" in gold["windows"][2]["reason"]
    assert {"hour": "2026-01-03T02:00:00Z", "status": "missing_candle"} in gold["coverage"]["failed_hours"]
    assert gold["ready"] is False
    assert report["markets"][1]["ready"] is True
    assert report["ready"] is False


def test_zero_official_volume_is_explicit_and_never_complete(tmp_path, capsys):
    session = database(tmp_path)
    stage(session, {("xyz:SILVER", 10): "zero"})
    session.close()

    code, report = run(tmp_path, capsys)

    assert code == 1
    silver = report["markets"][1]
    # The official grid is intact; the hour still cannot carry the feature.
    assert silver["continuity"]["continuous"] is True
    assert silver["continuity"]["zero_volume_hours"] == ["2026-01-01T10:00:00Z"]
    assert silver["coverage"]["qualified_hours"] == 95
    assert {"hour": "2026-01-01T10:00:00Z", "status": "zero_volume"} in silver["coverage"]["failed_hours"]
    assert silver["windows"][0]["certified"] is False
    assert silver["ready"] is False


def test_coverage_uses_official_volume_and_unknown_sides_fail_the_rule(tmp_path, capsys):
    session = database(tmp_path)
    stage(session, {("xyz:XYZ100", 80): "unknown"})
    session.close()

    code, report = run(tmp_path, capsys)

    assert code == 1
    market = report["markets"][2]
    # Count and volume still reconcile; only the coverage rule refuses the hour.
    assert market["tape"]["certified"] is True
    assert market["coverage"]["qualified_hours"] == 95
    assert {"hour": "2026-01-04T08:00:00Z", "status": "coverage_low", "coverage": 0.5} in (
        market["coverage"]["failed_hours"]
    )
    assert market["ready"] is False
    assert report["signed_flow_verified"] is False


def test_side_substitution_is_invisible_to_count_and_volume_evidence(tmp_path, capsys):
    session = database(tmp_path)
    stage(session, {("xyz:GOLD", 0): "tamper"})
    session.close()

    code, report = run(tmp_path, capsys)

    assert code == 0
    gold = report["markets"][0]
    assert gold["tape"]["certified"] is True
    # Readiness here means tape completeness only — never that sign was proven.
    assert gold["ready"] is True
    assert report["signed_flow_verified"] is False
    assert report["signed_flow_evidence"] == "volume-only"


@pytest.mark.parametrize("end", ["2026-01-05T00:00:00", "2026-01-05T00:30:00Z"])
def test_end_must_be_explicit_and_a_whole_hour(tmp_path, end):
    database(tmp_path).close()
    with pytest.raises(SystemExit):
        diag.main(["--db", str(tmp_path / "research.db"), "--end", end])


def test_missing_database_is_refused(tmp_path):
    with pytest.raises(SystemExit):
        diag.main(["--db", str(tmp_path / "absent.db"), "--end", END])


def test_empty_store_reports_missing_hours_instead_of_crashing(tmp_path, capsys):
    (tmp_path / "research.db").touch()

    code, report = run(tmp_path, capsys)

    assert code == 1
    assert report["ready"] is False
    for market in report["markets"]:
        assert market["tape"] == {
            "windows_certified": 0, "windows_expected": 4, "certified": False,
        }
        assert market["windows"][0]["reason"] == "orderflow_events table absent"
        assert market["continuity"]["official_hours"] == 0
        assert len(market["continuity"]["missing_hours"]) == 96
        assert market["coverage"]["qualified_hours"] == 0
        assert market["ready"] is False


def test_future_end_is_refused(tmp_path):
    database(tmp_path).close()
    with pytest.raises(SystemExit):
        diag.main(["--db", str(tmp_path / "research.db"), "--end", "2999-01-01T00:00:00Z"])
