import datetime as dt
import json

import pandas as pd
import pytest
from sqlalchemy import select, text, update

from trading.bots.trad_asset_orderflow import TradAssetOrderFlow
from trading.models import Candle, OrderFlowBar, init_schema, make_engine, make_session_factory
from trading.quant_data import upsert_series_points, attach_quant_context
from trading.storage import (
    attach_orderflow,
    certify_orderflow_event_tape,
    load_orderflow_events_df,
    upsert_candles,
    upsert_orderflow_bars,
    upsert_orderflow_events,
)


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
    upsert_candles(session, "xyz:GOLD", "1h", [candle], venue="hyperliquid", instrument_type="perp")
    base = {**candle, "trade_count": 10, "source": "hyperliquid_candles"}
    upsert_orderflow_bars(session, "xyz:GOLD", "1h", [base], venue="hyperliquid", instrument_type="perp")
    measured = {
        **base,
        "buy_volume": 70.0,
        "sell_volume": 20.0,
        "signed_volume": 50.0,
        "book_imbalance": 0.2,
        "book_samples": 4,
        "source": "hyperliquid_ws:trades+l2",
    }
    upsert_orderflow_bars(session, "xyz:GOLD", "1h", [measured], venue="hyperliquid", instrument_type="perp")
    # A later candle-only refresh must not erase measured signed flow with NULLs.
    upsert_orderflow_bars(session, "xyz:GOLD", "1h", [base], venue="hyperliquid", instrument_type="perp")
    row = session.scalar(select(OrderFlowBar))
    assert row.symbol == "xyz:GOLD"
    assert row.signed_volume == 50.0
    assert row.buy_volume == 70.0
    assert row.book_samples == 4
    assert row.source == measured["source"]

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


def test_out_of_order_and_duplicate_bars_keep_their_own_availability_cutoff(tmp_path):
    session = session_for(tmp_path)
    release = dt.datetime(2026, 12, 7, 12)
    upsert_series_points(session, [{
        "series_key": "macro.rate.10y", "ts": release - dt.timedelta(days=1),
        "available_time": release, "value": 5.0, "source": "test", "unit": "pct",
    }])
    times = pd.to_datetime([release, release, release - dt.timedelta(hours=1)], utc=True)
    frame = pd.DataFrame({"close": [1, 2, 3]}, index=times)
    out = attach_quant_context(frame, session, "xyz:GOLD")
    assert out.index.equals(times)
    assert out["macro_rate_10y"].iloc[:2].tolist() == [5, 5]
    assert pd.isna(out["macro_rate_10y"].iloc[2])
    session.close()


def test_news_context_expires_at_same_boundary_in_replay_and_desk(tmp_path):
    from trading.quant_data import make_quant_enrichment

    session = session_for(tmp_path)
    release = dt.datetime(2026, 12, 7, 12)
    upsert_series_points(session, [{
        "series_key": "news.gold.attention_24h", "ts": release,
        "available_time": release, "value": 31.0, "source": "test", "unit": "count",
    }])
    stamps = pd.date_range(release - dt.timedelta(hours=1), periods=27, freq="h", tz="UTC")
    enrich = make_quant_enrichment("xyz:GOLD", f"sqlite:///{tmp_path}/research.db")
    out = attach_quant_context(pd.DataFrame({"close": 100}, index=stamps), session, "xyz:GOLD")
    for i, stamp in enumerate(stamps):
        value = enrich(stamp).get("news_attention_24h")
        if i in (0, 26):
            assert value is None and pd.isna(out.iloc[i]["news_attention_24h"])
        else:
            assert value == out.iloc[i]["news_attention_24h"] == 31
    session.close()


def test_hyperliquid_perp_funding_is_attached_and_certified(tmp_path):
    session = session_for(tmp_path)
    start = dt.datetime(2026, 12, 1, 0)
    candles = []
    for hour in range(3):
        opened = start + dt.timedelta(hours=hour)
        candles.append({
            "open_time": opened, "open": 100.0, "high": 101.0,
            "low": 99.0, "close": 100.5, "volume": 10.0,
        })
    upsert_candles(session, "xyz:GOLD", "1h", candles, venue="hyperliquid", instrument_type="perp")
    from trading.storage import load_candles_df, upsert_funding_rates

    upsert_funding_rates(session, "xyz:GOLD", [
        {
            "funding_time": start + dt.timedelta(hours=hour, milliseconds=15),
            "rate": 0.00001,
            "mark_price": 100.0,
        }
        for hour in range(4)
    ], venue="hyperliquid")
    frame = load_candles_df(session, "xyz:GOLD", "1h", venue="hyperliquid")

    from trading.funding import COLUMN, funding_coverage_issue, funding_schedule
    from trading.research import join_funding
    from trading.kernel import TIMEFRAME_NS

    joined = join_funding(frame, f"sqlite:///{tmp_path}/research.db", "xyz:GOLD", "1h")
    assert COLUMN in joined
    assert funding_coverage_issue(joined, funding_schedule(joined), TIMEFRAME_NS["1h"]) is None
    session.close()


def test_hurst_is_computed_in_return_space():
    import numpy as np
    from trading.quant_features import add_quant_features

    rng = np.random.default_rng(7)
    returns = rng.normal(0.0001, 0.001, 130)
    close = 100 * np.exp(np.cumsum(returns))
    idx = pd.date_range("2026-01-01", periods=len(close), freq="h", tz="UTC")
    frame = pd.DataFrame({
        "open": close, "high": close * 1.001, "low": close * 0.999,
        "close": close, "volume": 100.0,
    }, index=idx)

    out = add_quant_features(frame)
    values = out["hurst_96"].dropna()
    assert len(values) > 20
    assert 0.35 < values.median() < 0.65
    assert values.max() < 0.75


def test_batched_hurst_matches_scalar_windows_with_missing_and_flat_returns():
    import numpy as np
    from trading.quant_features import _rolling_hurst

    returns = pd.Series(
        np.random.default_rng(7).normal(0.0, 0.001, 2300),
        index=pd.date_range("2026-01-01", periods=2300, freq="h", tz="UTC"),
    )
    returns.iloc[:100] = 0.0
    returns.iloc[141] = np.nan
    returns.iloc[2070] = np.inf

    def reference(values):
        scale = values.std(ddof=1)
        spread = np.ptp((values - values.mean()).cumsum())
        return np.log(spread / scale) / np.log(len(values)) if scale > 0 and spread > 0 else np.nan

    expected = returns.rolling(96).apply(reference, raw=True)
    pd.testing.assert_series_equal(_rolling_hurst(returns), expected, rtol=1e-12, atol=1e-12)
    assert _rolling_hurst(returns.iloc[:50]).isna().all()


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
    for coverage in (0.5, 1.1):
        df = flow_frame(coverage=coverage)
        assert TradAssetOrderFlow().signal(len(df) - 1, df) is None


def test_flow_diagnostic_tracks_current_decision_not_last_success():
    bot = TradAssetOrderFlow()
    df = flow_frame()
    assert bot.signal(119, df).side == "long"
    assert bot.last_evaluation == {"bar": "119", "reason": "signal_long"}
    df.loc[119, "flow_delta_z"] = float("nan")
    assert bot.signal(119, df) is None
    assert bot.last_evaluation["reason"] == "unavailable:flow_delta_z"
    assert bot.signal(10, df) is None
    assert bot.last_evaluation == {"bar": "10", "reason": "warmup"}


def test_orderflow_bot_absorption_signal():
    df = flow_frame(coverage=0.9)
    signal = TradAssetOrderFlow().signal(len(df) - 1, df)
    assert signal is not None
    assert signal.side == "long"


@pytest.mark.parametrize("mode", ["absorption", "continuation"])
def test_relative_flow_cannot_reverse_the_observed_side(mode):
    df = flow_frame(signed_volume=100.0)
    if mode == "continuation":
        df.iloc[-1, df.columns.get_loc("range_pos")] = 0.2
        df.iloc[-1, df.columns.get_loc("body_pct")] = -0.001
    bot = TradAssetOrderFlow(mode=mode)
    assert bot.signal(len(df) - 1, df) is None
    df.iloc[-1, df.columns.get_loc("signed_volume")] = -100.0
    assert bot.signal(len(df) - 1, df) is not None


def test_partial_flow_is_not_used_in_the_delta_or_cvd_baseline():
    from trading.features import build_features

    df = flow_frame()
    df["buy_volume"] = 400.0
    df["sell_volume"] = 500.0
    df["signed_volume"] = -100.0 - (df.index % 10)
    df.loc[100, ["buy_volume", "sell_volume"]] = [1.0, 2.0]
    df.loc[100, "signed_volume"] = -1.0

    rows = build_features(df)
    assert pd.notna(rows.loc[99, "flow_delta_z"])
    assert pd.isna(rows.loc[119, "flow_delta_z"])
    assert pd.isna(rows.loc[119, "flow_cvd_ratio"])


def test_a_missing_bar_cannot_be_compressed_out_of_flow_windows():
    from trading.features import build_features

    df = flow_frame()
    df["buy_volume"] = 400.0
    df["sell_volume"] = 500.0 + (df.index % 10)
    df["signed_volume"] = df["buy_volume"] - df["sell_volume"]
    df.index = pd.date_range("2026-01-01", periods=len(df), freq="1h", tz="UTC")
    rows = build_features(df.drop(df.index[105]))
    assert pd.notna(rows.iloc[99]["flow_delta_z"])
    assert pd.isna(rows.iloc[-1]["flow_delta_z"])
    assert pd.isna(rows.iloc[-1]["flow_cvd_ratio"])


@pytest.mark.asyncio
async def test_collector_keeps_trade_prints_that_share_a_transaction_hash(monkeypatch):
    import importlib.util
    import json
    from pathlib import Path

    script = Path(__file__).resolve().parents[2] / "scripts" / "collect_trad_asset_quant.py"
    spec = importlib.util.spec_from_file_location("trad_asset_collector_test", script)
    collector = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(collector)
    first = {"coin": "xyz:GOLD", "time": 1_800_000_000_000, "side": "B",
             "px": "100", "sz": "2", "hash": "same-tx", "tid": 9}
    second = {**first, "tid": 10, "side": "A"}

    class Connection:
        async def __aenter__(self):
            self.messages = iter([json.dumps({"channel": "trades", "data": [first, first, second]})])
            return self

        async def __aexit__(self, *_):
            pass

        async def send(self, _):
            pass

        async def recv(self):
            message = next(self.messages, None)
            if message is not None:
                return message
            import asyncio
            await asyncio.sleep(2)
            raise AssertionError("collect_flow should stop at its deadline")

    stored = []
    monkeypatch.setattr(collector.websockets, "connect", lambda *a, **kw: Connection())
    monkeypatch.setattr(collector, "upsert_orderflow_events", lambda _, __, rows, **kw: stored.extend(rows))
    buckets = await collector.collect_flow("xyz:GOLD", 0.2, session=object())
    bucket = next(iter(buckets.values()))
    assert (bucket["trades"], bucket["buy_volume"], bucket["sell_volume"]) == (2, 2.0, 2.0)
    assert [event["event_key"] for event in stored] == [
        "1800000000000000000:9", "1800000000000000000:10",
    ]


@pytest.mark.asyncio
async def test_collector_reconnects_without_backfilling_the_gap(monkeypatch):
    import asyncio
    import importlib.util
    import json
    from pathlib import Path

    script = Path(__file__).resolve().parents[2] / "scripts" / "collect_trad_asset_quant.py"
    spec = importlib.util.spec_from_file_location("trad_asset_collector_reconnect_test", script)
    collector = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(collector)

    def trade(tid):
        return {"coin": "xyz:GOLD", "time": 1_800_000_000_000, "side": "B",
                "px": "100", "sz": "1", "tid": tid}

    class FirstConnection:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            pass

        async def send(self, _):
            pass

        async def recv(self):
            raise OSError("network dropped")

    class SecondConnection:
        def __init__(self):
            self.messages = iter([json.dumps({"channel": "trades", "data": [trade(11)]})])

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            pass

        async def send(self, _):
            pass

        async def recv(self):
            message = next(self.messages, None)
            if message is not None:
                return message
            await asyncio.sleep(1)
            raise AssertionError("collect_flow should stop at its deadline")

    connections = iter([FirstConnection(), SecondConnection()])
    monkeypatch.setattr(collector.websockets, "connect", lambda *a, **kw: next(connections))
    stored = []
    monkeypatch.setattr(collector, "upsert_orderflow_events", lambda _, __, rows, **kw: stored.extend(rows))

    buckets = await collector.collect_flow("xyz:GOLD", 0.2, session=object(), reconnect_delay=0.01)
    assert next(iter(buckets.values()))["trades"] == 1
    assert [event["event_key"] for event in stored] == ["1800000000000000000:11"]


def test_live_frame_carries_signed_trade_and_quote_flow():
    from trading.desk.frame import IncrementalFrame

    hour_ns = 3_600_000_000_000
    events = []
    frame = IncrementalFrame(interval_ns=hour_ns, flow_event_writer=events.append,
                             flow_writer=lambda ts, row: (3, 11.0),
                             enrich=lambda _: {"buy_volume": 20.0, "signed_volume": 18.0})
    open_ns = 1_800_000_000_000_000_000 // hour_ns * hour_ns
    frame.add_trade_flow(open_ns + 1, 7.0, True, price=100.0, event_key="42")
    frame.add_trade_flow(open_ns + 1, 7.0, True, price=100.0, event_key="42")
    frame.add_trade_flow(open_ns + 2, 2.0, False, price=100.0, event_key="42")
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
    assert row["trade_count"] == 3  # venue count, not the two observed prints
    assert row["signed_coverage"] == pytest.approx(9 / 11)
    assert row["book_samples"] == 1
    assert row["book_spread_bps"] > 0
    assert len(events) == 2
    # Late prints remain available as raw evidence, but never rewrite a decision bar.
    frame.add_trade_flow(open_ns + 3, 1.0, True, price=100.0, event_key="43")
    assert len(events) == 3 and not frame._flow_buckets
    assert frame.frame().iloc[-1]["signed_volume"] == 5.0


def test_desk_persists_official_candle_and_count_for_tape_reconciliation(tmp_path, monkeypatch):
    from trading.desk import hyperliquid

    opened = pd.Timestamp("2026-01-01", tz="UTC")
    official = {
        "open_time": opened.to_pydatetime(), "open": 100.0, "high": 101.0,
        "low": 99.0, "close": 100.5, "volume": 3.0, "trade_count": 2,
    }
    monkeypatch.setattr(hyperliquid, "closed_candles", lambda *_: [official])
    db = f"sqlite:///{tmp_path}/research.db"
    writer = hyperliquid.make_orderflow_writer("xyz:GOLD", "1h", db)
    assert writer(opened, {
        "volume": 2.0, "trade_count": 1, "buy_volume": 2.0, "sell_volume": 0.0, "signed_volume": 2.0,
    }) == (2, 3.0)

    engine = make_engine(db)
    with make_session_factory(engine)() as session:
        assert session.scalar(select(Candle)).volume == 3.0
        flow = session.scalar(select(OrderFlowBar))
        assert (flow.volume, flow.trade_count, flow.signed_volume) == (3.0, 2, 2.0)
        assert flow.signed_coverage == pytest.approx(2 / 3)
    engine.dispose()


def test_repair_only_fills_closed_fully_signed_certified_gaps(tmp_path, capsys):
    from trading.research import main

    meta = dict(venue="hyperliquid", instrument_type="perp")
    opened = dt.datetime(2024, 1, 1)
    with session_for(tmp_path) as session:
        for hour, scenario in enumerate(("good", "missing_side", "bad_count", "bad_volume", "partial", "future")):
            at = opened + dt.timedelta(hours=hour)
            if scenario == "future":
                at = at.replace(year=2099)
            candle = dict(open_time=at, open=100., high=101., low=99., close=100., volume=3.)
            upsert_candles(session, "xyz:GOLD", "1h", [candle], **meta)
            bar = dict(open_time=at, volume=4. if scenario == "bad_volume" else 3.,
                       trade_count=3 if scenario == "bad_count" else 2)
            if scenario == "partial":
                bar["buy_volume"] = 0.5
            upsert_orderflow_bars(session, "xyz:GOLD", "1h", [bar], **meta)
            ns = pd.Timestamp(at).value
            upsert_orderflow_events(session, "xyz:GOLD", [
                dict(ts_event=ns, price=100., size=2., side="buyer", event_key=f"{hour}-a"),
                dict(ts_event=ns + 1, price=100., size=1., event_key=f"{hour}-b",
                     side=None if scenario == "missing_side" else "seller"),
            ], **meta)
        session.commit()

    args = ["repair-orderflow-signed", "--symbol", "xyz:GOLD", "--db", str(tmp_path / "research.db")]
    assert main([*args, "--dry-run"]) == 0
    preview = json.loads(capsys.readouterr().out)
    assert (preview["candidates"], preview["would_repair"], preview["repaired"]) == (4, 1, 0)
    assert main(args) == 0
    assert json.loads(capsys.readouterr().out)["repaired"] == 1
    assert main(args) == 0
    assert json.loads(capsys.readouterr().out)["repaired"] == 0
    with session_for(tmp_path) as session:
        good, *others = session.scalars(select(OrderFlowBar).order_by(OrderFlowBar.open_time))
        assert (good.buy_volume, good.sell_volume, good.signed_volume, good.signed_coverage) == (2., 1., 1., 1.)
        assert good.source == "hyperliquid_certified:trades"
        assert all(row.signed_volume is None for row in others)
        assert others[3].buy_volume == 0.5


def test_execution_tape_is_idempotent_and_certifies_exact_bars(tmp_path, capsys):

    from trading.research import main

    session = session_for(tmp_path)
    opened = dt.datetime(2026, 1, 1, 0)
    start_ns = int(pd.Timestamp(opened, tz="UTC").value)
    hour_ns = 3_600_000_000_000
    upsert_candles(
        session, "xyz:GOLD", "1h",
        [{
            "open_time": opened + dt.timedelta(hours=hour), "open": 100.0, "high": 101.0,
            "low": 99.0, "close": 100.0, "volume": 3.0,
        } for hour in range(2)],
        venue="hyperliquid", instrument_type="perp",
    )
    upsert_orderflow_bars(
        session, "xyz:GOLD", "1h",
        [{"open_time": opened, "volume": 3.0, "trade_count": 2, "source": "hyperliquid_candles"}],
        venue="hyperliquid", instrument_type="perp",
    )
    rows = [
        {"ts_event": start_ns + 1, "price": 100.0, "size": 1.0, "side": "buyer", "event_key": "t-1"},
        {"ts_event": start_ns + 2, "price": 100.0, "size": 2.0, "side": "seller", "event_key": "t-2"},
    ]
    assert upsert_orderflow_events(session, "xyz:GOLD", rows, venue="hyperliquid", instrument_type="perp") == 2
    assert upsert_orderflow_events(session, "xyz:GOLD", rows, venue="hyperliquid", instrument_type="perp") == 0

    stored = load_orderflow_events_df(
        session, "xyz:GOLD", venue="hyperliquid", start_ns=start_ns, end_ns=start_ns + hour_ns
    )
    assert list(stored["event_key"]) == ["t-1", "t-2"]
    result = certify_orderflow_event_tape(
        session, "xyz:GOLD", "1h", venue="hyperliquid",
        start_ns=start_ns, end_ns=start_ns + hour_ns,
    )
    assert result["certified"] is True
    assert result["certified_bars"] == 1
    assert result["events"] == 2
    args = ["certify-tradflow-tape", "--symbol", "xyz:GOLD", "--db", str(tmp_path / "research.db"),
            "--start", "2026-01-01T00:00:00Z"]
    assert main([*args, "--end", "2026-01-01T01:00:00Z"]) == 0
    assert json.loads(capsys.readouterr().out)["certified_bars"] == 1
    assert main([*args, "--end", "2026-01-01T02:00:00Z"]) == 1
    assert not json.loads(capsys.readouterr().out)["certified"]
    misaligned = certify_orderflow_event_tape(
        session, "xyz:GOLD", "1h", venue="hyperliquid",
        start_ns=start_ns, end_ns=start_ns + hour_ns + 1,
    )
    assert not misaligned["certified"]
    assert "align to whole bars" in misaligned["reason"]
    session.execute(update(Candle).where(Candle.open_time == opened).values(volume=3.5))
    volume_mismatch = certify_orderflow_event_tape(
        session, "xyz:GOLD", "1h", venue="hyperliquid",
        start_ns=start_ns, end_ns=start_ns + hour_ns,
    )
    assert not volume_mismatch["certified"]
    assert "trade volume" in volume_mismatch["reason"]
    session.execute(update(Candle).where(Candle.open_time == opened).values(volume=3.0))

    # One duplicated venue message is idempotent, but a missing raw fill changes
    # the certified count and must keep the tape unusable for exact validation.
    result = certify_orderflow_event_tape(
        session, "xyz:GOLD", "1h", venue="hyperliquid",
        start_ns=start_ns, end_ns=start_ns + 2 * hour_ns,
    )
    assert result["certified"] is False
    assert "complete grid" in result["reason"]

    upsert_orderflow_bars(
        session, "xyz:GOLD", "1h",
        [{"open_time": opened + dt.timedelta(hours=1), "volume": 1.0, "trade_count": 1}],
        venue="hyperliquid", instrument_type="perp",
    )
    result = certify_orderflow_event_tape(
        session, "xyz:GOLD", "1h", venue="hyperliquid",
        start_ns=start_ns, end_ns=start_ns + 2 * hour_ns,
    )
    assert result["certified"] is False
    assert result["bars"] == 2 and result["certified_bars"] == 1
    session.close()


def test_research_loads_only_a_certified_tick_tape(tmp_path):
    session = session_for(tmp_path)
    opened = dt.datetime(2026, 1, 1, 0)
    start_ns = int(pd.Timestamp(opened, tz="UTC").value)
    hour_ns = 3_600_000_000_000
    upsert_candles(
        session, "xyz:GOLD", "1h",
        [{"open_time": opened, "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0, "volume": 3.0}],
        venue="hyperliquid", instrument_type="perp",
    )
    upsert_orderflow_bars(
        session, "xyz:GOLD", "1h",
        [{"open_time": opened, "volume": 3.0, "trade_count": 2}],
        venue="hyperliquid", instrument_type="perp",
    )
    upsert_orderflow_events(
        session, "xyz:GOLD",
        [
            {"ts_event": start_ns + 1, "price": 100.0, "size": 1.0, "side": "buyer", "event_key": "t-1"},
            {"ts_event": start_ns + 2, "price": 100.0, "size": 2.0, "side": "seller", "event_key": "t-2"},
        ],
        venue="hyperliquid", instrument_type="perp",
    )
    session.close()

    from trading.research import load_certified_tick_tape

    db = f"sqlite:///{tmp_path}/research.db"
    events, certification = load_certified_tick_tape(
        db, "xyz:GOLD", "1h", "hyperliquid", start_ns, start_ns + hour_ns
    )
    assert certification["certified"] is True
    assert events is not None and len(events) == 2

    events, certification = load_certified_tick_tape(
        db, "xyz:GOLD", "1h", "hyperliquid", start_ns, start_ns + 2 * hour_ns
    )
    assert events is None
    assert certification["certified"] is False


def test_live_frame_writes_raw_tick_before_aggregating_it():
    from trading.desk.frame import IncrementalFrame

    written = []
    flushed = []

    def write(event):
        written.append(event)

    write.flush = lambda: flushed.append(len(written))
    hour_ns = 3_600_000_000_000
    frame = IncrementalFrame(interval_ns=hour_ns, flow_event_writer=write)
    open_ns = 1_800_000_000_000_000_000 // hour_ns * hour_ns
    frame.add_trade_flow(open_ns + 1, 7.0, True, price=100.5, event_key="t-1")

    assert written == [{
        "ts_event": open_ns + 1,
        "event_type": "trade",
        "price": 100.5,
        "size": 7.0,
        "side": "buyer",
        "event_key": "t-1",
        "source": "hyperliquid_live:trades",
    }]

    class Bar:
        open = high = close = 100.5
        low = 100.0
        volume = 7.0
        ts_event = open_ns

    frame.on_bar_close(Bar())
    assert flushed == [1]


def test_trade_intensity_measures_bursts_not_the_clock():
    import numpy as np

    from trading.features import build_features

    index = pd.date_range("2026-10-05", periods=24 * 7 * 6, freq="1h", tz="UTC")
    jitter = np.random.default_rng(7).normal(1.0, 0.05, len(index))
    session = np.where(np.isin(index.hour, (13, 14, 15)), 4000.0, 1000.0)
    counts = session * jitter
    burst = len(index) - 20  # a 04:00 bar, far from the daily session peak
    assert index[burst].hour == 4
    counts[burst] *= 4
    frame = pd.DataFrame(
        {"open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0, "volume": 1000.0,
         "trade_count": counts, "asset_class": "precious_metal"},
        index=index,
    )
    z = build_features(frame)["trade_intensity_z"]
    last_week = z.iloc[-24 * 7:]
    assert z.iloc[burst] > 3
    # the daily session peak is four times the overnight count, yet it is ordinary
    assert abs(last_week[np.isin(last_week.index.hour, (13, 14, 15))].mean()) < 0.5


def test_macro_z_score_is_measured_per_release_not_per_hour():
    import numpy as np

    from trading.quant_features import add_quant_features

    index = pd.date_range("2026-10-05", periods=24 * 45, freq="1h", tz="UTC")
    daily = np.cumsum(np.random.default_rng(3).normal(0.0, 0.05, 30))
    values = np.repeat(daily, 24)
    # the series stops updating after 30 releases
    series = np.concatenate([values, np.full(len(index) - len(values), values[-1])])
    frame = pd.DataFrame(
        {"open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0, "volume": 1000.0, "macro_real_10y": series},
        index=index,
    )
    z = add_quant_features(frame)["macro_real_10y_z96"]
    assert z.iloc[: 24 * 10].isna().all()  # fewer than ten releases is no opinion
    day = z.iloc[24 * 20: 24 * 21]
    assert day.notna().all() and day.nunique() == 1
    assert z.iloc[24 * 29 + 192 + 1:].isna().all()  # a stale series lapses


def test_macro_veto_is_equally_strict_for_metals_and_indices():
    bot = TradAssetOrderFlow()
    adverse_index = {"macro_real_10y_z96": 1.0, "macro_dollar_z96": 1.0, "macro_hy_oas_z96": 1.0, "vol_vix_z96": 1.0}
    adverse_metal = {**adverse_index, "macro_hy_oas_z96": -1.0, "vol_vix_z96": -1.0, "asset_class": "precious_metal"}
    assert bot._macro_alignment(adverse_index, "long") == -1.0
    assert bot._macro_alignment(adverse_metal, "long") == -1.0


def test_certification_exempts_only_liquidation_evidenced_escapes(tmp_path):
    """Hyperliquid candles exclude liquidation prints from high/low but count
    them in count/volume, so a complete tape can escape the candle range only
    through prints carrying liquidation evidence."""
    session = session_for(tmp_path)
    opened = dt.datetime(2026, 1, 1, 0)
    start_ns = int(pd.Timestamp(opened, tz="UTC").value)
    hour_ns = 3_600_000_000_000
    upsert_candles(
        session, "xyz:GOLD", "1h",
        [{"open_time": opened, "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0, "volume": 3.0}],
        venue="hyperliquid", instrument_type="perp",
    )
    upsert_orderflow_bars(
        session, "xyz:GOLD", "1h",
        [{"open_time": opened, "volume": 3.0, "trade_count": 2, "source": "hyperliquid_candles"}],
        venue="hyperliquid", instrument_type="perp",
    )

    def certify():
        return certify_orderflow_event_tape(
            session, "xyz:GOLD", "1h", venue="hyperliquid",
            start_ns=start_ns, end_ns=start_ns + hour_ns,
        )

    # escaping print without liquidation evidence fails the bar
    rows = [
        {"ts_event": start_ns + 1, "price": 100.0, "size": 2.0, "side": "buyer", "event_key": "t-1"},
        {"ts_event": start_ns + 2, "price": 98.0, "size": 1.0, "side": "seller", "event_key": "t-2"},
    ]
    assert upsert_orderflow_events(session, "xyz:GOLD", rows, venue="hyperliquid", instrument_type="perp") == 2
    result = certify()
    assert result["certified"] is False
    assert "escape the official candle range" in result["reason"]
    assert "liquidation_exempt_bars" not in result

    # explicit non-liquidation evidence does not exempt either
    session.execute(text("DELETE FROM orderflow_events"))
    session.commit()
    rows[1]["is_liquidation"] = False
    upsert_orderflow_events(session, "xyz:GOLD", rows, venue="hyperliquid", instrument_type="perp")
    assert certify()["certified"] is False

    # liquidation-evidenced escape passes, exactly accounted
    session.execute(text("DELETE FROM orderflow_events"))
    session.commit()
    rows[1]["is_liquidation"] = True
    upsert_orderflow_events(session, "xyz:GOLD", rows, venue="hyperliquid", instrument_type="perp")
    result = certify()
    assert result["certified"] is True
    assert result["liquidation_exempt_bars"] == 1
    assert result["liquidation_exempt_prints"] == 1

    # one unflagged escape among liquidation ones still fails
    session.execute(text("DELETE FROM orderflow_events"))
    session.commit()
    rows.append({"ts_event": start_ns + 3, "price": 97.5, "size": 0.0, "side": "seller", "event_key": "t-3"})
    rows[2]["size"] = 0.5
    rows[0]["size"] = 1.5
    session.execute(text("UPDATE candles SET volume=3.0 WHERE symbol='xyz:GOLD'"))
    upsert_orderflow_events(session, "xyz:GOLD", rows, venue="hyperliquid", instrument_type="perp")
    session.execute(
        update(OrderFlowBar).where(OrderFlowBar.open_time == opened).values(trade_count=3, volume=3.0)
    )
    result = certify()
    assert result["certified"] is False
    assert "escape the official candle range" in result["reason"]
    session.close()


def test_archive_reconstruction_signs_taker_and_carries_liquidation():
    from scripts.stage_xyz_fills_archive import reconstruct_events

    frame = pd.DataFrame([
        # trade 100: taker bought -> buyer-initiated; not a liquidation
        {"coin": "xyz:GOLD", "price": 100.0, "size": 1.0, "side": "buy",
         "timestamp": pd.Timestamp("2026-11-14 00:00:01", tz="UTC"), "trade_id": 100, "crossed": True, "is_liquidation": False},
        {"coin": "xyz:GOLD", "price": 100.0, "size": 1.0, "side": "sell",
         "timestamp": pd.Timestamp("2026-11-14 00:00:01", tz="UTC"), "trade_id": 100, "crossed": False, "is_liquidation": False},
        # trade 101: taker sold; the maker fill was a forced liquidation -> evidence attaches
        {"coin": "xyz:GOLD", "price": 99.0, "size": 2.0, "side": "buy",
         "timestamp": pd.Timestamp("2026-11-14 00:00:02", tz="UTC"), "trade_id": 101, "crossed": False, "is_liquidation": True},
        {"coin": "xyz:GOLD", "price": 99.0, "size": 2.0, "side": "sell",
         "timestamp": pd.Timestamp("2026-11-14 00:00:02", tz="UTC"), "trade_id": 101, "crossed": True, "is_liquidation": False},
        # another market must be ignored for this symbol
        {"coin": "xyz:SILVER", "price": 50.0, "size": 9.0, "side": "buy",
         "timestamp": pd.Timestamp("2026-11-14 00:00:03", tz="UTC"), "trade_id": 102, "crossed": True, "is_liquidation": False},
    ])
    events = reconstruct_events(frame, "xyz:GOLD")
    assert len(events) == 2
    assert events[0]["side"] == "buyer" and events[0]["is_liquidation"] is False
    assert events[1]["side"] == "seller" and events[1]["is_liquidation"] is True
    assert events[0]["event_key"].endswith(":100")
    assert events[0]["price"] == 100.0 and events[1]["size"] == 2.0

    broken = pd.concat([frame, frame[frame["trade_id"] == 100].head(1)])
    with pytest.raises(ValueError, match="archive structure violated"):
        reconstruct_events(broken, "xyz:GOLD")
