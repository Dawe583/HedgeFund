"""One door to ScaleDown's task models.

The desk used to reach ScaleDown from wherever it happened to need a summary,
a class or a tool call. This module is the single place a request leaves from,
so the cache, the call log, the budget and the safety rails see every one of
them. The wire formats are the ones `scaledown_client` used — same endpoints,
same headers, same parsing — so an existing caller switches by import, not by
rewriting, and a missing key still means `None` and the caller's own path.

Every function returns `None` when the call did not produce an answer, exactly
as the old client did: ScaleDown is optional here, and a desk that cannot
reach it keeps working.
"""

from __future__ import annotations

import asyncio
import json
import os
import pathlib
import time
from typing import Any

import httpx

from scaledown import budget as budget_mod
from scaledown import ratelimit
from scaledown.cache import Cache
from scaledown.cache import key as cache_key
from scaledown.metrics import Metrics
from scaledown.store import DEFAULT_DB

BASE_URL = "https://api.scaledown.ai"
TIMEOUT_S = 30.0

MODELS = ("summarize", "classify", "extract", "compress", "toolcall")
PATHS = {
    "summarize": "/v1/chat/completions",
    "classify": "/classify",
    "extract": "/v1/chat/completions",
    "compress": "/compress/raw/",
    "toolcall": "/v1/chat/completions",
}

DEFAULT_CACHE_TTL_S = 24 * 3600
DEFAULT_CACHE_MAX_ENTRIES = 2000


def _env_int(name: str, default: int) -> int:
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return default
    try:
        return max(1, int(raw))
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
        return value if value > 0 else default
    except ValueError:
        return default


def _env_key() -> str | None:
    """`SCALEDOWN_API_KEY` as it is right now, or None.

    Read per call, not once at import: `backend/.env` is loaded at import, a
    test sets the key for one test, and an operator exporting one on a running
    desk should not have to restart it before the first question works.
    """
    return (os.environ.get("SCALEDOWN_API_KEY") or "").strip() or None


def _headers(api_key: str) -> dict[str, str]:
    return {"x-api-key": api_key}


def _post(path: str, payload: dict[str, Any], api_key: str, timeout_s: float) -> httpx.Response:
    """The only place a sync request leaves. Tests replace this, per the
    repository's rule that every network call lives behind a helper."""
    return httpx.post(
        f"{BASE_URL}{path}",
        json=payload,
        headers=_headers(api_key),
        timeout=timeout_s,
    )


async def _apost(
    path: str, payload: dict[str, Any], api_key: str, timeout_s: float
) -> httpx.Response:
    async with httpx.AsyncClient(timeout=timeout_s) as client:
        return await client.post(
            f"{BASE_URL}{path}", json=payload, headers=_headers(api_key)
        )


def _body(response: httpx.Response) -> dict[str, Any] | None:
    """The response as a dict, or None. A non-JSON or non-object body is a
    failed call, not an exception for the caller to handle."""
    try:
        parsed = response.json()
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _estimate_tokens(payload: dict[str, Any]) -> int:
    """Four characters a token. `/classify` and `/compress` report no usage,
    and a measured-looking zero would read as "free" — the row says instead
    that this number is an estimate."""
    return len(json.dumps(payload, default=str)) // 4


def _tokens(payload: dict[str, Any], body: dict[str, Any]) -> tuple[int, bool]:
    """(tokens, estimated) — the provider's `usage` when it reports one."""
    usage = body.get("usage")
    if isinstance(usage, dict):
        total = usage.get("total_tokens")
        if isinstance(total, int):
            return max(0, total), False
        parts = [usage.get("prompt_tokens"), usage.get("completion_tokens")]
        known = [part for part in parts if isinstance(part, int)]
        if known:
            return max(0, sum(known)), False
    return _estimate_tokens(payload), True


def _summary_text(body: dict[str, Any]) -> str | None:
    """The summarizer's text, unwrapped from a `{"summary": ...}` reply when
    that is what came back (the old client's rule)."""
    try:
        content = body["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        return None
    text = str(content).strip()
    try:
        parsed = json.loads(text)
    except ValueError:
        return text or None
    if isinstance(parsed, dict) and isinstance(parsed.get("summary"), str):
        return parsed["summary"].strip() or None
    return text or None


def _content_json(body: dict[str, Any]) -> Any:
    try:
        return json.loads(body["choices"][0]["message"]["content"])
    except (KeyError, IndexError, TypeError, ValueError):
        return None


def _compressed(body: dict[str, Any]) -> str | None:
    results = body.get("results")
    if not isinstance(results, dict) or not results.get("success"):
        return None
    compressed = results.get("compressed_prompt")
    return str(compressed).strip() if compressed else None


def _tool_call(body: dict[str, Any]) -> dict[str, Any] | None:
    try:
        call = body["choices"][0]["message"]["tool_calls"][0]
    except (KeyError, IndexError, TypeError):
        return None
    return call if isinstance(call, dict) else None


class Gateway:
    """A request's whole journey: cache, breaker, rails, call, record.

    The parts are injected rather than built here so a test can point every
    one of them at a scratch file and a fake clock, and so a caller that wants
    its own accounting can build one.
    """

    def __init__(
        self,
        *,
        api_key: str | None = None,
        timeout_s: float = TIMEOUT_S,
        cache: Cache | None = None,
        metrics: Metrics | None = None,
        limiter: ratelimit.RateLimiter | None = None,
        breaker: ratelimit.Breaker | None = None,
        budget: budget_mod.Budget | None = None,
        follows_env: bool = False,
    ) -> None:
        self.api_key = (api_key or "").strip() or None
        # Whether this gateway adopts a key exported after it was built. True
        # only for the process's own (`from_env`); a gateway a caller built
        # with a key of its own keeps it, which is what makes a test's scratch
        # gateway stay off whatever the reader's environment holds.
        self.follows_env = follows_env
        self.timeout_s = float(timeout_s)
        self.cache = cache or Cache()
        self.metrics = metrics or Metrics(self.cache.path)
        self.limiter = limiter or ratelimit.RateLimiter()
        self.breaker = breaker or ratelimit.Breaker()
        self.budget = budget or budget_mod.Budget(self.metrics)

    @property
    def enabled(self) -> bool:
        return self.api_key is not None

    def sync_key(self) -> None:
        """Adopt `SCALEDOWN_API_KEY` as it is now, if this gateway follows it.

        `from_env` reads the environment once, at build; a key exported after
        the process started would otherwise be unusable until a restart, and
        the desk would answer "off" while `scaledown_client.enabled()` — which
        always read the environment — said "on". A gateway a caller built with
        a key of its own is pinned to it: `follows_env` is false there.
        """
        if self.follows_env:
            self.api_key = _env_key()

    # --- the call -------------------------------------------------------
    def call(
        self,
        model: str,
        payload: dict[str, Any],
        *,
        system: str | None = None,
    ) -> dict[str, Any] | None:
        """Send one request, or answer it from cache. None on any failure."""
        if not self.enabled:
            return None

        digest = cache_key(model, payload, system)
        hit = self.cache.get(digest)
        if hit is not None:
            self.metrics.record(
                model=model, latency_ms=0.0, ok=True, cache_hit=True
            )
            return hit

        if not self.breaker.allow():
            self.metrics.record(
                model=model,
                latency_ms=0.0,
                ok=False,
                cache_hit=False,
                error="circuit_open",
            )
            return None

        started = time.monotonic()
        body: dict[str, Any] | None = None
        error: str | None = None
        with self.limiter.slot():
            for attempt in range(ratelimit.MAX_ATTEMPTS):
                try:
                    with self.limiter.window():
                        response = _post(
                            PATHS[model], payload, self.api_key or "", self.timeout_s
                        )
                except httpx.HTTPError:
                    error = "transport"
                    if attempt + 1 < ratelimit.MAX_ATTEMPTS:
                        time.sleep(ratelimit.backoff_s(attempt))
                        continue
                    break
                if response.status_code >= 400:
                    error = f"http_{response.status_code}"
                    if (
                        ratelimit.retryable(response.status_code)
                        and attempt + 1 < ratelimit.MAX_ATTEMPTS
                    ):
                        time.sleep(ratelimit.backoff_s(attempt))
                        continue
                    break
                parsed = _body(response)
                if parsed is None:
                    error = "invalid_json"
                    break
                body, error = parsed, None
                break

        latency_ms = (time.monotonic() - started) * 1000.0
        if body is None:
            self.breaker.record_failure()
            self.metrics.record(
                model=model,
                latency_ms=latency_ms,
                ok=False,
                cache_hit=False,
                error=error or "unknown",
            )
            return None

        self.breaker.record_ok()
        self.cache.put(digest, model, body)
        tokens, estimated = _tokens(payload, body)
        self.metrics.record(
            model=model,
            latency_ms=latency_ms,
            ok=True,
            cache_hit=False,
            tokens=tokens,
            tokens_estimated=estimated,
            cost_usd=self.budget.estimate(tokens),
        )
        return body

    async def acall(
        self,
        model: str,
        payload: dict[str, Any],
        *,
        system: str | None = None,
    ) -> dict[str, Any] | None:
        """`call` for a caller already on the event loop."""
        if not self.enabled:
            return None

        digest = cache_key(model, payload, system)
        hit = self.cache.get(digest)
        if hit is not None:
            self.metrics.record(
                model=model, latency_ms=0.0, ok=True, cache_hit=True
            )
            return hit

        if not self.breaker.allow():
            self.metrics.record(
                model=model,
                latency_ms=0.0,
                ok=False,
                cache_hit=False,
                error="circuit_open",
            )
            return None

        started = time.monotonic()
        body: dict[str, Any] | None = None
        error: str | None = None
        async with self.limiter.aslot():
            for attempt in range(ratelimit.MAX_ATTEMPTS):
                try:
                    async with self.limiter.awindow():
                        response = await _apost(
                            PATHS[model], payload, self.api_key or "", self.timeout_s
                        )
                except httpx.HTTPError:
                    error = "transport"
                    if attempt + 1 < ratelimit.MAX_ATTEMPTS:
                        await asyncio.sleep(ratelimit.backoff_s(attempt))
                        continue
                    break
                if response.status_code >= 400:
                    error = f"http_{response.status_code}"
                    if (
                        ratelimit.retryable(response.status_code)
                        and attempt + 1 < ratelimit.MAX_ATTEMPTS
                    ):
                        await asyncio.sleep(ratelimit.backoff_s(attempt))
                        continue
                    break
                parsed = _body(response)
                if parsed is None:
                    error = "invalid_json"
                    break
                body, error = parsed, None
                break

        latency_ms = (time.monotonic() - started) * 1000.0
        if body is None:
            self.breaker.record_failure()
            self.metrics.record(
                model=model,
                latency_ms=latency_ms,
                ok=False,
                cache_hit=False,
                error=error or "unknown",
            )
            return None

        self.breaker.record_ok()
        self.cache.put(digest, model, body)
        tokens, estimated = _tokens(payload, body)
        self.metrics.record(
            model=model,
            latency_ms=latency_ms,
            ok=True,
            cache_hit=False,
            tokens=tokens,
            tokens_estimated=estimated,
            cost_usd=self.budget.estimate(tokens),
        )
        return body


# --- The process's gateway ------------------------------------------------

_DEFAULT: Gateway | None = None


def from_env() -> Gateway:
    """Build a gateway from `SCALEDOWN_*`. The file is not created until the
    first call or the first report asks for it."""
    db = pathlib.Path(os.environ.get("SCALEDOWN_GATEWAY_DB") or DEFAULT_DB)
    cache = Cache(
        db,
        ttl_s=_env_int("SCALEDOWN_CACHE_TTL_S", DEFAULT_CACHE_TTL_S),
        max_entries=_env_int("SCALEDOWN_CACHE_MAX_ENTRIES", DEFAULT_CACHE_MAX_ENTRIES),
    )
    metrics = Metrics(db)
    return Gateway(
        api_key=_env_key(),
        timeout_s=_env_float("SCALEDOWN_TIMEOUT_S", TIMEOUT_S),
        cache=cache,
        metrics=metrics,
        limiter=ratelimit.RateLimiter(
            ratelimit.per_minute_from_env(), ratelimit.max_concurrent_from_env()
        ),
        breaker=ratelimit.Breaker(),
        budget=budget_mod.Budget(
            metrics,
            daily_usd=budget_mod.daily_cap_from_env(),
            usd_per_1k_tokens=budget_mod.rate_from_env(),
        ),
        follows_env=True,
    )


def default() -> Gateway:
    """The process's one gateway, built on first use, key read per call."""
    global _DEFAULT
    if _DEFAULT is None:
        _DEFAULT = from_env()
    else:
        _DEFAULT.sync_key()
    return _DEFAULT


def enabled() -> bool:
    return default().enabled


# --- The task models, by name ---------------------------------------------


def summarize(text: str, *, max_tokens: int = 1000) -> str | None:
    body = default().call(
        "summarize",
        {
            "model": "summarize",
            "messages": [{"role": "user", "content": text}],
            "max_tokens": max_tokens,
        },
    )
    return _summary_text(body) if body else None


async def asummarize(text: str, *, max_tokens: int = 1000) -> str | None:
    body = await default().acall(
        "summarize",
        {
            "model": "summarize",
            "messages": [{"role": "user", "content": text}],
            "max_tokens": max_tokens,
        },
    )
    return _summary_text(body) if body else None


def classify(
    text: str, labels: list[dict[str, str]], *, multi_label: bool = False
) -> dict[str, Any] | None:
    return default().call(
        "classify",
        {
            "text": text,
            "labels": labels,
            "multi_label": multi_label,
            "reasoning": False,
        },
    )


async def aclassify(
    text: str, labels: list[dict[str, str]], *, multi_label: bool = False
) -> dict[str, Any] | None:
    return await default().acall(
        "classify",
        {
            "text": text,
            "labels": labels,
            "multi_label": multi_label,
            "reasoning": False,
        },
    )


def extract(
    text: str, schema: dict[str, Any], *, system: str | None = None
) -> Any:
    messages: list[dict[str, str]] = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": text})
    body = default().call(
        "extract",
        {
            "model": "extract",
            "messages": messages,
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "result", "schema": schema},
            },
        },
        system=system,
    )
    return _content_json(body) if body else None


async def aextract(
    text: str, schema: dict[str, Any], *, system: str | None = None
) -> Any:
    messages: list[dict[str, str]] = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": text})
    body = await default().acall(
        "extract",
        {
            "model": "extract",
            "messages": messages,
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "result", "schema": schema},
            },
        },
        system=system,
    )
    return _content_json(body) if body else None


def compress(prompt: str, context: str) -> str | None:
    body = default().call("compress", {"prompt": prompt, "context": context})
    return _compressed(body) if body else None


async def acompress(prompt: str, context: str) -> str | None:
    body = await default().acall(
        "compress", {"prompt": prompt, "context": context}
    )
    return _compressed(body) if body else None


def toolcall(
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    *,
    system: str | None = None,
) -> dict[str, Any] | None:
    if system:
        messages = [{"role": "system", "content": system}, *messages]
    body = default().call(
        "toolcall", {"model": "toolcall", "messages": messages, "tools": tools},
        system=system,
    )
    return _tool_call(body) if body else None


async def atoolcall(
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    *,
    system: str | None = None,
) -> dict[str, Any] | None:
    if system:
        messages = [{"role": "system", "content": system}, *messages]
    body = await default().acall(
        "toolcall", {"model": "toolcall", "messages": messages, "tools": tools},
        system=system,
    )
    return _tool_call(body) if body else None
