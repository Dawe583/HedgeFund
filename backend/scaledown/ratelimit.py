"""Local safety rails around ScaleDown. These are not provider limits.

ScaleDown does not cap the account, so nothing here is a rule the provider
enforces; it is the desk refusing to open a thousand sockets at once or to
keep hammering an endpoint that just failed. The defaults — 300 requests a
minute, 16 in flight — are protective and env-overridable
(`SCALEDOWN_RPM`, `SCALEDOWN_MAX_CONCURRENT`).

Three pieces, each usable on its own:

- `RateLimiter` — a sliding one-minute window plus a concurrency gate.
- `retryable` / `backoff_s` — which failures are asked again, and after how long.
- `Breaker` — after repeated failures, stop calling for a cooldown, then let
  exactly one probe through.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import threading
import time
from collections import deque

DEFAULT_PER_MINUTE = 300
DEFAULT_MAX_CONCURRENT = 16
WINDOW_S = 60.0

MAX_ATTEMPTS = 3
BACKOFF_S = 0.5
MAX_BACKOFF_S = 4.0

BREAKER_THRESHOLD = 5
BREAKER_COOLDOWN_S = 60.0


def _env_int(name: str, default: int) -> int:
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return default
    try:
        return max(1, int(raw))
    except ValueError:
        return default


def per_minute_from_env() -> int:
    return _env_int("SCALEDOWN_RPM", DEFAULT_PER_MINUTE)


def max_concurrent_from_env() -> int:
    return _env_int("SCALEDOWN_MAX_CONCURRENT", DEFAULT_MAX_CONCURRENT)


def retryable(status: int) -> bool:
    """A 429 or a 5xx: the provider is busy or briefly broken, not refusing us."""
    return status == 429 or status >= 500


def backoff_s(attempt: int) -> float:
    """Exponential, capped — 0.5s, then 1s, then 2s."""
    return min(MAX_BACKOFF_S, BACKOFF_S * (2**attempt))


class RateLimiter:
    """A one-minute sliding window and a concurrency gate.

    The clock and the sleeper are injected so a test can prove the window
    without waiting a minute, and so the async path sleeps on the event loop
    instead of a thread.
    """

    def __init__(
        self,
        per_minute: int = DEFAULT_PER_MINUTE,
        max_concurrent: int = DEFAULT_MAX_CONCURRENT,
        *,
        clock=time.monotonic,
        sleeper=time.sleep,
    ) -> None:
        self.per_minute = max(1, int(per_minute))
        self.max_concurrent = max(1, int(max_concurrent))
        self._clock = clock
        self._sleeper = sleeper
        self._lock = threading.Lock()
        self._window: deque[float] = deque()
        self._slots = threading.BoundedSemaphore(self.max_concurrent)
        self._in_flight = 0
        self._async_sem: asyncio.Semaphore | None = None
        self._async_loop: asyncio.AbstractEventLoop | None = None

    # --- the window -----------------------------------------------------
    def _reserve(self) -> float:
        """Take a window slot, or say how long to wait for one."""
        now = self._clock()
        with self._lock:
            while self._window and now - self._window[0] >= WINDOW_S:
                self._window.popleft()
            if len(self._window) < self.per_minute:
                self._window.append(now)
                return 0.0
            return WINDOW_S - (now - self._window[0])

    @contextlib.contextmanager
    def window(self):
        """One request's place in the minute. Counted per HTTP attempt, so a
        retry is counted too."""
        while True:
            wait = self._reserve()
            if wait <= 0:
                break
            self._sleeper(wait)
        yield

    @contextlib.asynccontextmanager
    async def awindow(self):
        while True:
            wait = self._reserve()
            if wait <= 0:
                break
            await asyncio.sleep(wait)
        yield

    # --- concurrency ----------------------------------------------------
    def _enter(self) -> None:
        with self._lock:
            self._in_flight += 1

    def _leave(self) -> None:
        with self._lock:
            self._in_flight = max(0, self._in_flight - 1)

    @contextlib.contextmanager
    def slot(self):
        """A place among the calls in flight. Holds for the whole call,
        retries included."""
        with self._slots:
            self._enter()
            try:
                yield
            finally:
                self._leave()

    def _async_slots(self) -> asyncio.Semaphore:
        """One semaphore per running loop: an asyncio primitive cannot be
        shared between loops, and a fresh loop is a fresh process's worth."""
        loop = asyncio.get_running_loop()
        if self._async_loop is not loop:
            self._async_sem = asyncio.Semaphore(self.max_concurrent)
            self._async_loop = loop
        assert self._async_sem is not None
        return self._async_sem

    @contextlib.asynccontextmanager
    async def aslot(self):
        async with self._async_slots():
            self._enter()
            try:
                yield
            finally:
                self._leave()

    def stats(self) -> dict:
        with self._lock:
            used = len(self._window)
            in_flight = self._in_flight
        return {
            "requests_per_minute": self.per_minute,
            "max_concurrent": self.max_concurrent,
            "used_this_window": used,
            "in_flight": in_flight,
        }


class Breaker:
    """Stop calling after `threshold` failures in a row; probe again later.

    A probe is one call, let through after the cooldown. Success closes the
    breaker; failure reopens it for another cooldown, so a provider that is
    still down is asked once a minute rather than on every request.
    """

    def __init__(
        self,
        threshold: int = BREAKER_THRESHOLD,
        cooldown_s: float = BREAKER_COOLDOWN_S,
        *,
        clock=time.monotonic,
    ) -> None:
        self.threshold = max(1, int(threshold))
        self.cooldown_s = max(0.0, float(cooldown_s))
        self._clock = clock
        self._lock = threading.Lock()
        self._failures = 0
        self._opened_at: float | None = None
        self._probing = False

    def allow(self) -> bool:
        with self._lock:
            if self._opened_at is None:
                return True
            if self._clock() - self._opened_at < self.cooldown_s:
                return False
            if self._probing:
                return False
            self._probing = True
            return True

    def record_ok(self) -> None:
        with self._lock:
            self._failures = 0
            self._opened_at = None
            self._probing = False

    def record_failure(self) -> None:
        with self._lock:
            self._probing = False
            self._failures += 1
            if self._failures >= self.threshold:
                self._opened_at = self._clock()

    def state(self) -> dict:
        with self._lock:
            if self._opened_at is None:
                return {"state": "closed", "failures": self._failures, "open_for_s": 0.0}
            left = max(0.0, self.cooldown_s - (self._clock() - self._opened_at))
            return {
                "state": "half_open" if left <= 0 else "open",
                "failures": self._failures,
                "open_for_s": round(left, 1),
            }
