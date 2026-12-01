import datetime as dt

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.routers.trading import get_trading_db, router
from trading import predictions, research
from trading.api import app as gateway
from trading.models import Candle, Prediction, make_engine, make_session_factory


@pytest.fixture
def client(tmp_path):
    engine = make_engine(f"sqlite:///{tmp_path}/app.db")
    Prediction.__table__.create(engine)
    sessions = make_session_factory(engine)
    with sessions() as db:
        for timeframe, day, correct in [("1h", 1, False), ("1h", 2, True), ("4h", 3, False)]:
            db.add(Prediction(
                symbol="BTCUSDT", timeframe=timeframe, artifact_kind="frozen", horizon_bars=1,
                bar_close_time=dt.datetime(2026, 10, day, tzinfo=dt.UTC),
                predicted_return=0.01, noise=0.02, noise_basis="oof_rmse", z_score=0.5,
                artifact_file=f"frozen-BTCUSDT-{timeframe}.npz",
                scored_at=dt.datetime(2026, 10, 4, tzinfo=dt.UTC), correct_direction=correct,
                outcome_return=0.01 if correct else -0.01,
            ))
        db.commit()

    def db_session():
        with sessions() as db:
            yield db

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_trading_db] = db_session
    with TestClient(app) as test_client:
        yield test_client
    engine.dispose()


def test_latest_keeps_one_prediction_per_timeframe_with_provenance(client):
    rows = client.get("/api/trading/predictions/latest").json()["predictions"]
    assert [r["timeframe"] for r in rows] == ["4h", "1h"]
    assert rows[1]["bar_close_time"].startswith("2026-10-02")
    assert rows[1]["artifact_file"] == "frozen-BTCUSDT-1h.npz"


def test_track_record_does_not_pool_timeframes(client):
    rows = client.get("/api/trading/predictions/track-record").json()["series"]
    assert [(r["timeframe"], r["decided"], r["hit_rate"]) for r in rows] == [
        ("1h", 2, 0.5), ("4h", 1, 0.0),
    ]


@pytest.fixture
def freshness_client(tmp_path, monkeypatch):
    app_engine = make_engine(f"sqlite:///{tmp_path / 'app.db'}")
    tape_url = f"sqlite:///{tmp_path / 'research copy.db'}"
    tape_engine = make_engine(tape_url)
    Prediction.__table__.create(app_engine)
    Candle.__table__.create(tape_engine)
    sessions = make_session_factory(app_engine)
    monkeypatch.setattr(research, "DEFAULT_RESEARCH_DB", tape_url)
    monkeypatch.setattr(gateway, "session_factory", sessions)
    monkeypatch.setattr(predictions, "_now", lambda: dt.datetime(2026, 10, 1, 12, 30, tzinfo=dt.UTC))

    def get_db():
        with sessions() as db:
            yield db

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_trading_db] = get_db
    with TestClient(app) as test_client:
        yield test_client, sessions, make_session_factory(tape_engine)
    tape_engine.dispose()
    app_engine.dispose()


def _bar(hour):
    return dt.datetime(2026, 10, 1, hour, tzinfo=dt.UTC)


def _prediction(timeframe, kind, anchor_hour, scan_hour, *, scored=False, symbol="BTCUSDT"):
    return Prediction(
        symbol=symbol, timeframe=timeframe, artifact_kind=kind, horizon_bars=2,
        bar_close_time=_bar(anchor_hour), ts=_bar(scan_hour),
        predicted_return=0.01, noise=0.02, noise_basis="oof_rmse", z_score=0.5,
        scored_at=_bar(scan_hour) if scored else None,
    )


def _candle(timeframe, hour, venue="binance-usdm"):
    return Candle(
        symbol="BTCUSDT", timeframe=timeframe, venue=venue, open_time=_bar(hour),
        open=1, high=1, low=1, close=1, volume=1,
    )


def test_freshness_uses_each_series_and_the_scanners_venue(freshness_client):
    client, sessions, tapes = freshness_client
    with sessions() as db, tapes() as tape:
        db.add_all([
            _prediction("1h", "frozen", 10, 12, scored=True),
            _prediction("1h", "frozen", 11, 11),
            _prediction("1h", "rolling", 8, 12),
            _prediction("4h", "frozen", 4, 12),
            _prediction("4h", "rolling", 8, 12),
            _prediction("1h", "frozen", 10, 12, symbol="ETHUSDT"),
        ])
        tape.add_all([
            _candle("1h", 8), _candle("1h", 10), _candle("1h", 11),
            _candle("1h", 12, "binance"),
            _candle("4h", 4), _candle("4h", 8), _candle("4h", 12),
        ])
        db.commit()
        tape.commit()

    response = client.get("/api/trading/predictions/freshness")
    assert response.status_code == 200
    rows = response.json()["series"]
    assert [(r["symbol"], r["timeframe"], r["artifact_kind"], r["status"], r["bars_behind"], r["pending"]) for r in rows] == [
        ("BTCUSDT", "1h", "frozen", "current", 0, 1),
        ("BTCUSDT", "1h", "rolling", "stale", 2, 1),
        ("BTCUSDT", "4h", "frozen", "stale", 2, 1),
        ("BTCUSDT", "4h", "rolling", "current", 1, 1),
        ("ETHUSDT", "1h", "frozen", "no_tape", None, 1),
    ]
    assert rows[0]["bar_close_time"] == "2026-10-01T11:00:00"
    assert rows[0]["last_scan_ts"] == "2026-10-01T12:00:00"
    assert rows[0]["latest_candle_open_time"] == "2026-10-01T11:00:00"
    assert rows[3]["latest_candle_open_time"] == "2026-10-01T12:00:00"
    assert rows[4]["latest_candle_open_time"] is None
    with TestClient(gateway.app) as engine_client:
        assert engine_client.get("/api/predictions/freshness").json() == response.json()


def test_freshness_is_empty_before_any_scan(freshness_client):
    client, _, _ = freshness_client
    response = client.get("/api/trading/predictions/freshness")
    assert response.status_code == 200
    assert response.json() == {"series": []}


def test_freshness_does_not_create_a_missing_tape(freshness_client, tmp_path, monkeypatch):
    client, sessions, _ = freshness_client
    missing = tmp_path / "missing.db"
    monkeypatch.setattr(research, "DEFAULT_RESEARCH_DB", f"sqlite:///{missing}")
    with sessions() as db:
        db.add(_prediction("1h", "frozen", 11, 12))
        db.commit()
    response = client.get("/api/trading/predictions/freshness")
    assert response.status_code == 200
    assert response.json()["series"][0]["status"] == "no_tape"
    assert not missing.exists()
