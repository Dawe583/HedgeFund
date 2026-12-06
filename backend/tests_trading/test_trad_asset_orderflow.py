import datetime as dt

import pandas as pd
from sqlalchemy import select

from trading.bots.trad_asset_orderflow import TradAssetOrderFlow
from trading.models import OrderFlowBar, init_schema, make_engine, make_session_factory
from trading.quant_data import upsert_series_points, attach_quant_context
from trading.storage import attach_orderflow, upsert_candles, upsert_orderflow_bars


def session_for(tmp_path):
    engine = make_engine(f"sqlite:///{tmp_path}/research.db")
    init_schema(engine)
    return make_session_factory(engine)()


def test_hip3_case_and_orderflow_survive_candle_restage(tmp_path):
    session = session_for(tmp_path)
    opened = dt.datetime(2026, 12, 6, 16)
    candle = {
        "open_time": opened,
        "open": 100.0,
        "high": 101.0,
        "low": 99.0,
        "close": 100.5,
        "volume": 100.0,
    }
    upsert_candles(session, "xyz:GOLD", "1h", [candle], venue="hyperliquid", instrument_type="xyz_perp")
    base = {**candle, "trade_count": 10, "source": "hyperliquid_candles"}
    upsert_orderflow_bars(session, "xyz:GOLD", "1h", [base], venue="hyperliquid", instrument_type="xyz_perp")
    measured = {
        **base,
        "buy_volume": 70.0,
        "sell_volume": 20.0,
        "signed_volume": 50.0,
        "book_imbalance": 0.2,
        "book_samples": 4,
        "source": "hyperliquid_ws:trades+l2",
    }
    upsert_orderflow_bars(session, "xyz:GOLD", "1h", [measured], venue="hyperliquid", instrument_type="xyz_perp")
    # A later candle-only refresh must not erase measured signed flow with NULLs.
    upsert_orderflow_bars(session, "xyz:GOLD", "1h", [base], venue="hyperliquid", instrument_type="xyz_perp")
    row = session.scalar(select(OrderFlowBar))
    assert row.symbol == "xyz:GOLD"
    assert row.signed_volume == 50.0
    assert row.buy_volume == 70.0

    from trading.storage import load_candles_df

    frame = load_candles_df(session, "xyz:GOLD", "1h", venue="hyperliquid")
    frame = attach_orderflow(frame, session, "xyz:GOLD", "1h", venue="hyperliquid")
    assert frame.iloc[0]["signed_volume"] == 50.0
    session.close()


def test_macro_context_never_uses_availability_from_the_future(tmp_path):
    session = session_for(tmp_path)
    observed = dt.datetime(2026, 12, 6, 0)
    upsert_series_points(session, [{
        "series_key": "macro.rate.10y",
        "ts": observed,
        "available_time": dt.datetime(2026, 12, 7, 12),
        "value": 5.0,
        "source": "test",
        "unit": "pct",
    }])
    frame = pd.DataFrame(
        {"open": [1.0], "high": [1.0], "low": [1.0], "close": [1.0], "volume": [1.0]},
        index=pd.to_datetime(["2026-12-07 11:00"], utc=True),
    )
    frame.index.name = "open_time"
    out = attach_quant_context(frame, session, "xyz:GOLD")
    assert pd.isna(out.iloc[0]["macro_rate_10y"])
    session.close()


def test_external_series_use_conservative_release_lags():
    from trading.quant_data import fred_rows

    frame = pd.DataFrame({"ts": [pd.Timestamp("2026-12-01", tz="UTC")], "value": [1.0]})
    weekly = fred_rows("macro.financial_conditions", frame)[0]
    daily = fred_rows("macro.rate.10y", frame)[0]
    assert weekly["available_time"] - weekly["ts"] >= dt.timedelta(days=10)
    assert daily["available_time"] - daily["ts"] >= dt.timedelta(hours=36)


def flow_frame(signed_volume=-100.0, coverage=0.9):
    n = 120
    return pd.DataFrame({
        "open": [100.0] * n,
        "high": [101.0] * n,
        "low": [99.0] * n,
        "close": [100.0] * n,
        "volume": [1000.0] * n,
        "trade_intensity_z": [0.0] * (n - 1) + [2.0],
        "flow_delta_z": [0.0] * (n - 1) + [-2.0],
        "flow_cvd_ratio": [0.0] * (n - 1) + [-0.2],
        "range_pos": [0.5] * (n - 1) + [0.8],
        "body_pct": [0.0] * (n - 1) + [0.001],
        "atr_pct": [0.01] * n,
        "signed_coverage": [coverage] * n,
        "signed_volume": [signed_volume] * n,
        "asset_class": ["precious_metal"] * n,
    })


def test_orderflow_bot_requires_signed_coverage():
    df = flow_frame(coverage=0.5)
    assert TradAssetOrderFlow().signal(len(df) - 1, df) is None


def test_orderflow_bot_absorption_signal():
    df = flow_frame(coverage=0.9)
    signal = TradAssetOrderFlow().signal(len(df) - 1, df)
    assert signal is not None
    assert signal.side == "long"


def test_live_frame_carries_signed_trade_and_quote_flow():
    from trading.desk.frame import IncrementalFrame

    hour_ns = 3_600_000_000_000
    frame = IncrementalFrame(interval_ns=hour_ns)
    open_ns = 1_800_000_000_000_000_000 // hour_ns * hour_ns
    frame.add_trade_flow(open_ns + 1, 7.0, True)
    frame.add_trade_flow(open_ns + 2, 2.0, False)
    frame.add_quote_flow(open_ns + 3, 99.0, 100.0, 5.0, 3.0)

    class Bar:
        open = 100.0
        high = 101.0
        low = 99.0
        close = 100.5
        volume = 10.0
        ts_event = open_ns

    frame.on_bar_close(Bar())
    row = frame.frame().iloc[-1]
    assert row["buy_volume"] == 7.0
    assert row["sell_volume"] == 2.0
    assert row["signed_volume"] == 5.0
    assert row["trade_count"] == 2
    assert row["book_samples"] == 1
    assert row["book_spread_bps"] > 0
