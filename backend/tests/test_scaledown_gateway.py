"""The gateway's parts, one at a time: cache, call log, budget, rails, call.

Everything here is pointed at a scratch file and a fake clock or a fake
transport, so the suite makes no request and leaves nothing behind. The
`_no_real_gateway` fixture is the floor: a test that forgets to build its own
gateway gets one with no key, which answers None rather than calling out.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from contextlib import closing

import httpx
import pytest

from scaledown import budget as budget_mod
from scaledown import gateway as gateway_mod
from scaledown import ratelimit
from scaledown.cache import Cache
from scaledown.cache import key as cache_key
from scaledown.metrics import Metrics, quality_by_model


@pytest.fixture(autouse=True)
def _no_real_gateway(tmp_path, monkeypatch):
    """No test may reach ScaleDown by accident, and none may touch
    `backend/data/scaledown_gateway.db`."""
    db = tmp_path / "unused.db"
    monkeypatch.setattr(
        gateway_mod,
        "_DEFAULT",
        gateway_mod.Gateway(api_key=None, cache=Cache(db), metrics=Metrics(db)),
    )
    monkeypatch.setattr(ratelimit, "BACKOFF_S", 0.0)


def make_gateway(tmp_path, **parts):
    """A gateway whose every part is a scratch file the test owns."""
    db = tmp_path / "gateway.db"
    cache = parts.pop("cache", None) or Cache(db)
    metrics = parts.pop("metrics", None) or Metrics(db)
    return gateway_mod.Gateway(
        api_key=parts.pop("api_key", "test-key"),
        cache=cache,
        metrics=metrics,
        limiter=parts.pop("limiter", None) or ratelimit.RateLimiter(),
        breaker=parts.pop("breaker", None) or ratelimit.Breaker(),
        budget=parts.pop("budget", None) or budget_mod.Budget(metrics),
        **parts,
    )


def answer(status: int = 200, body: dict | None = None) -> httpx.Response:
    return httpx.Response(status, json=body if body is not None else {})


class Post:
    """A stand-in for `gateway._post`: answers from a list, records what it saw."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls: list[tuple[str, dict, str]] = []

    def __call__(self, path, payload, api_key, timeout_s):
        self.calls.append((path, payload, api_key))
        item = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(item, BaseException):
            raise item
        return item


# --- The cache --------------------------------------------------------------


def test_a_miss_is_none_and_a_hit_is_the_body(tmp_path):
    cache = Cache(tmp_path / "cache.db")
    digest = cache_key("summarize", {"text": "hello"}, None)

    assert cache.get(digest) is None
    cache.put(digest, "summarize", {"choices": [{"message": {"content": "hi"}}]})

    assert cache.get(digest) == {"choices": [{"message": {"content": "hi"}}]}
    assert cache.size() == 1


def test_metrics_recreates_schema_after_db_file_removal(tmp_path):
    db = tmp_path / "metrics.db"
    metrics = Metrics(db)
    metrics.record(model="summarize", latency_ms=12.0, ok=True, cache_hit=False, tokens=10)
    assert metrics.summary()["calls"] == 1

    db.unlink()
    metrics.record(model="summarize", latency_ms=8.0, ok=True, cache_hit=False, tokens=5)

    assert metrics.summary()["calls"] == 1
    assert metrics.summary()["tokens"] == 5


def test_the_key_separates_model_payload_and_system():
    payload = {"text": "hello"}

    assert cache_key("summarize", payload, None) == cache_key("summarize", payload, None)
    assert cache_key("summarize", payload, None) != cache_key("classify", payload, None)
    assert cache_key("summarize", payload, None) != cache_key("summarize", {"text": "bye"}, None)
    assert cache_key("extract", payload, None) != cache_key("extract", payload, "be terse")
    # Key order inside the payload is not a different question.
    assert cache_key("classify", {"a": 1, "b": 2}, None) == cache_key("classify", {"b": 2, "a": 1}, None)


def test_a_hit_survives_inside_its_ttl(tmp_path):
    cache = Cache(tmp_path / "cache.db", ttl_s=60)
    digest = cache_key("summarize", {"text": "hello"}, None)
    cache.put(digest, "summarize", {"ok": True}, now=100.0)

    assert cache.get(digest, now=159.0) == {"ok": True}


def test_an_expired_entry_is_a_miss_and_leaves_the_table(tmp_path):
    cache = Cache(tmp_path / "cache.db", ttl_s=0)
    digest = cache_key("summarize", {"text": "hello"}, None)
    cache.put(digest, "summarize", {"ok": True}, now=100.0)

    assert cache.get(digest, now=100.0) is None
    assert cache.get(digest, now=100.0) is None


def test_the_cache_keeps_its_bound_and_drops_the_oldest(tmp_path):
    cache = Cache(tmp_path / "cache.db", max_entries=2)
    base = time.time()
    keys = [cache_key("summarize", {"text": n}, None) for n in ("one", "two", "three")]
    for offset, digest in enumerate(keys):
        cache.put(digest, "summarize", {"n": offset}, now=base + offset)

    assert cache.size() == 2
    assert cache.get(keys[0], now=base + 2) is None
    assert cache.get(keys[2], now=base + 2) == {"n": 2}


def test_many_threads_share_one_cache(tmp_path):
    cache = Cache(tmp_path / "cache.db")
    errors: list[BaseException] = []

    def use(index: int) -> None:
        try:
            digest = cache_key("summarize", {"thread": index}, None)
            cache.put(digest, "summarize", {"thread": index})
            assert cache.get(digest) == {"thread": index}
        except BaseException as exc:  # noqa: BLE001 — reported, not swallowed
            errors.append(exc)

    threads = [threading.Thread(target=use, args=(i,)) for i in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    assert errors == []
    assert cache.size() == 8


# --- The call log -----------------------------------------------------------


def test_the_summary_counts_ok_errors_and_hits(tmp_path):
    metrics = Metrics(tmp_path / "metrics.db")
    metrics.record(model="summarize", latency_ms=12.0, ok=True, cache_hit=False)
    metrics.record(model="summarize", latency_ms=0.0, ok=True, cache_hit=True)
    metrics.record(model="classify", latency_ms=40.0, ok=False, cache_hit=False, error="http_500")

    summary = metrics.summary()

    assert summary["calls"] == 3
    assert summary["ok"] == 2
    assert summary["errors"] == 1
    assert summary["cache_hits"] == 1
    assert [entry["model"] for entry in summary["per_model"]] == ["classify", "summarize"]
    assert summary["per_model"][1]["calls"] == 2


def test_the_summary_reports_latency_percentiles(tmp_path):
    metrics = Metrics(tmp_path / "metrics.db")
    for latency in (10.0, 20.0, 30.0, 40.0, 100.0):
        metrics.record(model="summarize", latency_ms=latency, ok=True, cache_hit=False)

    latency = metrics.summary()["latency_ms"]

    assert latency["p50"] == 30.0
    assert latency["p95"] == 100.0
    assert latency["avg"] == 40.0


def test_an_empty_log_reports_nulls_not_zeroes(tmp_path):
    summary = Metrics(tmp_path / "metrics.db").summary()

    assert summary["calls"] == 0
    assert summary["latency_ms"] == {"p50": None, "p95": None, "avg": None}


def test_recent_is_newest_first_bounded_and_carries_no_payload(tmp_path):
    metrics = Metrics(tmp_path / "metrics.db")
    for index in range(5):
        metrics.record(model="summarize", latency_ms=index, ok=True, cache_hit=False)

    recent = metrics.recent(limit=2)

    assert [row["latency_ms"] for row in recent] == [4.0, 3.0]
    assert set(recent[0]) == {
        "at", "model", "latency_ms", "ok", "cache_hit",
        "tokens", "tokens_estimated", "estimated_usd", "error",
    }


# --- Quality beside the cost ------------------------------------------------


@pytest.fixture
def ops_files(tmp_path, monkeypatch):
    """The two files `quality_by_model` reads, both the test's own: the call
    log at the path the gateway is configured with, and the ops file."""
    gateway_db = tmp_path / "gateway.db"
    monkeypatch.setenv("SCALEDOWN_GATEWAY_DB", str(gateway_db))
    return gateway_db, tmp_path / "ops.db"


def _ops_db(path, *, evals=(), experiments=(), tables=("evals", "prompt_experiments")):
    """A scratch ops file with the tables a test needs, holding its rows.

    The two statements are the eval loop's and the prompt lab's own schema
    (`scaledown_eval.ensure`, `prompt_lab.ensure`); the join reads columns,
    not the writers, so the file can be built here without running them.
    """
    with closing(sqlite3.connect(path)) as conn, conn:
        if "evals" in tables:
            conn.execute(
                "CREATE TABLE evals (id INTEGER PRIMARY KEY, day TEXT NOT NULL,"
                " model TEXT NOT NULL, case_id TEXT NOT NULL, schema_ok INTEGER NOT NULL,"
                " exact_ok INTEGER NOT NULL, score REAL NOT NULL, detail TEXT NOT NULL,"
                " created_at TEXT NOT NULL, UNIQUE(day, model, case_id))"
            )
        if "prompt_experiments" in tables:
            conn.execute(
                "CREATE TABLE prompt_experiments (id INTEGER PRIMARY KEY,"
                " created_at TEXT NOT NULL, variant TEXT NOT NULL, model TEXT NOT NULL,"
                " score REAL NOT NULL, cases INTEGER NOT NULL, schema_n INTEGER NOT NULL,"
                " exact_n INTEGER NOT NULL, detail TEXT NOT NULL)"
            )
        for model, case_id, schema_ok, exact_ok, score in evals:
            conn.execute(
                "INSERT INTO evals (day, model, case_id, schema_ok, exact_ok, score,"
                " detail, created_at) VALUES ('2026-12-20', ?, ?, ?, ?, ?, '',"
                " '2026-12-20T00:00:00+00:00')",
                (model, case_id, schema_ok, exact_ok, score),
            )
        for variant, model, score, cases in experiments:
            conn.execute(
                "INSERT INTO prompt_experiments (created_at, variant, model, score,"
                " cases, schema_n, exact_n, detail) VALUES"
                " ('2026-12-20T00:00:00+00:00', ?, ?, ?, ?, 0, 0, '[]')",
                (variant, model, score, cases),
            )
    return path


def test_quality_sits_beside_the_cost_and_the_latency(ops_files):
    """One row per model: what it cost, how fast it answered, how well it
    scored, and what a prompt variant came to — the join the report is for."""
    gateway_db, ops_db = ops_files
    metrics = Metrics(gateway_db)
    metrics.record(model="classify", latency_ms=10.0, ok=True, cache_hit=False, tokens=40, cost_usd=0.001)
    metrics.record(model="classify", latency_ms=30.0, ok=True, cache_hit=True, tokens=10)
    metrics.record(model="classify", latency_ms=50.0, ok=False, cache_hit=False, error="http_500")
    metrics.record(model="summarize", latency_ms=5.0, ok=True, cache_hit=False, tokens=20)
    _ops_db(
        ops_db,
        evals=[
            ("classify", "a", 1, 1, 1.0),
            ("classify", "b", 1, 0, 0.5),
            ("summarize", "c", 0, 0, 0.0),
        ],
        experiments=[("terse", "summarize+extract", 0.75, 4)],
    )

    models = {row["model"]: row for row in quality_by_model(ops_db)["models"]}

    assert models["classify"]["calls"] == 3
    assert models["classify"]["errors"] == 1
    assert models["classify"]["cache_hits"] == 1
    assert models["classify"]["tokens"] == 50
    assert models["classify"]["estimated_usd"] == 0.001
    assert models["classify"]["latency_ms"] == {"p50": 30.0, "p95": 50.0}
    assert models["classify"]["quality"] == {
        "score": 0.75, "cases": 2, "schema_ok": 2, "exact_ok": 1,
    }
    # A measured zero is a score; a model nobody experimented on has none.
    assert models["summarize"]["quality"] == {
        "score": 0.0, "cases": 1, "schema_ok": 0, "exact_ok": 0,
    }
    assert models["summarize"]["experiments"] == {"runs": 1, "score": 0.75}
    assert models["classify"]["experiments"] is None


def test_a_missing_ops_file_is_no_scores_and_no_file(ops_files):
    """A report may not create what it reads: nothing measured is `models: []`,
    not a zero per model the desk has not asked about."""
    _, ops_db = ops_files

    assert quality_by_model(ops_db) == {"models": []}
    assert not ops_db.exists(), "a read-only report created the file it read"


def test_a_table_that_is_not_there_is_unknown_not_zero(ops_files):
    """The prompt lab may never have run. Its absence is None, not 0.0 — a
    zero would read as a measured score of nothing."""
    gateway_db, ops_db = ops_files
    Metrics(gateway_db).record(model="extract", latency_ms=1.0, ok=True, cache_hit=False)
    _ops_db(ops_db, evals=[("extract", "a", 1, 1, 0.5)], tables=("evals",))

    row = quality_by_model(ops_db)["models"][0]

    assert row["model"] == "extract"
    assert row["experiments"] is None
    assert row["quality"]["score"] == 0.5


def test_a_model_the_call_log_never_saw_has_no_calls(ops_files):
    """Scored but never called is a different answer from free and fast."""
    _, ops_db = ops_files
    _ops_db(ops_db, evals=[("summarize", "a", 1, 1, 1.0)], tables=("evals",))

    row = quality_by_model(ops_db)["models"][0]

    assert row["model"] == "summarize"
    assert row["calls"] is None
    assert row["tokens"] is None
    assert row["estimated_usd"] is None
    assert row["latency_ms"] == {"p50": None, "p95": None}
    assert row["quality"]["score"] == 1.0


def test_the_quality_reading_writes_nothing(ops_files):
    """`mode=ro` is the guarantee: neither file is touched by being read."""
    gateway_db, ops_db = ops_files
    Metrics(gateway_db).record(model="classify", latency_ms=2.0, ok=True, cache_hit=False)
    _ops_db(ops_db, evals=[("classify", "a", 1, 1, 1.0)], tables=("evals",))
    before = (gateway_db.read_bytes(), ops_db.read_bytes())

    quality_by_model(ops_db)

    assert (gateway_db.read_bytes(), ops_db.read_bytes()) == before


# --- Unopenable cache store degrades cleanly --------------------------------


def test_unopenable_cache_store_degrades_to_miss_and_noop(tmp_path):
    """A cache path whose parent is a file cannot be opened; `get` returns None
    and `put` drops the write instead of raising out into `Gateway.call`."""
    blocker = tmp_path / "not_a_dir"
    blocker.write_text("x")
    cache = Cache(blocker / "cache.db")

    assert cache.get("abc") is None
    cache.put("abc", "classify", {"ok": True})
    assert cache.size() == 0



# --- The budget -------------------------------------------------------------


def test_the_default_budget_is_unlimited(tmp_path):
    metrics = Metrics(tmp_path / "metrics.db")
    metrics.record(
        model="summarize", latency_ms=1.0, ok=True, cache_hit=False,
        tokens=5000, cost_usd=9.99,
    )

    budget = budget_mod.Budget(metrics)

    assert budget.capped is False
    assert budget.allows() is True
    assert budget.summary()["remaining_usd"] is None
    assert budget.summary()["daily_cap_usd"] == 0.0
    assert budget.summary()["calls_today"] == 1


def test_a_cap_reports_over_budget_without_blocking(tmp_path, monkeypatch):
    metrics = Metrics(tmp_path / "metrics.db")
    metrics.record(
        model="summarize", latency_ms=1.0, ok=True, cache_hit=False, cost_usd=2.0,
    )
    budget = budget_mod.Budget(metrics, daily_usd=1.0)

    assert budget.allows() is False
    assert budget.summary()["over_budget"] is True
    assert budget.summary()["remaining_usd"] == 0.0

    # The call still goes out: the cap is accounting, not a second limit.
    live = make_gateway(tmp_path, metrics=metrics, budget=budget)
    monkeypatch.setattr(
        gateway_mod, "_post", Post(answer(200, {"choices": [{"message": {"content": "ok"}}]}))
    )

    assert live.call("summarize", {"model": "summarize", "messages": []}) is not None


def test_tokens_come_from_usage_and_are_estimated_when_it_is_silent(tmp_path, monkeypatch):
    metrics = Metrics(tmp_path / "metrics.db")
    live = make_gateway(tmp_path, metrics=metrics)
    monkeypatch.setattr(
        gateway_mod,
        "_post",
        Post(
            answer(200, {"usage": {"total_tokens": 120}, "choices": []}),
            answer(200, {"results": {"success": True, "compressed_prompt": "short"}}),
        ),
    )

    live.call("summarize", {"model": "summarize", "messages": [{"role": "user", "content": "x"}]})
    live.call("compress", {"prompt": "p", "context": "c"})

    rows = metrics.recent()
    assert rows[1]["tokens"] == 120
    assert rows[1]["tokens_estimated"] is False
    assert rows[0]["tokens"] > 0
    assert rows[0]["tokens_estimated"] is True


# --- The rails --------------------------------------------------------------


def test_the_defaults_are_protective_not_provider_limits():
    stats = ratelimit.RateLimiter().stats()

    assert stats["requests_per_minute"] == 300
    assert stats["max_concurrent"] == 16


def test_the_environment_overrides_the_rails(monkeypatch):
    monkeypatch.setenv("SCALEDOWN_RPM", "42")
    monkeypatch.setenv("SCALEDOWN_MAX_CONCURRENT", "3")
    monkeypatch.setenv("SCALEDOWN_DAILY_BUDGET_USD", "5")
    monkeypatch.setenv("SCALEDOWN_GATEWAY_DB", "/tmp/from-env-scaledown.db")

    live = gateway_mod.from_env()

    assert live.limiter.stats()["requests_per_minute"] == 42
    assert live.limiter.stats()["max_concurrent"] == 3
    assert live.budget.daily_usd == 5.0
    assert str(live.cache.path) == "/tmp/from-env-scaledown.db"


def test_the_window_makes_the_third_call_wait():
    clock = [0.0]
    slept: list[float] = []

    def sleeper(seconds: float) -> None:
        slept.append(seconds)
        clock[0] += seconds

    limiter = ratelimit.RateLimiter(per_minute=2, clock=lambda: clock[0], sleeper=sleeper)

    with limiter.window():
        pass
    with limiter.window():
        pass
    with limiter.window():
        pass

    assert slept == [60.0]
    assert limiter.stats()["used_this_window"] == 1


def test_only_so_many_calls_are_in_flight():
    limiter = ratelimit.RateLimiter(max_concurrent=1)
    holding = threading.Event()
    release = threading.Event()
    second_entered = threading.Event()

    def first() -> None:
        with limiter.slot():
            holding.set()
            release.wait(timeout=5)

    def second() -> None:
        holding.wait(timeout=5)
        with limiter.slot():
            second_entered.set()

    one, two = threading.Thread(target=first), threading.Thread(target=second)
    one.start()
    two.start()
    holding.wait(timeout=5)

    assert second_entered.wait(timeout=0.2) is False
    release.set()
    assert second_entered.wait(timeout=5) is True
    one.join(timeout=5)
    two.join(timeout=5)


def test_the_breaker_opens_then_probes_once():
    clock = [0.0]
    breaker = ratelimit.Breaker(threshold=2, cooldown_s=60.0, clock=lambda: clock[0])

    assert breaker.allow() is True
    breaker.record_failure()
    assert breaker.state()["state"] == "closed"
    breaker.record_failure()
    assert breaker.state()["state"] == "open"
    assert breaker.allow() is False

    clock[0] = 61.0
    assert breaker.state()["state"] == "half_open"
    assert breaker.allow() is True
    assert breaker.allow() is False  # only one probe
    breaker.record_ok()
    assert breaker.state()["state"] == "closed"


# --- The call ---------------------------------------------------------------


def test_a_disabled_gateway_never_calls(tmp_path, monkeypatch):
    metrics = Metrics(tmp_path / "metrics.db")
    live = make_gateway(tmp_path, api_key=None, metrics=metrics)
    post = Post(answer(200, {"choices": []}))
    monkeypatch.setattr(gateway_mod, "_post", post)

    assert live.enabled is False
    assert live.call("summarize", {"model": "summarize", "messages": []}) is None
    assert post.calls == []
    assert metrics.summary()["calls"] == 0


def test_the_second_identical_call_is_a_cache_hit(tmp_path, monkeypatch):
    metrics = Metrics(tmp_path / "metrics.db")
    live = make_gateway(tmp_path, metrics=metrics)
    post = Post(answer(200, {"choices": [{"message": {"content": "hello"}}]}))
    monkeypatch.setattr(gateway_mod, "_post", post)
    payload = {"model": "summarize", "messages": [{"role": "user", "content": "hello"}]}

    first = live.call("summarize", payload)
    second = live.call("summarize", payload)

    assert first == second
    assert len(post.calls) == 1
    summary = metrics.summary()
    assert summary["calls"] == 2
    assert summary["cache_hits"] == 1


def test_a_summary_is_the_text_it_came_back_with(tmp_path, monkeypatch):
    live = make_gateway(tmp_path)
    monkeypatch.setattr(gateway_mod, "_DEFAULT", live)
    monkeypatch.setattr(
        gateway_mod,
        "_post",
        Post(
            answer(200, {"choices": [{"message": {"content": "plain words"}}]}),
            answer(200, {"choices": [{"message": {"content": json.dumps({"summary": "wrapped"})}}]}),
        ),
    )

    assert gateway_mod.summarize("a note") == "plain words"
    assert gateway_mod.summarize("another note") == "wrapped"


def test_a_classify_is_the_body_it_came_back_with(tmp_path, monkeypatch):
    live = make_gateway(tmp_path)
    monkeypatch.setattr(gateway_mod, "_DEFAULT", live)
    body = {"labels": [{"label": "long", "score": 0.9}]}
    monkeypatch.setattr(gateway_mod, "_post", Post(answer(200, body)))

    assert gateway_mod.classify("text", [{"label": "long"}]) == body


def test_an_extract_returns_the_json_in_the_reply(tmp_path, monkeypatch):
    live = make_gateway(tmp_path)
    monkeypatch.setattr(gateway_mod, "_DEFAULT", live)
    monkeypatch.setattr(
        gateway_mod,
        "_post",
        Post(answer(200, {"choices": [{"message": {"content": json.dumps({"amount": 12.5})}}]})),
    )

    assert gateway_mod.extract("12.50", {"type": "object"}) == {"amount": 12.5}


def test_a_compress_is_the_compressed_prompt(tmp_path, monkeypatch):
    live = make_gateway(tmp_path)
    monkeypatch.setattr(gateway_mod, "_DEFAULT", live)
    monkeypatch.setattr(
        gateway_mod,
        "_post",
        Post(answer(200, {"results": {"success": True, "compressed_prompt": "short"}})),
    )

    assert gateway_mod.compress("prompt", "context") == "short"


def test_a_tool_call_is_the_first_call(tmp_path, monkeypatch):
    live = make_gateway(tmp_path)
    monkeypatch.setattr(gateway_mod, "_DEFAULT", live)
    call = {"id": "1", "function": {"name": "market_snapshot", "arguments": "{}"}}
    monkeypatch.setattr(
        gateway_mod,
        "_post",
        Post(answer(200, {"choices": [{"message": {"tool_calls": [call]}}]})),
    )

    assert gateway_mod.toolcall([{"role": "user", "content": "look"}], []) == call


def test_a_busy_provider_is_asked_again_with_backoff(tmp_path, monkeypatch):
    live = make_gateway(tmp_path)
    post = Post(
        answer(500),
        answer(429),
        answer(200, {"choices": [{"message": {"content": "third time"}}]}),
    )
    monkeypatch.setattr(gateway_mod, "_post", post)

    body = live.call("summarize", {"model": "summarize", "messages": []})

    assert body == {"choices": [{"message": {"content": "third time"}}]}
    assert len(post.calls) == ratelimit.MAX_ATTEMPTS
    assert live.breaker.state()["failures"] == 0


def test_a_refusal_is_recorded_and_returns_none(tmp_path, monkeypatch):
    metrics = Metrics(tmp_path / "metrics.db")
    live = make_gateway(tmp_path, metrics=metrics)
    monkeypatch.setattr(gateway_mod, "_post", Post(answer(400, {"error": "bad"})))

    assert live.call("classify", {"text": "x", "labels": []}) is None
    row = metrics.recent()[0]
    assert row["ok"] is False
    assert row["error"] == "http_400"


def test_a_transport_error_is_a_none_not_an_exception(tmp_path, monkeypatch):
    metrics = Metrics(tmp_path / "metrics.db")
    live = make_gateway(tmp_path, metrics=metrics)
    monkeypatch.setattr(gateway_mod, "_post", Post(httpx.ConnectError("down")))

    assert live.call("summarize", {"model": "summarize", "messages": []}) is None
    assert metrics.recent()[0]["error"] == "transport"


def test_the_breaker_stops_calling_after_repeated_failures(tmp_path, monkeypatch):
    live = make_gateway(tmp_path, breaker=ratelimit.Breaker(threshold=1))
    post = Post(answer(503))
    monkeypatch.setattr(gateway_mod, "_post", post)

    assert live.call("summarize", {"model": "summarize", "messages": []}) is None
    attempts = len(post.calls)
    assert live.call("summarize", {"model": "summarize", "messages": []}) is None

    assert len(post.calls) == attempts
    assert live.metrics.recent()[0]["error"] == "circuit_open"


async def test_the_async_path_caches_like_the_sync_one(tmp_path, monkeypatch):
    metrics = Metrics(tmp_path / "metrics.db")
    live = make_gateway(tmp_path, metrics=metrics)
    calls: list[str] = []

    async def apost(path, payload, api_key, timeout_s):
        calls.append(path)
        return answer(200, {"choices": [{"message": {"content": "async hello"}}]})

    monkeypatch.setattr(gateway_mod, "_apost", apost)
    payload = {"model": "summarize", "messages": [{"role": "user", "content": "hello"}]}

    first = await live.acall("summarize", payload)
    second = await live.acall("summarize", payload)

    assert first == second
    assert calls == ["/v1/chat/completions"]
    assert metrics.summary()["cache_hits"] == 1
