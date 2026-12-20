import pytest

from trading import scaledown_research as research


@pytest.mark.parametrize(
    ("bench", "chosen"),
    [
        ("(alpha bench results not yet available)", "market_snapshot"),
        ("(alpha bench artifact lacks valid phase-A bounds; rerun the screen)", "market_snapshot"),
        ("--- alpha bench fixture: 1 factor ---", "alpha_bench"),
    ],
)
def test_research_offers_the_bench_only_when_it_has_evidence(monkeypatch, tmp_path, bench, chosen):
    notes = tmp_path / "notes.md"
    monkeypatch.setattr(research, "NOTES", notes)
    monkeypatch.setattr(research, "alpha_bench", lambda: bench)
    monkeypatch.setattr(research.scaledown_client, "enabled", lambda: True)
    evidence = "BTCUSDT 4h: recorded candle"
    monkeypatch.setitem(research.DISPATCH, "market_snapshot", lambda: evidence)

    def choose(messages, tools):
        names = {tool["function"]["name"] for tool in tools}
        assert ("alpha_bench" in names) == (chosen == "alpha_bench")
        return {"function": {"name": chosen}}

    monkeypatch.setattr(research.scaledown_client, "toolcall", choose)
    monkeypatch.setattr(research.scaledown_client, "summarize", lambda _: None)

    research.run_once()

    assert f" — {chosen}\n\n" in notes.read_text()
    assert (bench if chosen == "alpha_bench" else evidence) in notes.read_text()


def test_research_readers_survive_missing_databases(monkeypatch, tmp_path):
    monkeypatch.setattr(research, "CANDLES", tmp_path / "missing_research.db")
    monkeypatch.setattr(research, "APP_DB", tmp_path / "missing_app.db")

    assert "unavailable" in research.market_snapshot()
    assert "unavailable" in research.funding_snapshot()
    assert "unavailable" in research.watchlist_snapshot()
    assert "unavailable" in research.backtest_summary()
    assert "unavailable" in research.engine_health()


def test_research_rejects_malformed_tool_arguments(monkeypatch, tmp_path):
    monkeypatch.setattr(research, "NOTES", tmp_path / "notes.md")
    monkeypatch.setattr(research, "alpha_bench", lambda: "(alpha bench results not yet available)")
    monkeypatch.setattr(research.scaledown_client, "enabled", lambda: True)
    monkeypatch.setattr(
        research.scaledown_client,
        "toolcall",
        lambda *_: {"function": {"name": "market_snapshot", "arguments": "{not-json"}},
    )

    with pytest.raises(SystemExit, match="invalid tool arguments"):
        research.run_once()
