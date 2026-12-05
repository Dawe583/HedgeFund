from __future__ import annotations

import numpy as np
import pandas as pd

from quant import store
from trading.bots import data_momentum


def _frame() -> pd.DataFrame:
    index = pd.date_range("2026-01-01", periods=60, freq="h", tz="UTC")
    close = np.linspace(100.0, 120.0, 60)
    return pd.DataFrame({
        "open": close, "high": close + 0.5, "low": close - 0.5,
        "close": close, "volume": np.full(60, 10.0),
    }, index=index)


def _write_features(path, ts: int, momentum: float) -> None:
    store.upsert_features([
        {"symbol": "BTC-USD", "timeframe": "1h", "ts": ts, "feature": "momentum_20",
         "value": momentum, "version": "test"},
        {"symbol": "BTC-USD", "timeframe": "1h", "ts": ts, "feature": "funding_z",
         "value": 0.0, "version": "test"},
    ], path=path)


def test_datamom_uses_quant_confirmation(tmp_path, monkeypatch):
    quant = tmp_path / "quant.db"
    store.connect(quant).close()
    frame = _frame()
    ts = int(frame.index[-1].timestamp())
    monkeypatch.setenv("QUANT_DB", str(quant))
    monkeypatch.setattr(data_momentum, "_USAGE", tmp_path / "usage.jsonl")
    strategy = data_momentum.DataMomentum(symbol="BTCUSDT")

    _write_features(quant, ts, 0.05)
    assert strategy.signal(len(frame) - 1, frame) is not None

    _write_features(quant, ts, -0.05)
    assert strategy.signal(len(frame) - 1, frame) is None
    assert strategy.quant_reads >= 2
