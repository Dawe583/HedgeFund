"""Read-only snapshot endpoint for the hosted Vercel dashboard.

The Pi stays authoritative. This endpoint serves the same bundle shape the
Vercel relay already understands, so no inbound route to a trading write or
the ledger database is needed. It only calls parameter-free JSON GET routes.
"""

from __future__ import annotations

import asyncio
import datetime as dt

import httpx
from fastapi import APIRouter, Request

router = APIRouter(prefix="/api/hosted", tags=["hosted"])


def _key(path: str, params: dict[str, str] | None = None) -> str:
    if not params:
        return path
    return f"{path}?{httpx.QueryParams(sorted(params.items()))}"


@router.get("/snapshot")
async def snapshot(request: Request) -> dict:
    transport = httpx.ASGITransport(app=request.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost", timeout=60) as client:
        spec = (await client.get("/openapi.json")).json()
        requests: list[str] = []
        for path, ops in (spec.get("paths") or {}).items():
            op = ops.get("get")
            if not op or "{" in path or not path.startswith("/api/") or path.startswith("/api/hosted"):
                continue
            params = op.get("parameters") or []
            if any(param.get("required") for param in params):
                continue
            if "application/json" not in (op.get("responses", {}).get("200", {}).get("content") or {}):
                continue
            requests.append(path)
            if any(param.get("name") == "venue" for param in params):
                requests.append(_key(path, {"venue": "hyperliquid"}))
            if any(param.get("name") == "book" for param in params):
                for book in ("main", "crypto", "tradflow"):
                    query = {"book": book}
                    if path == "/api/trading/positions/recent-trades":
                        query["limit"] = "500"
                    requests.append(_key(path, query))

        slots = asyncio.Semaphore(6)

        async def one(key: str) -> tuple[str, object | None]:
            try:
                async with slots, asyncio.timeout(60):
                    response = await client.get(key)
                if response.status_code == 200 and "application/json" in response.headers.get("content-type", ""):
                    return key, response.json()
            except Exception:  # noqa: BLE001 — one view must not break the bundle
                pass
            return key, None

        pairs = await asyncio.gather(*(one(key) for key in requests))
    responses = {key: body for key, body in pairs if body is not None}
    failed = [key for key, body in pairs if body is None]
    return {
        "published_at": dt.datetime.now(dt.UTC).isoformat(),
        "responses": responses,
        "failed": failed,
    }
