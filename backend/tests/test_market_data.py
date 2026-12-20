"""The collector's replaceable quant-data store and paper allocation math."""

from __future__ import annotations

from app import market_data


def test_allocation_uses_stored_hyperliquid_history_and_funding(tmp_path, monkeypatch):
    monkeypatch.setattr(market_data, "DB_PATH", tmp_path / "market_data.db")
    market_data.init_db()
    market_data.record("quotes", [{"symbol": "xyz:SP500", "price": 110.0}])
    market_data.record("funding", [{"symbol": "xyz:SP500", "funding": 0.0001}])
    candles = [
        {"time": i, "open": 100 + i, "high": 101 + i, "low": 99 + i, "close": 100 + i, "volume": 10}
        for i in range(70)
    ]
    market_data.record("history", candles, "xyz:SP500")

    out = market_data.allocation()

    assert out["paper_only"] is True
    assert out["targets"][0]["symbol"] == "xyz:SP500"
    assert out["targets"][0]["side"] == "long"
    assert 0 < out["targets"][0]["weight"] <= 0.25
    assert out["targets"][0]["funding"] == 0.0001
    assert out["cash_weight"] < 1.0


def test_empty_store_is_an_honest_all_cash_proposal(tmp_path, monkeypatch):
    monkeypatch.setattr(market_data, "DB_PATH", tmp_path / "missing.db")
    out = market_data.allocation()
    assert out["targets"] == []
    assert out["cash_weight"] == 1.0
    assert out["as_of"] is None


def test_collector_uses_the_exact_trading_universe_and_calendar_contract(tmp_path, monkeypatch):
    from trading import market_data_collector as collector

    monkeypatch.setattr(market_data, "DB_PATH", tmp_path / "collector.db")
    paths = []
    monkeypatch.setattr(collector, "_get", lambda path, base="": paths.append(path) or {})
    ok, total = collector.collect_once("http://test-api")

    assert (ok, total) == (26, 26)
    assert "/api/market/calendar?symbols=AAPL,MSFT,NVDA,AMZN,GOOGL,META,TSLA,AVGO,LLY,JPM" in paths
    assert "/api/market/history/xyz%3ASP500?range=1M" in paths
    assert "/api/market/history/%5EGSPC?range=1M" not in paths
    assert paths[-1] == "/api/market/allocation"
    assert any("xyz%3ANVDA" in path for path in paths)


def test_latest_hits_ts_index_without_temp_btree_sort(tmp_path, monkeypatch):
    import sqlite3

    db = tmp_path / "market_data.db"
    monkeypatch.setattr(market_data, "DB_PATH", db)
    market_data.init_db()
    con = sqlite3.connect(db)
    for sql, args in (
        ("SELECT ts, kind, symbol, payload FROM snapshots WHERE kind = ? ORDER BY ts DESC, id DESC LIMIT 1", ("quotes",)),
        ("SELECT ts, kind, symbol, payload FROM snapshots WHERE kind = ? AND symbol = ? ORDER BY ts DESC, id DESC LIMIT 1", ("history", "xyz:SP500")),
    ):
        plan = " ".join(str(row) for row in con.execute("EXPLAIN QUERY PLAN " + sql, args))
        assert "USE TEMP B-TREE" not in plan
    con.close()

