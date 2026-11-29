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


def test_warmup_refuses_missing_history(monkeypatch):
    monkeypatch.setattr(hl, "closed_candles", lambda *args: [])
    with pytest.raises(ValueError, match="closed Hyperliquid candles for warm-up"):
        hl.seed_history("xyz:UNKNOWN", "1h")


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
