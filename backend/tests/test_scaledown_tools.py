"""The read-only tools a ScaleDown question may be answered from.

Ten names, one rule: a tool is a READING of records the desk already keeps.
So every test here points a tool at a store the test owns — the app's throwaway
database through conftest, the desk's at a scratch file through
`_trading_db_path` / `_research_db_path` — and asserts what came back. The
source-level guard at the end is the one that says no tool can write or reach
an order, whatever a later handler looks like.

Nothing here reaches the network: the app's own boundary in conftest refuses
every `_fetch_*` helper, so a tool that quietly fetched would fail the test
that called it, and the two tools that are allowed to search are handed fakes.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import pathlib

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import scaledown_client
from app import models, websearch
from app.database import SessionLocal
from scaledown import tools as scaledown_tools
from trading import models as desk_models

EXPECTED = sorted(
    [
        "allocation",
        "backtest_summary",
        "econ_calendar",
        "engine_health",
        "funding",
        "market_quotes",
        "news",
        "portfolio_summary",
        "risk_status",
        "watchlist",
    ]
)


@pytest.fixture()
def desk(tmp_path, monkeypatch):
    """The desk's own SQLite file, at a path the test owns and creates."""
    path = tmp_path / "desk.db"
    engine = create_engine(f"sqlite:///{path}")
    desk_models.init_schema(engine)
    monkeypatch.setattr(scaledown_tools, "_trading_db_path", lambda: path)
    yield sessionmaker(bind=engine, expire_on_commit=False)
    engine.dispose()


@pytest.fixture()
def research(tmp_path, monkeypatch):
    """The research store, which holds the funding events."""
    path = tmp_path / "research.db"
    engine = create_engine(f"sqlite:///{path}")
    desk_models.Base.metadata.create_all(engine)
    monkeypatch.setattr(scaledown_tools, "_research_db_path", lambda: path)
    yield sessionmaker(bind=engine, expire_on_commit=False)
    engine.dispose()


def _hold(value: float, *, asset_class: str) -> None:
    """One photographed holding, the way a situation records it."""
    with SessionLocal() as db:
        institution = models.Institution(name="Desk broker", type="broker")
        db.add(institution)
        db.flush()
        snapshot = models.Snapshot(
            institution_id=institution.id, date=dt.date.today().isoformat()
        )
        db.add(snapshot)
        db.flush()
        db.add(
            models.Holding(
                snapshot_id=snapshot.id,
                asset_name="A fund",
                asset_class=asset_class,
                currency="EUR",
                value=value,
            )
        )
        db.commit()


# --- The registry ------------------------------------------------------------


def test_the_registry_is_the_ten_read_tools():
    assert sorted(scaledown_tools.REGISTRY) == EXPECTED
    for tool in scaledown_tools.REGISTRY.values():
        assert tool.description.strip()
        assert tool.parameters["type"] == "object"
        assert tool.parameters["additionalProperties"] is False
        assert callable(tool.handler)
        for spec in tool.parameters["properties"].values():
            assert spec["type"] in {"string", "integer"}


def test_the_wire_definitions_are_what_toolcall_takes():
    definitions = scaledown_tools.definitions()
    assert [definition["type"] for definition in definitions] == ["function"] * 10
    assert [definition["function"]["name"] for definition in definitions] == [
        tool.name for tool in scaledown_tools.TOOLS
    ]


def test_an_unknown_tool_is_refused_and_runs_nothing():
    assert scaledown_tools.execute("place_order", {}) is None
    assert scaledown_tools.execute("", {}) is None
    assert scaledown_tools.execute(None, {}) is None
    assert scaledown_tools.execute(42, {}) is None


def test_arguments_are_validated_at_the_boundary():
    """An unknown property, a wrong type, a body that is not JSON and a
    required argument left out are all "nothing ran"."""
    assert scaledown_tools.execute("watchlist", {"nope": 1}) is None
    assert scaledown_tools.execute("watchlist", {"limit": "ten"}) is None
    assert scaledown_tools.execute("watchlist", "{not json") is None
    assert scaledown_tools.execute("watchlist", ["limit"]) is None
    assert scaledown_tools.execute("market_quotes", {}) is None
    assert scaledown_tools.execute("watchlist", {"limit": 0}) is None
    assert scaledown_tools.execute("watchlist", {"limit": 21}) is None


def test_a_symbol_that_is_not_a_symbol_is_answered_not_queried():
    """The pattern is the boundary, so the handler is reached with a value it
    refuses in one sentence rather than with SQL it would run."""
    answer = scaledown_tools.execute("market_quotes", {"symbols": "AAPL; DROP TABLE"})
    assert answer and "symbols:" in answer
    assert "symbol:" in scaledown_tools.execute("funding", {"symbol": "BTC USDT"})


# --- The readings ------------------------------------------------------------


def test_market_quotes_are_the_cached_prices():
    with SessionLocal() as db:
        db.add(
            models.PriceCache(
                symbol="AAPL", price=191.25, currency="USD", as_of="2026-12-02"
            )
        )
        db.commit()

    answer = scaledown_tools.execute("market_quotes", {"symbols": "aapl, MSFT"})

    assert "AAPL 191.25 USD as of 2026-12-02" in answer
    assert "no cached quote for MSFT" in answer


def test_an_uncached_quote_is_unknown_not_zero():
    answer = scaledown_tools.execute("market_quotes", {"symbols": "AAPL"})
    assert "no cached quote for AAPL" in answer
    assert "unknown, not zero" in answer


def test_funding_is_read_from_the_research_store(research):
    with research() as session:
        session.add(
            desk_models.FundingRate(
                symbol="BTCUSDT",
                funding_time=dt.datetime(2026, 12, 2, 8, tzinfo=dt.UTC),
                rate=0.0001,
                mark_price=91000.0,
            )
        )
        session.commit()

    answer = scaledown_tools.execute("funding", {"symbol": "btcusdt"})

    assert "BTCUSDT" in answer
    assert "rate +0.000100" in answer
    assert "mark 91000.00" in answer


def test_a_funding_store_that_is_not_there_says_so_and_is_not_created(
    tmp_path, monkeypatch
):
    """A read may not create the file it could not find: `mode=ro` is what
    makes a missing store an honest "not available"."""
    missing = tmp_path / "absent.db"
    monkeypatch.setattr(scaledown_tools, "_research_db_path", lambda: missing)

    answer = scaledown_tools.execute("funding", {})

    assert answer == "the funding store is not available"
    assert not missing.exists()


def test_portfolio_summary_is_the_apps_own_summary():
    _hold(1000.0, asset_class="fund_etf")

    answer = scaledown_tools.execute("portfolio_summary", {})

    assert "net worth 1000.00 EUR" in answer
    assert "investments 1000.00" in answer
    assert "liabilities 0.00" in answer


def test_an_empty_desk_summarises_as_zero_not_an_error():
    answer = scaledown_tools.execute("portfolio_summary", {})
    assert "net worth 0.00 EUR" in answer
    assert "no dated record" in answer


def test_engine_health_reports_bots_positions_and_realized_pnl(desk):
    now = dt.datetime.now(dt.UTC)
    with desk() as session:
        session.add(
            desk_models.BotStatus(
                name="hft", running=True, mode="paper", last_heartbeat=now, note=""
            )
        )
        session.add(
            desk_models.OpenPosition(
                bot="hft",
                symbol="BTCUSDT",
                side="long",
                qty=0.01,
                entry_price=90000.0,
                stop_loss=89000.0,
                take_profit=92000.0,
            )
        )
        session.add(
            desk_models.Trade(
                bot="hft",
                symbol="BTCUSDT",
                side="long",
                qty=0.01,
                entry_price=90000.0,
                exit_price=91000.0,
                entry_time=now,
                exit_time=now,
                pnl=12.5,
                fees=0.5,
            )
        )
        session.commit()

    answer = scaledown_tools.execute("engine_health", {})

    assert "hft running paper" in answer
    assert "open positions 1" in answer
    assert "trades 1 realized pnl 12.50" in answer


def test_engine_health_without_a_desk_store_says_so(tmp_path, monkeypatch):
    monkeypatch.setattr(scaledown_tools, "_trading_db_path", lambda: None)
    assert scaledown_tools.execute("engine_health", {}) == "the desk store is not available"


def test_watchlist_is_the_ideas_and_why_they_were_parked():
    with SessionLocal() as db:
        db.add(
            models.WatchlistItem(
                symbol="AAPL",
                name="Apple",
                reason="cheap on cash flow",
                based_on="the reader's screen",
                unknowns="nothing on dividends",
            )
        )
        db.commit()

    answer = scaledown_tools.execute("watchlist", {})

    assert "AAPL | Apple | cheap on cash flow" in answer


def test_an_empty_watchlist_is_said_not_invented():
    assert scaledown_tools.execute("watchlist", {}) == "the watchlist is empty"


def test_backtest_summary_is_the_latest_runs(desk):
    with desk() as session:
        session.add(
            desk_models.BacktestRun(
                bot="hft",
                symbol="BTCUSDT",
                timeframe="1h",
                strategy="momentum",
                trades_n=40,
                win_rate=0.55,
                profit_factor=1.4,
                sharpe=1.2,
                max_dd_pct=8.0,
                total_return_pct=12.0,
            )
        )
        session.commit()

    answer = scaledown_tools.execute("backtest_summary", {})

    assert "momentum BTCUSDT 1h trades 40" in answer
    assert "sharpe 1.20" in answer
    assert "return +12.0%" in answer


def test_risk_status_names_the_killswitch_and_the_last_firings(desk):
    with desk() as session:
        session.add(
            desk_models.BotStatus(name="__killswitch", running=False, mode="risk", note="")
        )
        session.add(
            desk_models.RiskEvent(
                bot="hft",
                symbol="BTCUSDT",
                rail="daily_loss_limit",
                decision="breached",
                inputs_json="{}",
            )
        )
        session.commit()

    answer = scaledown_tools.execute("risk_status", {})

    assert "killswitch" in answer
    assert "daily_loss_limit breached" in answer
    assert "risk per trade" in answer


def test_allocation_is_by_asset_class():
    _hold(1000.0, asset_class="fund_etf")

    answer = scaledown_tools.execute("allocation", {})

    assert "financial 1000.00 EUR" in answer
    assert "fund_etf 1000.00" in answer


def test_news_is_the_apps_search_and_never_the_whole_page(monkeypatch):
    page = websearch.WebPage(
        url="https://example.test/a", title="A headline", excerpt="x" * 500
    )
    monkeypatch.setattr(
        websearch,
        "search",
        lambda query: websearch.Search(query=query, pages=(page,), ran=1),
    )

    answer = scaledown_tools.execute("news", {"query": "crypto"})

    assert "A headline | https://example.test/a" in answer
    assert len(answer) <= scaledown_tools.EVIDENCE_LIMIT


def test_a_search_that_could_not_run_says_so(monkeypatch):
    monkeypatch.setattr(
        websearch, "search", lambda query: websearch.Search(query=query, failure="no key")
    )
    assert "the news search failed: no key" in scaledown_tools.execute("news", {})


def test_econ_calendar_is_the_markets_cached_week(monkeypatch):
    from app import market

    events = [
        {
            "title": "CPI",
            "country": "US",
            "date": "2026-12-04T13:30:00+00:00",
            "impact": "High",
            "forecast": "3.1%",
            "previous": "3.0%",
            "actual": None,
        }
    ]
    monkeypatch.setattr(market, "_cached", lambda key, ttl, fn: events)

    answer = scaledown_tools.execute("econ_calendar", {})

    assert "US CPI impact High forecast 3.1% actual n/a" in answer


# --- The bounds --------------------------------------------------------------


def test_every_answer_is_bounded_by_the_limit(monkeypatch):
    long_tool = dataclasses.replace(
        scaledown_tools.REGISTRY["watchlist"], handler=lambda args: "x" * 900
    )
    monkeypatch.setitem(scaledown_tools.REGISTRY, "watchlist", long_tool)

    answer = scaledown_tools.execute("watchlist", {}, limit=200)

    assert len(answer) == 200
    assert answer.endswith("…")


def test_a_tool_that_cannot_read_says_so_without_a_traceback(monkeypatch):
    def boom(args):
        raise RuntimeError("/secret/path/db.sqlite is locked")

    broken = dataclasses.replace(scaledown_tools.REGISTRY["watchlist"], handler=boom)
    monkeypatch.setitem(scaledown_tools.REGISTRY, "watchlist", broken)

    answer = scaledown_tools.execute("watchlist", {})

    assert answer == "watchlist: the records could not be read"
    assert "secret" not in answer


def test_no_tool_can_write_or_reach_an_order():
    """The guard the module's promise rests on: no writer, no order path, no
    engine token, in any handler a later edit adds."""
    source = pathlib.Path(scaledown_tools.__file__).read_text(encoding="utf-8")
    for forbidden in (
        ".commit(",
        ".add(",
        "INSERT INTO",
        "UPDATE ",
        "DELETE FROM",
        "OrderCard",
        "place_order",
        "live_trading",
        "engine_token",
    ):
        assert forbidden not in source


# --- The callers the tools' fakes must reach ---------------------------------


def test_the_researcher_compresses_through_the_module_a_test_can_fake(monkeypatch):
    """`from scaledown_client import compress` bound the function at import, so
    a test could not fake it. The module is imported and called through its
    name now, which is what makes the compression step testable at all."""
    import openai

    from trading import researcher_agent

    monkeypatch.setenv("OPENROUTER_API_KEY", "not-real")
    compressed: list[str] = []
    monkeypatch.setattr(
        scaledown_client,
        "compress",
        lambda prompt, context: (compressed.append(context), "compressed evidence")[1],
    )
    monkeypatch.setattr(researcher_agent, "ledger_summary", lambda db_path, limit=400: "ledger")
    monkeypatch.setattr(researcher_agent, "research_docs", lambda: "docs")
    monkeypatch.setattr(researcher_agent, "bench_results", lambda bench_path=None: "bench")

    class _Message:
        content = "F10. a declaration"

    class _Choice:
        message = _Message()

    class _Completion:
        choices = [_Choice()]

    class _Completions:
        @staticmethod
        def create(**kwargs):
            return _Completion()

    class _Chat:
        completions = _Completions()

    class _Client:
        chat = _Chat()

    monkeypatch.setattr(openai, "OpenAI", lambda **kwargs: _Client())

    assert researcher_agent.propose("ignored.db") == "F10. a declaration"
    assert compressed and "ledger" in compressed[0]
