"""The paper-only data-momentum experiment's causal signal contract."""

import pandas as pd

from trading.bots.data_momentum import DataMomentum


def frame(closes):
    return pd.DataFrame({
        "open": closes,
        "high": [c * 1.01 for c in closes],
        "low": [c * 0.99 for c in closes],
        "close": closes,
        "volume": [100] * len(closes),
    })


def test_no_signal_before_the_slow_warmup():
    bot = DataMomentum(fast=2, slow=5)
    df = frame([100, 101, 102, 103, 104, 105])
    assert bot.signal(4, df) is None


def test_rising_closes_emit_a_bounded_long_signal():
    bot = DataMomentum(fast=2, slow=5)
    df = frame([100 + i * 1.5 for i in range(20)])
    sig = bot.signal(19, df)
    assert sig is not None
    assert sig.side == "long"
    assert 0.55 <= sig.confidence <= 0.9


def test_bad_rows_are_no_signal_not_an_exception():
    bot = DataMomentum(fast=2, slow=5)
    df = frame([100, 101, 0, 104, 106, 109])
    assert bot.signal(5, df) is None


def test_signal_never_reads_future_rows():
    bot = DataMomentum(fast=2, slow=5)
    closes = [100 + i * 1.5 for i in range(20)]
    base = frame(closes)
    changed_future = frame(closes)
    changed_future.iloc[19, changed_future.columns.get_loc("close")] = 1.0
    at = 15
    a = bot.signal(at, base)
    b = bot.signal(at, changed_future)
    assert (a is None) == (b is None)
    if a is not None and b is not None:
        assert (a.side, a.confidence, a.stop_atr, a.tp_rr) == (b.side, b.confidence, b.stop_atr, b.tp_rr)


def test_runner_catalog_names_the_exact_crypto_universe():
    from trading.desk.runner import paper_experiments

    spec = paper_experiments()["datamom"]
    assert spec["timeframe"] == "1h"
    assert spec["symbols"] == ["BTCUSDT", "ETHUSDT", "SOLUSDT"]
