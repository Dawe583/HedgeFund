from __future__ import annotations

from quant import features, store


def test_store_roundtrip_and_mark(tmp_path, monkeypatch):
    path = tmp_path / "quant.db"
    monkeypatch.setattr(store, "DB_PATH", path)
    bars = [
        {"venue": "hyperliquid", "symbol": "BTC", "timeframe": "1h", "ts": 100,
         "open": 1, "high": 2, "low": 0.5, "close": 1.5, "volume": 10, "trades": None,
         "source": "test", "ingested_at": "now"},
        {"venue": "hyperliquid", "symbol": "BTC", "timeframe": "1h", "ts": 200,
         "open": 1.5, "high": 2.5, "low": 1, "close": 2, "volume": 12, "trades": None,
         "source": "test", "ingested_at": "now"},
    ]
    assert store.upsert_bars(bars) == 2
    assert store.latest_mark("BTC-USD") == 2
    assert store.latest_mark("BTCUSDT") == 2
    coverage = store.coverage()
    assert coverage["counts"]["bars"] == 2
    assert coverage["bars"][0]["symbol"] == "BTC"


def test_features_are_point_in_time():
    bars = [
        {"open": 100 + i, "high": 102 + i, "low": 99 + i, "close": 101 + i, "volume": 10 + i}
        for i in range(40)
    ]
    values = features.compute(bars)
    assert values["close"] == 140
    assert "return_1" in values and "rsi_14" in values and "atr_pct" in values
    assert all(isinstance(v, float) for v in values.values())
