from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest

from trading.desk import hyperliquid as hl
from trading.desk import runner


def test_native_coin_preserves_exchange_case():
    assert hl.instrument_id("kPEPE") == "kPEPE-USD-PERP.HYPERLIQUID"


def test_backfill_requests_exact_hip3_name_and_keeps_only_closed_gap(monkeypatch):
    bar = {"s": "xyz:GOLD", "i": "1m", "o": "100", "h": "101", "l": "99", "c": "100", "v": "2"}
    post = Mock(return_value=httpx.Response(
        200, request=httpx.Request("POST", hl.INFO_URL),
        json=[dict(bar, t=ms) for ms in (180_000, 120_000, 0, 60_000, 120_000)],
    ))
    monkeypatch.setattr(hl.httpx, "post", post)
    rows = hl.make_backfill("xyz:GOLD", "1m")(0, 180_000_000_000)

    assert post.call_args.kwargs["json"] == {"type": "candleSnapshot", "req": {
        "coin": "xyz:GOLD", "interval": "1m", "startTime": 60_000, "endTime": 180_000,
    }}
    assert [row["open_time"] for row in rows] == [hl.EPOCH + seconds * 1000 * hl.MS for seconds in (60, 120)]


@pytest.mark.parametrize("changed", [{"s": "GOLD"}, {"i": "5m"}, {"t": 1}])
def test_candles_reject_wrong_instrument_interval_or_grid(monkeypatch, changed):
    response = httpx.Response(
        200, request=httpx.Request("POST", hl.INFO_URL),
        json=[{"s": "xyz:GOLD", "i": "1m", "t": 0} | changed],
    )
    monkeypatch.setattr(hl.httpx, "post", Mock(return_value=response))
    with pytest.raises(ValueError, match="identity or grid"):
        hl.closed_candles("xyz:GOLD", "1m", 0, 60_000)


def test_warmup_without_history_warns_and_boots_empty(monkeypatch, caplog):
    """A desk with no warm-up candles still boots, and says so.

    It used to raise, and this test used to pin that. c11e2f1 ("Add 24/7 market
    collection, funding and paper data strategy") replaced the refusal with a
    warning on purpose — a paper desk must come up when Hyperliquid's history
    is unavailable, and let the live feed fill the frame — but the test was not
    moved with it, so the suite kept asking for a raise nothing made. What is
    pinned here is the contract that replaced it: no rows, and one warning that
    names the instrument and the shortage rather than failing silently."""
    monkeypatch.setattr(hl, "closed_candles", lambda *args: [])
    with caplog.at_level("WARNING", logger="trading.desk.hyperliquid"):
        rows = hl.seed_history("xyz:UNKNOWN", "1h")

    assert rows == []
    assert any(
        "xyz:UNKNOWN" in record.getMessage() and "warm-up candles" in record.getMessage()
        for record in caplog.records
    ), "a boot with no history must say so, not just boot empty"


def test_hyperliquid_boot_has_only_public_data_and_usd_sandbox(monkeypatch):
    from nautilus_trader.adapters.hyperliquid.factories import HyperliquidLiveDataClientFactory
    from nautilus_trader.adapters.sandbox.config import SandboxExecutionClientConfig

    calls = Mock()
    monkeypatch.setattr(hl, "DeskNode", calls.desk)
    monkeypatch.setattr(hl.QuoteFeedBridge, "make", calls.quotes)
    specs = [SimpleNamespace(bot=str(i), symbol=coin, timeframe="1h") for i, coin in enumerate(
        ("xyz:SP500", "xyz:NVDA", "xyz:GOLD", "BTC"),
    )]
    calls.desk.return_value.initial_equity = 1000
    hl.build_hyperliquid_desk(specs, Mock())

    ids = calls.desk.call_args.kwargs["instrument_ids"]
    assert list(ids.values()) == [f"{spec.symbol}-USD-PERP.HYPERLIQUID" for spec in specs]
    config = calls.desk.return_value.build.call_args.kwargs
    assert config["data_factories"] == {"HYPERLIQUID": HyperliquidLiveDataClientFactory}
    data = config["data_config"]["HYPERLIQUID"]
    assert {str(instrument) for instrument in data.instrument_provider.load_ids} == set(ids.values())
    assert set(config["exec_config"]) == {"HYPERLIQUID"}
    execution = config["exec_config"]["HYPERLIQUID"]
    assert isinstance(execution, SandboxExecutionClientConfig)
    assert execution.starting_balances == ["1000.00 USD"]
    assert execution.base_currency == "USD"
    assert not execution.bar_execution


def test_real_node_installs_quote_fill_model_on_local_sandbox():
    from nautilus_trader.adapters.sandbox.execution import SandboxExecutionClient

    desk = hl.build_hyperliquid_desk([], Mock())
    try:
        client, = desk.node.kernel.exec_engine._clients.values()
        assert isinstance(client, SandboxExecutionClient)
        assert isinstance(client.exchange.fill_model, hl.QuoteFillModel)
    finally:
        desk.node.dispose()


def test_paper_round_trip_fills_once_at_each_crossing_and_books_usd_pnl():
    from nautilus_trader.backtest.engine import BacktestEngine
    from nautilus_trader.config import BacktestEngineConfig, LoggingConfig
    from nautilus_trader.model.currencies import USD
    from nautilus_trader.model.data import QuoteTick
    from nautilus_trader.model.enums import AccountType, OmsType, OrderSide
    from nautilus_trader.model.instruments import CryptoPerpetual
    from nautilus_trader.model.objects import Money
    from nautilus_trader.trading.strategy import Strategy

    from trading.kernel import make_sim_instrument

    instrument = CryptoPerpetual.from_dict(CryptoPerpetual.to_dict(make_sim_instrument()) | {
        "id": hl.instrument_id("xyz:NVDA"), "quote_currency": "USD",
        "settlement_currency": "USD", "min_notional": "1.00 USD",
    })
    quantity = instrument.make_qty(2)
    display_size = instrument.make_qty(0.1)
    fills = []

    class RoundTrip(Strategy):
        def on_start(self):
            self.subscribe_quote_ticks(instrument.id)

        def on_quote_tick(self, tick):
            if tick.ts_event == 1:
                self.submit_order(self.order_factory.market(instrument.id, OrderSide.BUY, quantity))

        def on_order_filled(self, event):
            fills.append((event.ts_event, float(event.last_qty), float(event.last_px)))
            if event.order_side == OrderSide.BUY:
                self.submit_order(self.order_factory.limit(
                    instrument.id, OrderSide.SELL, quantity, instrument.make_price(102), reduce_only=True,
                ))

    engine = BacktestEngine(BacktestEngineConfig(logging=LoggingConfig(log_level="ERROR")))
    engine.add_venue(
        venue=instrument.id.venue, oms_type=OmsType.NETTING, account_type=AccountType.MARGIN,
        base_currency=USD, starting_balances=[Money(1000, USD)], fill_model=hl.QuoteFillModel(),
        bar_execution=False,
    )
    engine.add_instrument(instrument)
    engine.add_strategy(RoundTrip())
    engine.add_data([
        QuoteTick(instrument.id, instrument.make_price(bid), instrument.make_price(ask),
                  display_size, display_size, ts, ts)
        for ts, (bid, ask) in enumerate([(99, 100), (101, 102), (104, 105)], start=1)
    ])
    try:
        engine.run()
        assert fills == [(1, 2, 100), (3, 2, 102)]
        assert engine.portfolio.account(instrument.id.venue).balance_total(USD) == Money(1004, USD)
    finally:
        engine.dispose()


def test_runner_leaves_existing_binance_database_alone(tmp_path, monkeypatch):
    default_db = tmp_path / "default.db"
    default_db.write_text("must not open existing Binance book")
    settings = SimpleNamespace(database_url=f"sqlite:///{default_db}", data_dir=str(tmp_path))
    monkeypatch.setattr(runner, "get_settings", lambda: settings)
    lock_dir = runner.hyperliquid_paper_dir()

    assert runner.parse_args([]).venue == "binance"
    assert runner.build_desk(runner.parse_args(["--venue", "hyperliquid"])) is None
    assert (lock_dir / "desk.db").is_file()
    assert default_db.read_text() == "must not open existing Binance book"


def test_rail_snapshot_keeps_exact_mixed_case_instrument_exposure(tmp_path):
    from trading.desk.node import DeskSpec
    from trading.kernel import ExposureBook
    from trading.models import get_state, init_schema, make_engine, make_session_factory

    engine = make_engine(f"sqlite:///{tmp_path}/desk.db")
    init_schema(engine)
    session_factory = make_session_factory(engine)
    book = ExposureBook()
    book.add(hl.instrument_id("kPEPE"), "own", 120)
    book.add(hl.instrument_id("kPEPE2"), "other", 80)
    spec = DeskSpec(bot="control", symbol="kPEPE", timeframe="1m", strategy_cls=Mock)
    desk = SimpleNamespace(
        session_factory=session_factory, specs=[spec],
        _instrument_id_strs={spec.bot: hl.instrument_id(spec.symbol)},
        states={spec.bot: SimpleNamespace(rails=Mock(snapshot=lambda _: {}), exposure_book=book, vetoes=[])},
        frames={spec.bot: SimpleNamespace(missed_bars=0, backfilled_bars=0)},
    )
    runner.write_rail_snapshots(desk)
    with session_factory() as session:
        exposure = get_state(session, f"rails/{spec.bot}")["exposure"]
        assert exposure["instrument_notional"] == 120
        assert exposure["gross_notional"] == 200


def test_operational_snapshot_writes_feed_health_for_the_status_surface(tmp_path):
    from trading.desk.node import DeskSpec
    from trading.desk.worker import FeedHealth
    from trading.kernel import ExposureBook
    from trading.models import get_state, init_schema, make_engine, make_session_factory

    engine = make_engine(f"sqlite:///{tmp_path}/desk.db")
    init_schema(engine)
    session_factory = make_session_factory(engine)
    now = [100.0]
    health = FeedHealth(timeout_s=50.0, clock=lambda: now[0])
    health.beat()
    now[0] = 160.0
    spec = DeskSpec(bot="control", symbol="xyz:GOLD", timeframe="1h", strategy_cls=Mock)
    book = ExposureBook()
    evaluation = {"bar": "2026-12-14 15:00:00", "reason": "unavailable:signed_volume"}
    strategy = SimpleNamespace(last_evaluation=evaluation)
    desk = SimpleNamespace(
        session_factory=session_factory, specs=[spec],
        _instrument_id_strs={spec.bot: hl.instrument_id(spec.symbol)},
        states={spec.bot: SimpleNamespace(rails=Mock(snapshot=lambda _: {}), exposure_book=book, vetoes=[])},
        frames={spec.bot: SimpleNamespace(missed_bars=2, backfilled_bars=1)},
        instrument_ids={spec.bot: "GOLD"},
        quote_beats={"GOLD": runner.time.monotonic()},
        feed_health={spec.bot: health},
        _strategy_for=lambda bot: strategy,
    )

    runner.write_rail_snapshots(desk)

    with session_factory() as session:
        feed = get_state(session, f"feed/{spec.bot}")
    assert feed["bot"] == "control"
    assert feed["symbol"] == "xyz:GOLD"
    assert feed["timeframe"] == "1h"
    assert feed["feed_stale"] is True
    assert feed["bars_silent_s"] == 60.0
    assert feed["quote_alive_until"] > feed["written_at"]
    assert feed["never_delivered"] is False
    assert feed["timeout_s"] == 50.0
    assert feed["missed_bars"] == 2
    assert feed["backfilled_bars"] == 1
    assert feed["last_evaluation"] == evaluation
    assert feed["written_at"]


def _info(payload):
    return httpx.Response(200, request=httpx.Request("POST", hl.INFO_URL), json=payload)


def test_funding_marks_each_settlement_at_its_hour_open(monkeypatch):
    hour = hl.HOUR_MS
    funding = [{"coin": "xyz:GOLD", "fundingRate": "0.0001", "premium": "0", "time": 10 * hour + 7},
               {"coin": "xyz:GOLD", "fundingRate": "-0.0002", "premium": "0", "time": 11 * hour + 3}]
    post = Mock(return_value=_info(funding))
    monkeypatch.setattr(hl.httpx, "post", post)
    monkeypatch.setattr(hl, "closed_candles", lambda s, tf, a, b: [
        {"open_time": hl.EPOCH + h * hour * hl.MS, "open": float(h)} for h in (10, 11)])

    rows = hl.funding_settlements("xyz:GOLD", 9 * hour, 12 * hour)

    assert post.call_args.kwargs["json"]["startTime"] == 9 * hour + 1
    assert rows == [((10 * hour + 7) * 1_000_000, 0.0001, 10.0), ((11 * hour + 3) * 1_000_000, -0.0002, 11.0)]


@pytest.mark.parametrize("bad", [{"coin": "xyz:SP500"}, {"fundingRate": "nan"}, {"time": 1}])
def test_funding_rejects_wrong_coin_rate_or_order(monkeypatch, bad):
    row = {"coin": "xyz:GOLD", "fundingRate": "0.0001", "premium": "0", "time": 5 * hl.HOUR_MS} | bad
    monkeypatch.setattr(hl.httpx, "post", Mock(return_value=_info([row])))
    with pytest.raises(ValueError):
        hl.funding_settlements("xyz:GOLD", 4 * hl.HOUR_MS, 6 * hl.HOUR_MS)


def test_funding_feed_retries_a_failed_window_and_never_repeats(monkeypatch):
    calls = []

    def settlements(symbol, start_ms, end_ms):
        calls.append(start_ms)
        if len(calls) == 1:
            raise httpx.ConnectError("down")
        return [(end_ms * 1_000_000, 0.0001, 1.0)]

    monkeypatch.setattr(hl, "funding_settlements", settlements)
    feed = hl.make_funding_feed("xyz:GOLD")(1_000 * 1_000_000)

    assert feed(2_000 * 1_000_000) == []
    assert feed(2_000 * 1_000_000) == [(2_000 * 1_000_000, 0.0001, 1.0)]
    feed(3_000 * 1_000_000)
    assert calls == [1_000, 1_000, 2_000]


def test_paper_instrument_reaches_the_data_engine_cache(tmp_path):
    from nautilus_trader.model.identifiers import InstrumentId

    from trading.backtest.engine import BTConfig
    from trading.desk.node import DeskSpec
    from trading.models import init_schema, make_engine, make_session_factory
    from trading.research import STRATEGIES

    engine = make_engine(f"sqlite:///{tmp_path}/desk.db")
    init_schema(engine)
    spec = DeskSpec(
        bot="datamom-test", symbol="BTC", timeframe="1h",
        strategy_cls=STRATEGIES["scalp"]["cls"], bt_config=BTConfig(initial_equity=15_000),
        strategy_params={},
    )
    desk = hl.build_hyperliquid_desk([spec], make_session_factory(engine))
    try:
        cache = desk.node.kernel.data_engine._cache
        assert cache.instrument(InstrumentId.from_str(hl.instrument_id("BTC"))) is not None
    finally:
        desk.node.dispose()
