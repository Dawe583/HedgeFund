"""ScaleDown task-model client. Optional: without a key every call returns None
and the caller keeps its existing path."""

from __future__ import annotations

import json
import os
import time
from typing import Any

import httpx

BASE_URL = "https://api.scaledown.ai"
TIMEOUT = 30.0


def _key() -> str | None:
    key = (os.environ.get("SCALEDOWN_API_KEY") or "").strip()
    return key or None


def enabled() -> bool:
    return _key() is not None


def _post(path: str, payload: dict[str, Any]) -> dict[str, Any] | None:
    key = _key()
    if not key:
        return None
    for attempt in range(2):
        try:
            response = httpx.post(
                f"{BASE_URL}{path}",
                json=payload,
                headers={"x-api-key": key},
                timeout=TIMEOUT,
            )
            if response.status_code == 429 or response.status_code >= 500:
                if attempt == 0:
                    time.sleep(0.5)
                    continue
            response.raise_for_status()
            body = response.json()
            return body if isinstance(body, dict) else None
        except Exception:
            if attempt == 0:
                time.sleep(0.5)
                continue
            return None
    return None


def _summary_text(content: Any) -> str | None:
    text = str(content).strip()
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict) and isinstance(parsed.get("summary"), str):
            return parsed["summary"].strip() or None
    except ValueError:
        pass
    return text or None


def summarize(text: str, *, max_tokens: int = 1000) -> str | None:
    body = _post(
        "/v1/chat/completions",
        {
            "model": "summarize",
            "messages": [{"role": "user", "content": text}],
            "max_tokens": max_tokens,
        },
    )
    if not body:
        return None
    try:
        return _summary_text(body["choices"][0]["message"]["content"])
    except (KeyError, IndexError, TypeError):
        return None


async def asummarize(text: str, *, max_tokens: int = 1000) -> str | None:
    key = _key()
    if not key:
        return None
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            response = await client.post(
                f"{BASE_URL}/v1/chat/completions",
                json={
                    "model": "summarize",
                    "messages": [{"role": "user", "content": text}],
                    "max_tokens": max_tokens,
                },
                headers={"x-api-key": key},
            )
            response.raise_for_status()
            body = response.json()
            return _summary_text(body["choices"][0]["message"]["content"])
    except Exception:
        return None


def compress(prompt: str, context: str) -> str | None:
    body = _post("/compress/raw/", {"prompt": prompt, "context": context})
    if not body:
        return None
    results = body.get("results") or {}
    if not isinstance(results, dict) or not results.get("success"):
        return None
    compressed = results.get("compressed_prompt")
    return str(compressed).strip() if compressed else None


def classify(text: str, labels: list[dict[str, str]], *, multi_label: bool = False) -> dict[str, Any] | None:
    return _post(
        "/classify",
        {
            "text": text,
            "labels": labels,
            "multi_label": multi_label,
            "reasoning": False,
        },
    )


async def aclassify(text: str, labels: list[dict[str, str]], *, multi_label: bool = False) -> dict[str, Any] | None:
    key = _key()
    if not key:
        return None
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            response = await client.post(
                f"{BASE_URL}/classify",
                json={
                    "text": text,
                    "labels": labels,
                    "multi_label": multi_label,
                    "reasoning": False,
                },
                headers={"x-api-key": key},
            )
            response.raise_for_status()
            body = response.json()
            return body if isinstance(body, dict) else None
    except Exception:
        return None


def extract(text: str, schema: dict[str, Any], *, system: str | None = None) -> dict[str, Any] | None:
    messages = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": text})
    body = _post(
        "/v1/chat/completions",
        {
            "model": "extract",
            "messages": messages,
            "response_format": {"type": "json_schema", "json_schema": {"name": "result", "schema": schema}},
        },
    )
    if not body:
        return None
    try:
        import json

        return json.loads(body["choices"][0]["message"]["content"])
    except (KeyError, IndexError, TypeError, ValueError):
        return None


def toolcall(messages: list[dict[str, Any]], tools: list[dict[str, Any]], *, system: str | None = None) -> dict[str, Any] | None:
    if system:
        messages = [{"role": "system", "content": system}, *messages]
    body = _post(
        "/v1/chat/completions",
        {"model": "toolcall", "messages": messages, "tools": tools},
    )
    if not body:
        return None
    try:
        return body["choices"][0]["message"]["tool_calls"][0]
    except (KeyError, IndexError, TypeError):
        return None
