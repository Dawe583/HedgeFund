import datetime as dt

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.routers.trading import get_trading_db, router
from trading.models import Prediction, make_engine, make_session_factory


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
