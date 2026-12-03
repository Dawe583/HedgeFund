"""Cost accounting for ScaleDown calls. Unlimited by default.

ScaleDown publishes no per-request price this gateway can read, so a dollar
figure here would be invented. The gateway therefore tracks tokens — from the
response's `usage` when it carries one, an estimate otherwise — and turns them
into money only at a rate the operator sets (`SCALEDOWN_USD_PER_1K_TOKENS`,
default 0 = "not known", not "free"). The daily cap defaults to 0 = no cap:
the account has no provider-side limit, so a cap is a local guard the operator
opts into, and it reports rather than blocks the call.
"""

from __future__ import annotations

import datetime as dt
import os

from scaledown.metrics import Metrics

DEFAULT_DAILY_USD = 0.0
DEFAULT_USD_PER_1K_TOKENS = 0.0


def _env_float(name: str, default: float) -> float:
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    return value if value > 0 else default


def daily_cap_from_env() -> float:
    """`SCALEDOWN_DAILY_BUDGET_USD`, or 0 for no cap."""
    return _env_float("SCALEDOWN_DAILY_BUDGET_USD", DEFAULT_DAILY_USD)


def rate_from_env() -> float:
    """`SCALEDOWN_USD_PER_1K_TOKENS`, or 0 when the operator has not set one."""
    return _env_float("SCALEDOWN_USD_PER_1K_TOKENS", DEFAULT_USD_PER_1K_TOKENS)


def day_start(now: dt.datetime | None = None) -> float:
    """Epoch seconds of 00:00 UTC today — the window a daily cap counts over."""
    moment = now or dt.datetime.now(dt.UTC)
    return dt.datetime.combine(moment.date(), dt.time.min, tzinfo=dt.UTC).timestamp()


class Budget:
    """Token and cost accounting over the gateway's call log."""

    def __init__(
        self,
        metrics: Metrics,
        *,
        daily_usd: float = DEFAULT_DAILY_USD,
        usd_per_1k_tokens: float = DEFAULT_USD_PER_1K_TOKENS,
    ) -> None:
        self.metrics = metrics
        self.daily_usd = max(0.0, float(daily_usd))
        self.usd_per_1k_tokens = max(0.0, float(usd_per_1k_tokens))

    @property
    def capped(self) -> bool:
        return self.daily_usd > 0.0

    def estimate(self, tokens: int) -> float:
        """What `tokens` cost at the configured rate; 0.0 when no rate is set."""
        return round(max(0, int(tokens)) / 1000.0 * self.usd_per_1k_tokens, 6)

    def spent_today(self, *, now: dt.datetime | None = None) -> float:
        return self.metrics.totals_since(day_start(now))["estimated_usd"]

    def allows(self) -> bool:
        """Whether today's spend is still under the cap.

        The gateway records this rather than refusing on it: a call that has
        already left is not refunded by a local counter, and the operator
        asked for accounting, not a second provider limit.
        """
        return not self.capped or self.spent_today() < self.daily_usd

    def summary(self, *, now: dt.datetime | None = None) -> dict:
        today = self.metrics.totals_since(day_start(now))
        spent = today["estimated_usd"]
        return {
            "daily_cap_usd": self.daily_usd,
            "capped": self.capped,
            "usd_per_1k_tokens": self.usd_per_1k_tokens,
            "spent_usd": spent,
            "remaining_usd": None if not self.capped else round(max(0.0, self.daily_usd - spent), 6),
            "over_budget": self.capped and spent >= self.daily_usd,
            "calls_today": today["calls"],
            "tokens_today": today["tokens"],
        }
