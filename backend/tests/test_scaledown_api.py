"""The `/api/scaledown` contract: status, metrics, tasks, and the old notes.

Every test points the router at a gateway of its own — a scratch database, no
key — so the suite reads no real call log and makes no request. The app is
built by the shared `client` fixture, which is what proves the router is
registered rather than merely importable.
"""

from __future__ import annotations

import pytest

from app.routers import scaledown as scaledown_router
from scaledown import budget as budget_mod
from scaledown import gateway as gateway_mod
from scaledown import ratelimit
from scaledown.cache import Cache
from scaledown.metrics import Metrics


@pytest.fixture(autouse=True)
def _no_real_gateway(tmp_path, monkeypatch):
    """The default gateway is a disabled one on a scratch file, for every test."""
    db = tmp_path / "unused.db"
    monkeypatch.setattr(
        gateway_mod,
        "_DEFAULT",
        gateway_mod.Gateway(api_key=None, cache=Cache(db), metrics=Metrics(db)),
    )


def point_at(tmp_path, monkeypatch, **parts):
    """Build a gateway and make it the one the router reads."""
    db = tmp_path / "gateway.db"
    metrics = parts.pop("metrics", None) or Metrics(db)
    live = gateway_mod.Gateway(
        api_key=parts.pop("api_key", "test-key"),
        cache=parts.pop("cache", None) or Cache(db),
        metrics=metrics,
        limiter=parts.pop("limiter", None) or ratelimit.RateLimiter(),
        breaker=parts.pop("breaker", None) or ratelimit.Breaker(),
        budget=parts.pop("budget", None) or budget_mod.Budget(metrics),
        **parts,
    )
    monkeypatch.setattr(gateway_mod, "_DEFAULT", live)
    return live


def test_status_says_the_gateway_is_off_without_a_key(client):
    body = client.get("/api/scaledown/status").json()

    assert body["enabled"] is False
    assert body["models"] == ["summarize", "classify", "extract", "compress", "toolcall"]
    assert body["cache"] == {"entries": 0, "ttl_s": 24 * 3600, "max_entries": 2000}
    assert body["rate_limit"]["requests_per_minute"] == 300
    assert body["rate_limit"]["max_concurrent"] == 16
    assert body["circuit"]["state"] == "closed"
    assert body["budget"]["capped"] is False


def test_status_reports_the_rails_and_the_cache(client, tmp_path, monkeypatch):
    live = point_at(
        tmp_path,
        monkeypatch,
        cache=Cache(tmp_path / "cache.db", ttl_s=60, max_entries=7),
        limiter=ratelimit.RateLimiter(per_minute=5, max_concurrent=2),
        breaker=ratelimit.Breaker(threshold=2),
    )
    live.breaker.record_failure()
    live.breaker.record_failure()

    body = client.get("/api/scaledown/status").json()

    assert body["enabled"] is True
    assert body["cache"]["ttl_s"] == 60
    assert body["cache"]["max_entries"] == 7
    assert body["rate_limit"]["requests_per_minute"] == 5
    assert body["rate_limit"]["max_concurrent"] == 2
    assert body["circuit"]["state"] == "open"


def test_metrics_reports_totals_and_a_breakdown_per_model(client, tmp_path, monkeypatch):
    metrics = Metrics(tmp_path / "metrics.db")
    metrics.record(model="summarize", latency_ms=20.0, ok=True, cache_hit=False, tokens=100)
    metrics.record(model="summarize", latency_ms=0.0, ok=True, cache_hit=True)
    metrics.record(model="classify", latency_ms=60.0, ok=False, cache_hit=False, error="http_500")
    point_at(tmp_path, monkeypatch, metrics=metrics)

    body = client.get("/api/scaledown/metrics").json()

    assert body["calls"] == 3
    assert body["ok"] == 2
    assert body["errors"] == 1
    assert body["cache_hits"] == 1
    assert body["tokens"] == 100
    assert body["latency_ms"]["p50"] == 20.0
    assert body["latency_ms"]["p95"] == 60.0
    assert {entry["model"] for entry in body["per_model"]} == {"summarize", "classify"}
    assert body["budget"]["calls_today"] == 3
    assert body["budget"]["remaining_usd"] is None


def test_tasks_are_newest_first_and_bounded(client, tmp_path, monkeypatch):
    metrics = Metrics(tmp_path / "metrics.db")
    for index in range(5):
        metrics.record(model="summarize", latency_ms=index, ok=True, cache_hit=False)
    point_at(tmp_path, monkeypatch, metrics=metrics)

    body = client.get("/api/scaledown/tasks?limit=2").json()

    assert [row["latency_ms"] for row in body["tasks"]] == [4.0, 3.0]
    assert "payload" not in body["tasks"][0]
    assert "prompt" not in body["tasks"][0]


def test_a_task_limit_outside_the_range_is_refused(client):
    assert client.get("/api/scaledown/tasks?limit=0").status_code == 422
    assert client.get("/api/scaledown/tasks?limit=501").status_code == 422


def test_metrics_still_answer_with_the_gateway_off(client):
    body = client.get("/api/scaledown/metrics").json()

    assert body["calls"] == 0
    assert body["latency_ms"] == {"p50": None, "p95": None, "avg": None}
    assert body["budget"] == {
        "daily_cap_usd": 0.0,
        "capped": False,
        "usd_per_1k_tokens": 0.0,
        "spent_usd": 0.0,
        "remaining_usd": None,
        "over_budget": False,
        "calls_today": 0,
        "tokens_today": 0,
    }


def test_a_missing_notes_file_is_an_empty_desk(client, tmp_path, monkeypatch):
    monkeypatch.setattr(scaledown_router, "NOTES", tmp_path / "scaledown-notes.md")

    assert client.get("/api/scaledown/research").json() == {
        "notes": [],
        "updated_at": None,
    }


def test_a_note_carries_its_stamp_its_tool_and_its_text(client, tmp_path, monkeypatch):
    notes = tmp_path / "scaledown-notes.md"
    notes.write_text(
        "\n## 2026-12-02 22:02 UTC — family_verdicts\n\nBTCUSDT validated.\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(scaledown_router, "NOTES", notes)

    assert client.get("/api/scaledown/research").json() == {
        "notes": [
            {
                "stamp": "2026-12-02 22:02 UTC",
                "tool": "family_verdicts",
                "text": "BTCUSDT validated.",
            }
        ],
        "updated_at": "2026-12-02 22:02 UTC",
    }
