from __future__ import annotations

from quant import correlation, store


def test_correlation_is_bounded_and_aligned(tmp_path):
    path = tmp_path / "quant.db"
    rows = []
    for i in range(30):
        for symbol, step in (("BTC-USD", 1.0), ("ETH-USD", 2.0)):
            rows.append({"venue": "hyperliquid", "symbol": symbol, "timeframe": "1h", "ts": 1000 + i * 3600,
                         "open": 100 + i * step, "high": 101 + i * step, "low": 99 + i * step,
                         "close": 100 + i * step, "volume": 1, "trades": None,
                         "source": "test", "ingested_at": "now"})
    store.upsert_bars(rows, path)
    out = correlation.matrix("1h", window=30, path=path)
    assert out["symbols"] == ["BTC-USD", "ETH-USD"]
    assert 0.99 <= out["matrix"]["BTC-USD"]["ETH-USD"] <= 1.0
