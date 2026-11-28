"""The trading control surface's one lock: a shared bearer token.

Design context: the app is single-user and self-hosted, so there is no user
table and no session machinery anywhere in it — and inventing that machinery
to guard six endpoints would be the complexity the plan rules out. What the
plan (weeks 9-10) asks for is a shared bearer on the write paths of the
trading plane, because those are the endpoints whose misuse costs money —
the kill-switch re-arm, the approval card, the mandate, the order card, the
audit signoff. Read paths stay open on purpose: the read surface is the
owner's own data about the owner's own money, and the threat model is the
write.

The token is the deployment's TRADING_ENGINE_TOKEN — the same shared bearer
the engine's own API (trading/api) checks for its privileged cron and live
actions, because one deployment secret beats two: an operator juggling two
write tokens for one desk is an operator who pastes the wrong one. What
differs here is the failure mode. In trading/api a missing token means open
— a conscious choice for cron endpoints that must degrade rather than lock
the automation out. On THIS surface the rule is fail-closed:

- TRADING_ENGINE_TOKEN missing or empty means every write endpoint answers
  503, before the body is even read. A server that cannot check the
  credential it was given has no business letting the write through —
  silently open is the one failure shape this guard exists to prevent, so
  unconfigured is locked, not open.
- A wrong or missing Authorization header is 401, and the detail says what
  to fix, because the operator of a self-hosted deployment is also its only
  administrator.

The comparison is constant-time (hmac.compare_digest): the token is the only
secret this process holds, and a timing oracle over it is the one attack a
shared bearer actually invites. The environment is read per request rather
than cached at import — rotating the token restarts the process anyway in
the deployment this is written for, but reading per request means a test
never fights a cached value.
"""

from __future__ import annotations

import hmac
import os

from fastapi import HTTPException, Request

# One deployment, one shared bearer: the same variable the engine's own API
# reads for its privileged actions (trading/config.py, trading/api/app.py).
TOKEN_ENV_VAR = "TRADING_ENGINE_TOKEN"


def _configured_token() -> str | None:
    """The token the deployment set, or None when the guard cannot check —
    empty string and whitespace count as unset, because a token of nothing
    is no token."""
    value = os.environ.get(TOKEN_ENV_VAR)
    if value is None or not value.strip():
        return None
    return value


def require_write_token(request: Request) -> None:
    """The dependency the write endpoints of the trading router carry.

    Returns nothing; the request either continues to the endpoint or dies
    here with a refusal written for the person who has to fix it. Every
    branch refuses before the endpoint's body is consumed — authentication
    precedes validation, because an unauthenticated caller has no business
    learning what the payload's correct shape would have been."""
    configured = _configured_token()
    if configured is None:
        raise HTTPException(
            status_code=503,
            detail=(
                f"{TOKEN_ENV_VAR} is not set — write endpoints stay locked until "
                "the deployment carries the shared token; refusing rather than "
                "running open"
            ),
        )

    header = request.headers.get("Authorization") or ""
    scheme, _, credential = header.partition(" ")
    if scheme.lower() != "bearer" or not credential.strip():
        raise HTTPException(
            status_code=401,
            detail=(
                "the write endpoints of the trading plane take a bearer token — "
                "Authorization: Bearer <token>, the same value the deployment "
                f"sets in {TOKEN_ENV_VAR}"
            ),
        )

    if not hmac.compare_digest(credential.strip().encode(), configured.strip().encode()):
        raise HTTPException(
            status_code=401,
            detail="the bearer token does not match the deployment's — check both ends, never just the client",
        )
