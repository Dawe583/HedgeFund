from __future__ import annotations

import time

from quant import cross_section, store


def _feature(symbol: str, feature: str, value: float, ts: int) -> dict:
    return {"symbol": symbol, "timeframe": "1h", "ts": ts, "feature": feature,
            "value": value, "version": "test"}


def test_cross_section_ranks_latest_momentum(tmp_path):
    path = tmp_path / "quant.db"
    now = int(time.time())
    store.upsert_features([
        _feature("BTC-USD", "momentum_20", -0.10, now),
        _feature("ETH-USD", "momentum_20", 0.00, now),
        _feature("SOL-USD", "momentum_20", 0.20, now),
    ], path)
    rows = cross_section.compute(path)
    ranks = {row["symbol"]: row["value"] for row in rows if row["feature"] == "xs_momentum_rank"}
    assert ranks["BTC-USD"] < ranks["ETH-USD"] < ranks["SOL-USD"]
    assert set(ranks) == {"BTC-USD", "ETH-USD", "SOL-USD"}


def test_ranks_do_not_backdate_peers_or_break_ties_by_symbol(tmp_path):
    path = tmp_path / "quant.db"
    store.upsert_features([
        _feature("BTC-USD", "momentum_20", 0.1, 200),
        _feature("ETH-USD", "momentum_20", 0.1, 200),
        _feature("SOL-USD", "momentum_20", 0.9, 100),
    ], path)
    assert {r["symbol"]: r["value"] for r in cross_section.compute(path)} == {
        "BTC-USD": 0.5, "ETH-USD": 0.5,
    }


def test_health_uses_timeframe_thresholds(tmp_path):
    path = tmp_path / "quant.db"
    now = int(time.time())
    store.upsert_bars([
        {"venue": "hyperliquid", "symbol": "BTC-USD", "timeframe": "1m", "ts": now - 3600,
         "open": 1, "high": 1, "low": 1, "close": 1, "volume": 1, "trades": None,
         "source": "test", "ingested_at": "now"},
        {"venue": "yahoo", "symbol": "SPY", "timeframe": "1d", "ts": now - 3600,
         "open": 1, "high": 1, "low": 1, "close": 1, "volume": 1, "trades": None,
         "source": "test", "ingested_at": "now"},
    ], path)
    feeds = {(row["symbol"], row["timeframe"]): row for row in store.health(path)["feeds"]}
    assert feeds[("BTC-USD", "1m")]["stale"] is True
    assert feeds[("SPY", "1d")]["stale"] is False
