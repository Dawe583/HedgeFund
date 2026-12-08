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
