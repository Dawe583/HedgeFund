import datetime as dt
import math
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import httpx
import pandas as pd
import pytest

from trading.backtest.engine import BTConfig, Signal
from trading.funding import attach_funding, funding_coverage_issue, funding_schedule
from trading.kernel import TIMEFRAME_NS, run_kernel_backtest
from trading.research import clip_certifiable_window, join_funding, validate_core

_DAY = pd.Timedelta(days=1)
_HOUR = pd.Timedelta(hours=1)


@pytest.mark.asyncio
@pytest.mark.parametrize("first_page", [999, 1000])
async def test_realized_funding_requests_keep_a_fixed_cutoff_and_preserve_precision(monkeypatch, first_page):
    from trading.feeds import binance_futures

    floor = 1_767_225_600_000
    end = floor + 1_000
    seen = []

    def respond(request):
        seen.append(dict(request.url.params))
        start = int(request.url.params["startTime"])
        count = first_page if start == floor else 1
        return httpx.Response(200, json=[
            {"symbol": "BTCUSDT", "fundingTime": ts,
             "fundingRate": "-0.00001234", "markPrice": "101.23"}
            for ts in range(start, min(start + count, end + 1))
        ])

    client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    monkeypatch.setattr(binance_futures.httpx, "AsyncClient", lambda **_: client)
    rows = await binance_futures.fetch_funding_settlements("btcusdt", floor, end)
    starts = [floor, *range(floor + first_page, end + 1)]
    assert [(p["startTime"], p["endTime"]) for p in seen] == [(str(start), str(end)) for start in starts]
    assert len(rows) == 1_001
    assert rows[-1]["funding_time"] == dt.datetime.fromtimestamp(end / 1000, dt.UTC)
    assert rows[-1]["rate"] == -0.00001234
    assert rows[-1]["mark_price"] == 101.23


@pytest.mark.asyncio
async def test_realized_funding_keeps_rates_without_historical_marks(monkeypatch):
    from trading.feeds import binance_futures

    floor = 1_767_225_600_000
    next_settlement = floor + 8 * 3_600_000
    raw = {"symbol": "BTCUSDT", "fundingRate": "0.0001"}
    transport = httpx.MockTransport(lambda _: httpx.Response(200, json=[
        dict(raw, fundingTime=floor, markPrice=""),
        dict(raw, fundingTime=next_settlement, markPrice="101.23"),
    ]))
    client = httpx.AsyncClient(transport=transport)
    monkeypatch.setattr(binance_futures.httpx, "AsyncClient", lambda **_: client)
    rows = await binance_futures.fetch_funding_settlements("BTCUSDT", floor, next_settlement)
    assert [r["mark_price"] for r in rows] == [0.0, 101.23]
    assert [r["rate"] for r in rows] == [0.0001, 0.0001]


@pytest.mark.asyncio
@pytest.mark.parametrize("override", [
    {"markPrice": "0"}, {"fundingRate": "NaN"}, {"symbol": "ETHUSDT"},
    {"fundingTime": 1_767_225_600_002},
])
async def test_realized_funding_rejects_unusable_venue_rows(monkeypatch, override):
    from trading.feeds import binance_futures

    floor = 1_767_225_600_000
    row = {"symbol": "BTCUSDT", "fundingTime": floor, "fundingRate": "0.0001", "markPrice": "101.23"}
    transport = httpx.MockTransport(lambda _: httpx.Response(200, json=[dict(row, **override)]))
    client = httpx.AsyncClient(transport=transport)
    monkeypatch.setattr(binance_futures.httpx, "AsyncClient", lambda **_: client)
    with pytest.raises(ValueError, match="funding settlement"):
        await binance_futures.fetch_funding_settlements("BTCUSDT", floor, floor + 1)


def test_funding_import_counts_only_new_rows_without_overwriting(tmp_path):
    from sqlalchemy import select

    from trading.models import FundingRate, init_schema, make_engine, make_session_factory
    from trading.storage import upsert_funding_rates

    engine = make_engine(f"sqlite:///{tmp_path}/funding.db")
    init_schema(engine)
    row = {"funding_time": dt.datetime(2026, 1, 1, tzinfo=dt.UTC), "rate": 0.0001, "mark_price": 100.0}
    factory = make_session_factory(engine)
    start = Barrier(2)

    def import_row(_):
        with factory() as db:
            start.wait(timeout=5)
            return upsert_funding_rates(db, "BTCUSDT", [row, row], venue="binance-usdm")

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(import_row, range(2))) == [0, 1]
    with factory() as db:
        assert upsert_funding_rates(db, "BTCUSDT", [dict(row, rate=0.001)], venue="binance-usdm") == 0
        assert db.scalar(select(FundingRate.rate)) == row["rate"]


def _candles(days):
    index = pd.date_range("2025-01-01", periods=days, freq="1D", tz="UTC").as_unit("us")
    return pd.DataFrame({"open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0,
                         "volume": 1000.0, "atr_pct": 0.01}, index=index)


def _attach(frame, events):
    tape = pd.DataFrame(events, columns=["funding_time", "rate", "mark_price"]).set_index("funding_time")
    return attach_funding(frame, tape, TIMEFRAME_NS["1d"])


@pytest.mark.parametrize("mark", [110.0, 0.0])
def test_pre_certification_funding_cannot_break_the_marked_window(tmp_path, mark):
    from trading.models import init_schema, make_engine, make_session_factory
    from trading.storage import upsert_funding_rates

    db_url = f"sqlite:///{tmp_path}/research.db"
    cutoff = pd.Timestamp("2023-11-01", tz="UTC")
    times = pd.date_range(cutoff - _DAY, cutoff + 2 * _DAY, freq="8h")
    engine = make_engine(db_url)
    init_schema(engine)
    with make_session_factory(engine)() as db:
        upsert_funding_rates(db, "BTCUSDT", [
            {"funding_time": t.to_pydatetime(), "rate": 0.001, "mark_price": 0.0 if t < cutoff else mark}
            for t in times
        ], venue="binance-usdm")
    engine.dispose()
    frame = _candles(3).set_axis(pd.date_range(cutoff - _DAY, periods=3, freq="1D"))
    frame.attrs.update(venue="binance-usdm", instrument_type="perp")

    if not mark:
        with pytest.raises(ValueError, match="positive marks"):
            join_funding(frame.loc[cutoff:], db_url, "BTCUSDT", "1d")
        return

    attached = join_funding(frame, db_url, "BTCUSDT", "1d")
    assert [event[0] for event in funding_schedule(attached)] == [t.value for t in times if t >= cutoff]
    joined, clipped = clip_certifiable_window(attached)
    assert clipped and joined.index[0] == cutoff
    schedule = funding_schedule(joined)
    assert [event[0] for event in schedule] == [t.value for t in times if t > cutoff]
    assert funding_coverage_issue(joined, schedule, TIMEFRAME_NS["1d"]) is None


def test_funding_coverage_checks_exact_events_in_the_measured_window():
    frame = _candles(3)
    frame.attrs["instrument_type"] = "perp"
    end = frame.index[-1] + _DAY
    # An exchange print may arrive a few milliseconds after a nominal slot.
    times = list(pd.date_range(frame.index[0] + 8 * _HOUR, end, freq="8h").as_unit("ns"))
    times[2] += pd.Timedelta(milliseconds=2)
    joined = _attach(frame, [(t, 0.001, 110.0) for t in times])
    schedule = funding_schedule(joined)
    assert [event[0] for event in schedule] == [t.value for t in times]
    assert funding_coverage_issue(joined, schedule, TIMEFRAME_NS["1d"]) is None
    late = _attach(frame, [(t, 0.001, 110.0) for t in times[3:]])
    missing = _attach(frame, [(t, 0.001, 110.0) for t in times if t != times[4]])
    assert funding_coverage_issue(late, funding_schedule(late), TIMEFRAME_NS["1d"])
    assert funding_coverage_issue(missing, funding_schedule(missing), TIMEFRAME_NS["1d"])


@pytest.mark.parametrize("side, sign", [("long", -1), ("short", 1)])
def test_funding_cash_at_settlement_and_trade_pnl_share_one_accounting(side, sign):
    class OneTrade:
        def signal(self, i, df):
            if i == 20:
                return Signal(side=side, confidence=0.9, stop_atr=10.0, tp_rr=10.0)
            if i == 23:
                return Signal(side="flat")
            return None

    frame = _candles(28)
    cfg = BTConfig(fee_pct=0.0)
    base = run_kernel_backtest(frame, OneTrade(), cfg, "1d")
    entry, = base.trades
    opened = entry["entry_time"] + _DAY
    closed = entry["exit_time"] + _DAY
    funded = _attach(frame, [
        (opened, 0.1, 100.0),  # exact tie: settle before the entry
        (opened + 8 * _HOUR, 0.001, 110.0),
        (opened + 16 * _HOUR, 0.002, 120.0),
        (closed, -0.001, 130.0),  # exact tie: settle before the exit
        (closed + 8 * _HOUR, 0.1, 100.0),
    ])
    result = run_kernel_backtest(funded, OneTrade(), cfg, "1d")
    trade, = result.trades
    early = sign * entry["qty"] * (0.001 * 110 + 0.002 * 120)
    total = early + sign * entry["qty"] * (-0.001 * 130)
    assert trade["funding_pnl"] == pytest.approx(total)
    assert trade["pnl"] - entry["pnl"] == pytest.approx(total)
    assert (result.equity - base.equity).iloc[entry["entry_bar"] + 1] == pytest.approx(early)
    assert result.equity.iloc[-1] == pytest.approx(cfg.initial_equity + trade["pnl"])
    assert math.isfinite(result.metrics["sharpe"])


def test_daily_stop_with_same_bar_settlement_is_not_certifiable():
    class EnterOnce:
        def signal(self, i, df):
            return Signal(side="long", confidence=0.9) if i == 20 else None

    frame = _candles(27)
    frame.attrs.update(instrument_type="perp", venue="binance-usdm")
    frame.loc[frame.index[23], "low"] = 85.0
    times = pd.date_range(frame.index[0] + 8 * _HOUR, frame.index[-1] + _DAY, freq="8h")
    funded = _attach(frame, [(t, 0.001, 100.0) for t in times])
    result = validate_core(EnterOnce(), "test", "BTCUSDT", "1d", "sqlite:///:memory:", df=funded)
    assert result["result"].trades[0]["reason"] == "stop"
    assert result["verdict"] == "untestable"
    assert result["validation_payload"]["funding"]["funding_ambiguous_exits"] == 1


def test_fundingcarry_injected_regime_matches_the_backward_scan_exactly():
    from trading.bots.funding_carry_bot import FundingCarry

    index = pd.date_range("2025-01-01", periods=96, freq="1h", tz="UTC").as_unit("us")
    frame = pd.DataFrame(
        {"open": 100.0, "high": 102.0, "low": 98.0,
         "close": [100.0 + ((pos * 37) % 19) * 0.17 for pos in range(len(index))],
         "volume": 1000.0, "atr_pct": 0.01},
        index=index,
    )
    rates = [0.00011, -0.00002, 0.00008, 0.00013, -0.00004, 0.00007,
             0.00009, -0.00001, 0.00012, 0.00003, -0.00005, 0.0001]
    times = pd.date_range(index[0] + 2 * _HOUR, periods=len(rates), freq="8h")
    attached = _attach(frame, [(t, rate, 100.0) for t, rate in zip(times, rates, strict=True)])
    bot = FundingCarry(entry_dev=0.01)
    injected = bot.inject_frame(attached, "BTCUSDT")

    assert bot.regime_column in injected
    assert bot.dev_z_column in injected
    for i in range(len(frame)):
        expected = bot._regime(attached.iloc[: i + 1])
        actual = bot._regime(injected.iloc[: i + 1], i)
        if expected is None:
            assert actual is None
        else:
            assert actual == expected
        plain = bot.signal(i, attached.iloc[: i + 1])
        fast = bot.signal(i, injected.iloc[: i + 1])
        assert (plain is None) == (fast is None)
        if plain is not None:
            assert (fast.side, fast.confidence, fast.stop_atr, fast.tp_rr) == (
                plain.side, plain.confidence, plain.stop_atr, plain.tp_rr,
            )


def test_funding_injection_happens_after_certifiable_window_clipping():
    from trading.research import CERTIFIABLE_FUNDING_START

    class Probe:
        inject_after_funding = True

        def __init__(self):
            self.injected_len = None
            self.injected_start = None

        def inject_frame(self, df, symbol):
            self.injected_len = len(df)
            self.injected_start = df.index[0]
            return df

        def signal(self, i, df):
            return None

    index = pd.date_range(CERTIFIABLE_FUNDING_START - 2 * _DAY, periods=7, freq="1D", tz="UTC").as_unit("us")
    frame = pd.DataFrame(
        {"open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0,
         "volume": 1000.0, "atr_pct": 0.01},
        index=index,
    )
    times = pd.date_range(index[0] + 8 * _HOUR, index[-1] + _DAY, freq="8h")
    funded = _attach(frame, [(t, 0.001, 100.0) for t in times])
    probe = Probe()
    validate_core(probe, "test", "BTCUSDT", "1d", "sqlite:///:memory:", df=funded)

    expected = int((index >= CERTIFIABLE_FUNDING_START).sum())
    assert probe.injected_len == expected
    assert probe.injected_start == CERTIFIABLE_FUNDING_START


def test_join_funding_never_mixes_venues_for_one_symbol(tmp_path):
    from trading.models import init_schema, make_engine, make_session_factory
    from trading.storage import upsert_funding_rates

    db_url = f"sqlite:///{tmp_path}/research.db"
    engine = make_engine(db_url)
    init_schema(engine)
    start = pd.Timestamp("2026-01-01", tz="UTC")
    times = pd.date_range(start, periods=4, freq="8h")
    rows = [
        {"funding_time": t.to_pydatetime(), "rate": 0.0, "mark_price": 100.0}
        for t in times
    ]
    with make_session_factory(engine)() as db:
        upsert_funding_rates(db, "BTCUSDT", [dict(row, rate=0.001) for row in rows], venue="binance-usdm")
        upsert_funding_rates(db, "BTCUSDT", [dict(row, rate=-0.002) for row in rows], venue="hyperliquid")
    engine.dispose()

    frame = _candles(2).set_axis(pd.date_range(start, periods=2, freq="1D"))
    frame.attrs.update(instrument_type="perp")
    for venue, expected in (("binance-usdm", 0.001), ("hyperliquid", -0.002)):
        frame.attrs["venue"] = venue
        joined = join_funding(frame, db_url, "BTCUSDT", "1d")
        rates = {event[1] for event in funding_schedule(joined)}
        assert rates == {expected}


def test_legacy_funding_rows_gain_venue_and_unique_key(tmp_path):
    from sqlalchemy import text

    from trading.models import init_schema, make_engine

    engine = make_engine(f"sqlite:///{tmp_path}/legacy.db")
    with engine.begin() as conn:
        conn.execute(text(
            "CREATE TABLE funding_rates (id INTEGER PRIMARY KEY, symbol VARCHAR(32), funding_time DATETIME, "
            "rate FLOAT, mark_price FLOAT)"
        ))
        conn.execute(text(
            "CREATE UNIQUE INDEX ix_funding_sym_time ON funding_rates (symbol, funding_time)"
        ))
        conn.execute(text(
            "INSERT INTO funding_rates (symbol, funding_time, rate, mark_price) VALUES "
            "('BTCUSDT', '2026-01-01 00:00:00', 0.001, 100.0), "
            "('xyz:GOLD', '2026-01-01 00:00:00', 0.001, 100.0)"
        ))
    init_schema(engine)
    with engine.connect() as conn:
        rows = dict(conn.execute(text("SELECT symbol, venue FROM funding_rates")).all())
        indexes = {row[1] for row in conn.execute(text("PRAGMA index_list(funding_rates)"))}
    engine.dispose()
    assert rows == {"BTCUSDT": "binance-usdm", "xyz:GOLD": "hyperliquid"}
    assert "ix_funding_sym_time" not in indexes
    assert "ix_funding_sym_venue_time" in indexes


def test_unmigrated_funding_store_reports_required_migration(tmp_path):
    import sqlite3

    from trading.research import ResearchSchemaMigrationRequired

    db = tmp_path / "legacy.db"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE funding_rates (symbol, funding_time, rate, mark_price)")
    frame = _candles(2)
    frame.attrs.update(instrument_type="perp", venue="binance-usdm")
    with pytest.raises(ResearchSchemaMigrationRequired, match="trading.research migrate"):
        join_funding(frame, f"sqlite:///{db}", "BTCUSDT", "1d")
