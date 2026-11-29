import json
import sqlite3

import numpy as np
import pandas as pd
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from trading.models import Candle

pytest.importorskip("skfolio")
from trading.allocation_bench import _rebalance, compare_allocations, load_spot_tape, main


@pytest.fixture
def tape():
    rng = np.random.default_rng(42)
    opens = pd.DataFrame(
        100 * np.exp(rng.normal(0, [0.01, 0.025, 0.06], (35, 3)).cumsum(axis=0)),
        columns=["BTCUSDT", "ETHUSDT", "SOLUSDT"],
        index=pd.date_range("2025-01-01", periods=35, tz="UTC"),
    )
    return opens, pd.DataFrame(1e8, index=opens.index, columns=opens.columns)


def compare(opens, volume):
    return compare_allocations(
        opens, volume, train_bars=20, rebalance_bars=4, max_weight=0.5,
        cost_bps=50, initial_cash=1000, max_participation=0.01,
    )


def test_point_in_time_weights_and_liquidity(tape):
    opens, volume = tape
    before = compare(opens, volume)
    changed = opens.copy()
    changed.iloc[21:] *= 1.2
    changed_volume = volume.copy()
    changed_volume.iloc[21:] = 1.0
    after = compare(changed, changed_volume)
    for name, book in before["models"].items():
        first = book["rebalances"][0]
        counterpart = after["models"][name]["rebalances"][0]
        assert first["target_weights"] == counterpart["target_weights"]
        assert first["cost_usdt"] == counterpart["cost_usdt"]
        assert first["trade_scale"] == counterpart["trade_scale"] == 1
        assert first["fill_open_utc"] == opens.index[21].isoformat()
        assert first["train_last_open_utc"] == opens.index[20].isoformat()
        weights = list(first["target_weights"].values())
        assert sum(weights) == pytest.approx(1)
        assert min(weights) >= 0 and max(weights) <= 0.5000001
        nav = book["pre_trade_nav_usdt"]
        for row in book["rebalances"]:
            assert row["post_cost_nav_usdt"] + row["cost_usdt"] == pytest.approx(nav[row["fill_open_utc"]])
        assert book["max_drawdown"] > 0
    assert list(before["models"]["equal_weight"]["rebalances"][0]["target_weights"].values()) == [1 / 3] * 3
    assert before["models"]["inverse_vol"]["rebalances"][0]["target_weights"]["BTCUSDT"] == pytest.approx(0.5)
    assert after["models"]["equal_weight"]["rebalances"][1]["trade_scale"] < 1


@pytest.mark.parametrize("marked,cash,limits,scale", [
    ([0.0, 0.0], 100.0, [25.0, 100.0], 0.505),
    ([80.0, 20.0], 0.0, [15.0, 100.0], 15 / 30.3),
    ([80.0, 20.0], 0.0, [0.0, 100.0], 0.0),
])
def test_rebalance_is_self_financing_and_respects_each_limit(marked, cash, limits, scale):
    marked = np.asarray(marked)
    holdings, remaining, turnover, actual_scale = _rebalance(
        marked, cash, np.array([0.5, 0.5]), 0.01, np.asarray(limits),
    )
    assert actual_scale == pytest.approx(scale)
    assert remaining >= 0
    traded = np.abs(holdings - marked)
    assert (traded <= np.asarray(limits) + 1e-12).all()
    assert traded.sum() == pytest.approx(turnover)
    assert holdings.sum() + remaining + 0.01 * turnover == pytest.approx(marked.sum() + cash)


def test_rejects_wrong_phase_missing_rows_and_bad_volume(tape):
    opens, volume = tape
    with pytest.raises(ValueError, match="complete UTC daily grid"):
        compare(opens.drop(opens.index[10]), volume)
    with pytest.raises(ValueError, match="must match"):
        compare(opens, volume.iloc[:, ::-1])
    with pytest.raises(ValueError, match="phase-A"):
        compare(opens.set_axis(pd.date_range("2025-10-01", periods=len(opens), tz="UTC")), volume)
    volume.iloc[-1, 0] = float("inf")
    with pytest.raises(ValueError, match="finite and nonnegative"):
        compare(opens, volume)


def test_cli_ignores_other_venues_and_reads_complete_spot_tape(tape, tmp_path, capsys):
    opens, _ = tape
    path = tmp_path / "research with spaces.db"
    engine = create_engine(f"sqlite:///{path}")
    Candle.__table__.create(engine)
    with Session(engine) as session:
        for symbol in opens:
            for date, price in opens[symbol].items():
                session.add(Candle(
                    symbol=symbol, venue="binance", instrument_type="spot", timeframe="1d",
                    open_time=date.to_pydatetime(), open=price, high=price, low=price, close=price,
                    volume=1e8 / price,
                ))
        session.add(Candle(
            symbol="BTCUSDT", venue="binance-usdm", instrument_type="perp", timeframe="1d",
            open_time=opens.index[0].to_pydatetime(), open=1, high=1, low=1, close=1, volume=1,
        ))
        session.commit()
    engine.dispose()
    original = path.read_bytes()
    start, end = "2025-01-01", "2025-02-04"
    assert main([
        "--db", str(path), "--symbols", ",".join(opens.columns), "--start", start, "--end", end,
        "--train-bars", "20", "--rebalance-bars", "4", "--max-weight", "0.5", "--cost-bps", "50",
        "--initial-cash", "1000", "--max-participation", "0.01",
    ]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["venue"] == "binance"
    assert report["models"]["equal_weight"] == compare(*load_spot_tape(path, list(opens), start, end))["models"]["equal_weight"]
    assert path.read_bytes() == original
    with sqlite3.connect(path) as conn:
        conn.execute("UPDATE candles SET instrument_type = 'perp' WHERE id = 1")
    with pytest.raises(ValueError, match="non-spot"):
        load_spot_tape(path, list(opens), start, end)
    with sqlite3.connect(path) as conn:
        conn.execute("DELETE FROM candles WHERE id = 1")
    with pytest.raises(ValueError, match="complete requested daily grid"):
        load_spot_tape(path, list(opens), start, end)
